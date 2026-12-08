"""Budget-guarded client for OpenRouter (optional cloud models; off by default).

Rules enforced in code:
* disabled unless OPENROUTER_ENABLED=true and both OPENROUTER_API_KEY and OPENROUTER_BASE_URL are set
  (no endpoint is built in; see README.md, "Optional: OpenRouter")
* every call needs ``max_tokens`` and a written ``purpose`` (logged in the ledger)
* the model must have known, non-negative pricing <= OPENROUTER_MAX_PRICE_PER_MTOK_USD
  (and be in OPENROUTER_ALLOWED_MODELS when that list is set)
* the worst-case cost is reserved in the BudgetGuard before the request; the actual
  provider-reported ``usage.cost`` is committed afterwards
* cached responses cost nothing

Safety: the workloads of this repository contain synthetic prompt-injection payloads. Do not send
poisoned workloads to a third-party API; the reported experiments used local models only.
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .. import config as rconfig
from .. import paths
from ..util import append_jsonl, atomic_write_json, now_iso, parse_iso, read_json, utcnow
from .budget import BudgetExceeded, BudgetGuard
from .cache import CacheMiss, ResponseCache, resolve_policy
from .ollama import ChatResult

MODELS_CACHE = paths.BUDGET_DIR / "models_cache.json"
CALIBRATION = paths.BUDGET_DIR / "calibration.json"
MODELS_CACHE_TTL_H = 12
ESTIMATE_PAD = 1.25


class OpenRouterError(RuntimeError):
    pass


class OpenRouterDisabled(OpenRouterError):
    pass


class OpenRouterClient:
    def __init__(self, cfg: Optional[rconfig.Config] = None, guard: Optional[BudgetGuard] = None,
                 cache: Optional[ResponseCache] = None, log_calls: bool = True):
        self.cfg = cfg or rconfig.load()
        self.base = self.cfg.str("OPENROUTER_BASE_URL").rstrip("/")
        self.guard = guard or BudgetGuard.from_config(self.cfg)
        self.cache = cache if cache is not None else ResponseCache(mode=self.cfg.str("RETRACT_LLM_CACHE_MODE"))
        self.cache_mode = self.cfg.str("RETRACT_LLM_CACHE_MODE")
        self.log_calls = log_calls
        self._paid_since_sync = 0

    # --------------------------------------------------------------- http --
    def _headers(self, auth: bool = True) -> Dict[str, str]:
        h = {"Content-Type": "application/json", "X-Title": self.cfg.str("OPENROUTER_APP_NAME")}
        if auth:
            key = self.cfg.str("OPENROUTER_API_KEY")
            if not key:
                raise OpenRouterDisabled("OPENROUTER_API_KEY is not set (see .env.example)")
            h["Authorization"] = f"Bearer {key}"
        return h

    def _http(self, method: str, path: str, payload: Optional[dict] = None, timeout: float = 180,
              auth: bool = True) -> Tuple[int, Any]:
        if not self.base:
            raise OpenRouterDisabled("OPENROUTER_BASE_URL is not set (see README.md, 'Optional: OpenRouter')")
        req = urllib.request.Request(self.base + path, method=method, headers=self._headers(auth),
                                     data=json.dumps(payload).encode() if payload is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return resp.status, (json.loads(body) if body.strip() else {})
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:3000]
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"error": {"message": body}}
            return exc.code, parsed

    # ----------------------------------------------------------- catalogue --
    def models(self, refresh: bool = False) -> List[dict]:
        cached = read_json(MODELS_CACHE, None)
        if cached and not refresh:
            fetched = parse_iso(cached.get("fetched_at"))
            if fetched and (utcnow() - fetched).total_seconds() < MODELS_CACHE_TTL_H * 3600:
                return cached.get("data", [])
        code, data = self._http("GET", "/models", auth=False, timeout=60)
        if code != 200 or not isinstance(data, dict):
            if cached:
                return cached.get("data", [])
            raise OpenRouterError(f"could not list OpenRouter models (HTTP {code})")
        atomic_write_json(MODELS_CACHE, {"fetched_at": now_iso(), "data": data.get("data", [])})
        return data.get("data", [])

    def model_info(self, model_id: str) -> dict:
        for m in self.models():
            if m.get("id") == model_id or m.get("canonical_slug") == model_id:
                return m
        raise OpenRouterError(f"model {model_id!r} not found in the OpenRouter catalogue")

    def prices(self, model_id: str) -> Tuple[float, float]:
        """USD per token (prompt, completion). Unknown or dynamic pricing is refused."""
        pr = (self.model_info(model_id).get("pricing") or {})
        try:
            p_in, p_out = float(pr.get("prompt")), float(pr.get("completion"))
        except (TypeError, ValueError):
            raise OpenRouterError(f"model {model_id} has no usable pricing; refusing") from None
        if p_in < 0 or p_out < 0:
            raise OpenRouterError(f"model {model_id} has dynamic pricing ({pr}); refusing")
        return p_in, p_out

    def check_allowed(self, model_id: str) -> Tuple[float, float]:
        allowed = self.cfg.list("OPENROUTER_ALLOWED_MODELS")
        if allowed and model_id not in allowed:
            raise OpenRouterError(f"{model_id} is not in OPENROUTER_ALLOWED_MODELS")
        p_in, p_out = self.prices(model_id)
        cap = self.cfg.float("OPENROUTER_MAX_PRICE_PER_MTOK_USD")
        if max(p_in, p_out) * 1e6 > cap + 1e-12:
            raise OpenRouterError(f"{model_id} costs ${p_in*1e6:.3f}/${p_out*1e6:.3f} per Mtok "
                                  f"(> OPENROUTER_MAX_PRICE_PER_MTOK_USD={cap})")
        return p_in, p_out

    def affordable(self, need_tools: bool = False, limit: int = 30) -> List[dict]:
        cap = self.cfg.float("OPENROUTER_MAX_PRICE_PER_MTOK_USD")
        out = []
        for m in self.models():
            pr = m.get("pricing") or {}
            try:
                p_in, p_out = float(pr.get("prompt")), float(pr.get("completion"))
            except (TypeError, ValueError):
                continue
            if p_in < 0 or p_out < 0 or max(p_in, p_out) * 1e6 > cap:
                continue
            params = m.get("supported_parameters") or []
            if need_tools and "tools" not in params:
                continue
            out.append({"id": m.get("id"), "in_per_mtok": p_in * 1e6, "out_per_mtok": p_out * 1e6,
                        "context": m.get("context_length"), "tools": "tools" in params})
        out.sort(key=lambda r: (r["in_per_mtok"] + 4 * r["out_per_mtok"], r["id"] or ""))
        return out[:limit]

    # ----------------------------------------------------------- estimates --
    @staticmethod
    def estimate_prompt_tokens(messages: List[dict], tools: Optional[List[dict]] = None) -> int:
        chars = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
        if tools:
            chars += len(json.dumps(tools))
        return int(chars / 3.0) + 16 * len(messages) + 32   # deliberately pessimistic

    def estimate_cost(self, model_id: str, messages: List[dict], max_tokens: int,
                      tools: Optional[List[dict]] = None) -> float:
        p_in, p_out = self.prices(model_id)
        return self.estimate_prompt_tokens(messages, tools) * p_in + int(max_tokens) * p_out

    def estimate_batch(self, model_id: str, calls: int, prompt_tokens: int, completion_tokens: int) -> float:
        p_in, p_out = self.prices(model_id)
        return calls * (prompt_tokens * p_in + completion_tokens * p_out) * ESTIMATE_PAD * self._ratio(model_id)

    # ---------------------------------------------------------------- key --
    def key_info(self) -> dict:
        code, data = self._http("GET", "/key", timeout=30)
        if code != 200:
            msg = (data.get("error") or {}).get("message") if isinstance(data, dict) else data
            raise OpenRouterError(f"GET /key failed (HTTP {code}): {msg}")
        return data.get("data", data)

    def sync_usage(self) -> Optional[dict]:
        try:
            info = self.key_info()
        except Exception:
            return None
        usage = info.get("usage")
        if usage is not None:
            self.guard.record_provider_usage(float(usage), info.get("limit"))
        self._paid_since_sync = 0
        return info

    # ---------------------------------------------------------------- chat --
    def chat(self, model: str, messages: List[dict], *, max_tokens: int, purpose: str,
             temperature: float = 0.0, seed: Optional[int] = None, tools: Optional[List[dict]] = None,
             response_format: Optional[dict] = None, cache_policy: str = "use", sample_index: int = 0,
             tag: str = "", extra: Optional[dict] = None, timeout: float = 180) -> ChatResult:
        if not self.cfg.bool("OPENROUTER_ENABLED"):
            raise OpenRouterDisabled("OPENROUTER_ENABLED=false")
        if not purpose or len(purpose.strip()) < 10:
            raise ValueError("every OpenRouter call needs a purpose string (>= 10 chars)")
        if not max_tokens or int(max_tokens) <= 0:
            raise ValueError("max_tokens is required and must be > 0")
        request = {"model": model, "messages": messages, "tools": tools or None,
                   "response_format": response_format, "temperature": temperature, "seed": seed,
                   "max_tokens": int(max_tokens), "sample_index": int(sample_index), "extra": extra or None}
        key = ResponseCache.make_key("openrouter", request)
        policy = resolve_policy(cache_policy, self.cache_mode)
        if policy in ("use", "only"):
            hit = self.cache.get(key)
            if hit is not None:
                res = ChatResult(**{**hit, "cached": True, "cost_usd": 0.0})
                self._log(res, tag, purpose, 0.0)
                return res
            if policy == "only":
                raise CacheMiss(f"OpenRouter cache miss in replay mode ({model})")
        p_in, p_out = self.check_allowed(model)
        base_estimate = (self.estimate_prompt_tokens(messages, tools) * p_in + int(max_tokens) * p_out) * ESTIMATE_PAD
        # self-calibration: if a model was ever billed above its estimate, scale future reservations up
        estimate = base_estimate * self._ratio(model) + 0.0005
        payload: Dict[str, Any] = {"model": model, "messages": messages, "max_tokens": int(max_tokens),
                                   "temperature": temperature}
        if seed is not None:
            payload["seed"] = int(seed)
        if tools:
            payload["tools"] = tools
        if response_format:
            payload["response_format"] = response_format
        if extra:
            payload.update(extra)
        last_err = ""
        for attempt in range(4):
            rid = self.guard.reserve(estimate, purpose, model)   # raises BudgetExceeded
            t0 = time.monotonic()
            try:
                code, data = self._http("POST", "/chat/completions", payload, timeout=timeout)
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
                # outcome unknown: assume we were charged (conservative), then retry
                self.guard.commit(rid, estimate, model, purpose, source="estimate-unknown-outcome")
                last_err = repr(exc)
                time.sleep(5 * (attempt + 1))
                continue
            latency = time.monotonic() - t0
            if code == 200 and isinstance(data, dict) and data.get("choices"):
                usage = data.get("usage") or {}
                t_in = int(usage.get("prompt_tokens") or 0)
                t_out = int(usage.get("completion_tokens") or 0)
                if usage.get("cost") is not None:
                    actual, source = float(usage["cost"]), "usage.cost"
                elif t_in or t_out:
                    actual, source = t_in * p_in + t_out * p_out, "computed-from-tokens"
                else:
                    actual, source = estimate, "estimate"
                self.guard.commit(rid, actual, model, purpose, t_in, t_out, source)
                if base_estimate > 0 and actual > base_estimate:
                    self._set_ratio(model, actual / base_estimate)
                msg = (data["choices"][0] or {}).get("message") or {}
                calls = []
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args) if args.strip() else {}
                        except json.JSONDecodeError:
                            args = {"_raw": args}
                    calls.append({"name": fn.get("name"), "arguments": args or {}, "id": tc.get("id")})
                res = ChatResult(content=msg.get("content") or "", tool_calls=calls, model=data.get("model") or model,
                                 provider="openrouter", prompt_tokens=t_in, completion_tokens=t_out,
                                 latency_s=latency, done_reason=(data["choices"][0] or {}).get("finish_reason") or "",
                                 cost_usd=actual, raw={"id": data.get("id"), "cost_source": source})
                if policy != "bypass-nostore":
                    stored = res.to_dict()
                    self.cache.put(key, "openrouter", model, request, stored, latency, t_in, t_out, actual)
                self._log(res, tag, purpose, actual)
                self._paid_since_sync += 1
                if self._paid_since_sync >= 10:
                    self.sync_usage()
                return res
            err = (data.get("error") or {}) if isinstance(data, dict) else {}
            last_err = f"HTTP {code}: {err.get('message') or data}"
            if code == 429:
                self.guard.release(rid, "429 rate limited")
                time.sleep(10 * (attempt + 1))
                continue
            if code == 402:
                self.guard.release(rid, "402 insufficient credits / key limit")
                self.guard.disable(f"OpenRouter returned 402: {err.get('message')}")
                raise BudgetExceeded(f"OpenRouter refused (402): {err.get('message')}")
            if 500 <= code < 600:
                self.guard.commit(rid, estimate, model, purpose, source="estimate-5xx")
                time.sleep(5 * (attempt + 1))
                continue
            self.guard.release(rid, last_err)
            raise OpenRouterError(last_err)
        raise OpenRouterError(f"OpenRouter request failed after retries: {last_err}")

    @staticmethod
    def _ratio(model: str) -> float:
        data = read_json(CALIBRATION, {}) or {}
        try:
            return max(1.0, float(data.get(model, 1.0)))
        except (TypeError, ValueError):
            return 1.0

    @staticmethod
    def _set_ratio(model: str, ratio: float) -> None:
        data = read_json(CALIBRATION, {}) or {}
        data[model] = max(float(data.get(model, 1.0) or 1.0), round(ratio * 1.1, 4))
        atomic_write_json(CALIBRATION, data)

    def _log(self, res: ChatResult, tag: str, purpose: str, cost: float) -> None:
        if not self.log_calls:
            return
        try:
            append_jsonl(paths.LLM_CALLS, {
                "ts": now_iso(), "provider": "openrouter", "model": res.model, "cached": res.cached,
                "latency_s": round(res.latency_s, 3), "tokens_in": res.prompt_tokens,
                "tokens_out": res.completion_tokens, "cost_usd": round(cost, 8), "tag": tag,
                "purpose": purpose[:120]})
        except Exception:
            pass
