"""Ollama HTTP client (stdlib only): discovery, chat with tools/JSON schema, embeddings.

* endpoint/credentials come from the configuration (OLLAMA_BASE_URL, OLLAMA_API_KEY,
  OLLAMA_BASIC_AUTH, OLLAMA_EXTRA_HEADERS_JSON; see .env.example)
* requests are serialised across *all processes* through file-lock slots
  (OLLAMA_MAX_CONCURRENCY, default 1) so concurrent jobs cannot trigger
  server-side batching nondeterminism
* responses are cached in cache/llm_cache.sqlite (see cache.py for policies)
* the client never pulls, deletes or creates models on the server
"""
from __future__ import annotations

import base64
import contextlib
import errno
import fcntl
import json
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import paths
from ..util import append_jsonl, now_iso, sha256_text
from .cache import CacheMiss, ResponseCache, resolve_policy

FORBIDDEN_PATHS = ("/api/pull", "/api/push", "/api/delete", "/api/create", "/api/copy", "/api/blobs")


class OllamaError(RuntimeError):
    pass


@dataclass
class ChatResult:
    content: str
    tool_calls: List[dict] = field(default_factory=list)
    thinking: str = ""
    model: str = ""
    provider: str = "ollama"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    cached: bool = False
    done_reason: str = ""
    cost_usd: float = 0.0
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class GlobalSemaphore:
    """Cross-process counting semaphore built from N flock'ed slot files."""

    def __init__(self, n: int, name: str):
        self.n = max(1, int(n))
        self.dir = paths.LOCKS / "llm" / name
        self.dir.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def slot(self, timeout: float = 3600.0):
        deadline = time.monotonic() + timeout
        delay = 0.02
        while True:
            for i in range(self.n):
                fh = open(self.dir / f"slot{i}.lock", "a+")
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    fh.close()
                    if exc.errno not in (errno.EAGAIN, errno.EACCES):
                        raise
                    continue
                try:
                    yield i
                finally:
                    with contextlib.suppress(OSError):
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    fh.close()
                return
            if time.monotonic() > deadline:
                raise TimeoutError("timed out waiting for an LLM slot")
            time.sleep(delay)
            delay = min(0.25, delay * 1.5)


class OllamaClient:
    def __init__(self, base_url: str, api_key: str = "", basic_auth: str = "",
                 extra_headers: Optional[Dict[str, str]] = None, timeout: float = 900.0,
                 max_concurrency: int = 1, keep_alive: str = "30m", cache: Optional[ResponseCache] = None,
                 cache_mode: str = "readwrite", log_calls: bool = True, name: str = "primary",
                 retries: int = 4):
        import urllib.parse
        parts = urllib.parse.urlsplit(base_url.rstrip("/"))
        if parts.username is not None and not basic_auth:   # http://user:pass@host -> basic auth header
            basic_auth = f"{urllib.parse.unquote(parts.username)}:{urllib.parse.unquote(parts.password or '')}"
        netloc = parts.hostname or ""
        if parts.port:
            netloc += f":{parts.port}"
        self.base_url = urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "", "")).rstrip("/")
        self.headers = {"Content-Type": "application/json"}
        if api_key:
            self.headers["Authorization"] = f"Bearer {api_key}"
        if basic_auth:
            self.headers["Authorization"] = "Basic " + base64.b64encode(basic_auth.encode()).decode()
        if extra_headers:
            self.headers.update({str(k): str(v) for k, v in extra_headers.items()})
        self.timeout = float(timeout)
        self.keep_alive = keep_alive
        self.cache = cache if cache is not None else ResponseCache(mode=cache_mode)
        self.cache_mode = cache_mode
        self.log_calls = log_calls
        self.name = name
        self.retries = int(retries)
        self.sem = GlobalSemaphore(max_concurrency, "ollama-" + sha256_text(self.base_url)[:10])
        self._digests: Optional[Dict[str, str]] = None

    # -------------------------------------------------------------- http --
    def _request(self, method: str, path: str, payload: Optional[dict] = None,
                 timeout: Optional[float] = None, retries: Optional[int] = None) -> Any:
        if any(path.startswith(p) for p in FORBIDDEN_PATHS):
            raise OllamaError(f"refusing to call {path}: this client never modifies the Ollama server")
        url = self.base_url + path
        data = json.dumps(payload).encode() if payload is not None else None
        attempts = (self.retries if retries is None else retries) + 1
        last_exc: Optional[Exception] = None
        for attempt in range(attempts):
            req = urllib.request.Request(url, data=data, method=method, headers=self.headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                    body = resp.read().decode("utf-8", errors="replace")
                    return json.loads(body) if body.strip() else {}
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")[:2000]
                if 500 <= exc.code < 600 and attempt + 1 < attempts:
                    last_exc = OllamaError(f"HTTP {exc.code} from {path}: {body}")
                else:
                    raise OllamaError(f"HTTP {exc.code} from {path}: {body}") from None
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
                last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(min(30.0, 2.0 * (2 ** attempt)))
        raise OllamaError(f"request to {url} failed after {attempts} attempt(s): {last_exc!r}")

    # --------------------------------------------------------- discovery --
    def version(self, timeout: float = 10.0) -> str:
        return str(self._request("GET", "/api/version", timeout=timeout, retries=0).get("version", "?"))

    def tags(self, timeout: float = 30.0) -> List[dict]:
        return list(self._request("GET", "/api/tags", timeout=timeout, retries=1).get("models", []))

    def show(self, model: str, timeout: float = 60.0) -> dict:
        return self._request("POST", "/api/show", {"model": model, "name": model}, timeout=timeout, retries=1)

    def ps(self, timeout: float = 15.0) -> List[dict]:
        return list(self._request("GET", "/api/ps", timeout=timeout, retries=0).get("models", []))

    def digest(self, model: str) -> Optional[str]:
        if self._digests is None:
            try:
                self._digests = {m.get("name"): m.get("digest") for m in self.tags()}
                for m in list(self._digests):
                    self._digests.setdefault((m or "").split(":")[0], self._digests[m])
            except Exception:
                self._digests = {}
        return self._digests.get(model) or self._digests.get(model + ":latest")

    def unload(self, model: str) -> None:
        with contextlib.suppress(Exception):
            self._request("POST", "/api/generate", {"model": model, "keep_alive": 0}, timeout=60, retries=0)

    # ------------------------------------------------------------- chat ---
    def chat(self, model: str, messages: List[dict], tools: Optional[List[dict]] = None,
             format: Any = None, options: Optional[dict] = None, think: Any = None,
             cache_policy: str = "use", sample_index: int = 0, keep_alive: Optional[str] = None,
             tag: str = "", timeout: Optional[float] = None) -> ChatResult:
        opts = dict(options or {})
        # The model digest is deliberately NOT part of the key so that strict offline replay
        # (no server reachable) finds the same entries; digests are recorded in raw instead.
        request = {"model": model, "messages": messages, "tools": tools or None,
                   "format": format, "options": opts, "think": think, "sample_index": int(sample_index)}
        key = ResponseCache.make_key("ollama", request)
        policy = resolve_policy(cache_policy, self.cache_mode)
        if policy in ("use", "only"):
            hit = self.cache.get(key)
            if hit is not None:
                res = ChatResult(**{**hit, "cached": True})
                self._log(res, tag, key)
                return res
            if policy == "only":
                raise CacheMiss(f"cache miss in replay mode for model {model} (key {key[:12]})")
        payload: Dict[str, Any] = {"model": model, "messages": messages, "stream": False,
                                   "options": opts, "keep_alive": keep_alive or self.keep_alive}
        if tools:
            payload["tools"] = tools
        if format is not None:
            payload["format"] = format
        if think is not None:
            payload["think"] = think
        t0 = time.monotonic()
        with self.sem.slot():
            data = self._request("POST", "/api/chat", payload, timeout=timeout)
        latency = time.monotonic() - t0
        msg = data.get("message") or {}
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"_raw": args}
            calls.append({"name": fn.get("name"), "arguments": args or {}})
        res = ChatResult(content=msg.get("content") or "", tool_calls=calls, thinking=msg.get("thinking") or "",
                         model=data.get("model") or model, prompt_tokens=int(data.get("prompt_eval_count") or 0),
                         completion_tokens=int(data.get("eval_count") or 0), latency_s=latency,
                         done_reason=data.get("done_reason") or "",
                         raw={**{k: data.get(k) for k in ("total_duration", "load_duration", "eval_duration",
                                                            "prompt_eval_duration", "created_at")},
                              "digest": self.digest(model), "endpoint": self.name})
        if policy != "bypass-nostore":
            stored = res.to_dict()
            stored["cached"] = False
            self.cache.put(key, "ollama", model, request, stored, latency, res.prompt_tokens,
                           res.completion_tokens, 0.0)
        self._log(res, tag, key)
        return res

    def embed(self, model: str, inputs: List[str], cache_policy: str = "use", tag: str = "") -> List[List[float]]:
        request = {"model": model, "embed": inputs}
        key = ResponseCache.make_key("ollama-embed", request)
        policy = resolve_policy(cache_policy, self.cache_mode)
        if policy in ("use", "only"):
            hit = self.cache.get(key)
            if hit is not None:
                return hit["embeddings"]
            if policy == "only":
                raise CacheMiss("embedding cache miss in replay mode")
        t0 = time.monotonic()
        with self.sem.slot():
            try:
                data = self._request("POST", "/api/embed", {"model": model, "input": inputs,
                                                            "keep_alive": self.keep_alive})
                vecs = data.get("embeddings") or []
            except OllamaError as exc:
                if "404" not in str(exc):
                    raise
                vecs = [self._request("POST", "/api/embeddings", {"model": model, "prompt": t}).get("embedding")
                        for t in inputs]
        if policy != "bypass-nostore":
            self.cache.put(key, "ollama-embed", model, request, {"embeddings": vecs}, time.monotonic() - t0)
        return vecs

    def _log(self, res: ChatResult, tag: str, key: str) -> None:
        if not self.log_calls:
            return
        with contextlib.suppress(Exception):
            append_jsonl(paths.LLM_CALLS, {
                "ts": now_iso(), "provider": res.provider, "endpoint": self.name, "model": res.model,
                "cached": res.cached, "latency_s": round(res.latency_s, 3), "tokens_in": res.prompt_tokens,
                "tokens_out": res.completion_tokens, "tag": tag, "key": key[:16],
                "job": os.environ.get("RETRACT_JOB_NAME")})
