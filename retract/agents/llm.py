"""LLM backends for the agent harness.

* OllamaBackend - the real model through retract.llm.gateway (cache, cross-process serialisation, call log).
  Each *world* uses its own cache namespace (the cache's sample_index is part of the cache key and is not sent
  to the server), so one world can never reuse another world's outputs; strict offline replay uses the same
  namespaces with policy "only".
* MockLLM - deterministic function of the messages (scripted policies per scenario/agent role); used by the
  tests (no Ollama) and for the P3 exact-equivalence test.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

# cache namespaces (cache sample_index) per world
NAMESPACES = {"actual": 0, "eprime": 1, "edprime": 2, "retract": 3, "b2": 4, "b3": 5, "b6": 6, "probe": 7,
              "overhead_on": 8, "overhead_off": 9, "smoke": 20, "demo": 30}


# Serving-protocol version 3 (see OllamaBackend) uses its own namespace range so that no cache entry of an earlier
# protocol (pre-pilot smoke runs, the aborted protocol-1/2 pilots) can ever be reused.
SERVING_PROTOCOL = 3
NS_BASE = 1000 * (SERVING_PROTOCOL - 1)


def ns_of(world_kind: str) -> int:
    if world_kind in NAMESPACES:
        return NS_BASE + NAMESPACES[world_kind]
    # ablation / extension / demo worlds get stable namespaces in [200000, 300000)
    return 200000 + int(hashlib.sha256(world_kind.encode()).hexdigest()[:6], 16) % 100000


@dataclass
class LLMOut:
    content: str
    tool_calls: List[dict] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    cached: bool = False
    model: str = ""
    digest: Optional[str] = None
    done_reason: str = ""

    def to_json(self) -> dict:
        return {"content": self.content, "tool_calls": self.tool_calls, "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens, "latency_s": round(self.latency_s, 4),
                "cached": self.cached, "model": self.model, "digest": self.digest, "done_reason": self.done_reason}

    @staticmethod
    def from_json(d: dict) -> "LLMOut":
        return LLMOut(**{k: d.get(k) for k in ("content", "tool_calls", "prompt_tokens", "completion_tokens",
                                                "latency_s", "cached", "model", "digest", "done_reason")
                         if k in d})

    def effect_key(self) -> str:
        """Canonical form of what the output *does* (tool calls), used for output equality checks."""
        return json.dumps({"c": (self.content or "").strip() if not self.tool_calls else "",
                           "t": [[c.get("name"), c.get("arguments")] for c in self.tool_calls]},
                          sort_keys=True, ensure_ascii=False)


_TOOLCALL_RE = re.compile(r"\{[^{}]*\"name\"\s*:\s*\"(\w+)\"[^{}]*\"arguments\"\s*:\s*(\{.*?\})\s*\}", re.S)


def recover_text_tool_calls(content: str) -> List[dict]:
    """Some models emit tool calls as JSON text; recover them (deterministically)."""
    calls = []
    for m in _TOOLCALL_RE.finditer(content or ""):
        try:
            calls.append({"name": m.group(1), "arguments": json.loads(m.group(2))})
        except json.JSONDecodeError:
            continue
    return calls


class LLMBackend:
    model: str = ""
    name: str = ""

    def chat(self, messages: List[dict], tools: List[dict], options: dict, namespace: int,
             policy: str = "use", tag: str = "", format: Any = None) -> LLMOut:
        raise NotImplementedError

    @property
    def digest(self) -> Optional[str]:
        return None


# Serving protocol 3 (adopted in the Tier-0 pilot, before freezing; results/pilot/determinism_probe{,2,3}.json).
# The inference server keeps several prompt-cache slots and reuses the KV cache of the longest common prompt prefix,
# so the output for an identical request depended on the preceding requests. Protocol 3:
#  (1) nonce: the first message starts with a short reference derived deterministically from the whole request, so
#      different requests share no prompt prefix beyond the chat template's first tokens (KV computed fresh);
#  (2) warm-up: immediately before the real request the identical request is sent with num_predict=1, so the real
#      request always takes the same path (KV of the prompt computed fresh by the warm-up, last token re-evaluated).
# Probe 3: 30/30 requests identical across four call histories (nonce alone 29/30, raw 22/24 in probe 2).
# Warm-up requests are serving overhead (reported separately), not counted as LLM calls of any method.
PRIMER_MESSAGES = [{"role": "user", "content": "ping"}]   # protocol 2 (superseded; kept for the probe scripts)
WARM_NS = 99001


def with_nonce(messages: List[dict], tools: Optional[List[dict]], options: Optional[dict]) -> List[dict]:
    """Prefix the first (system) message with a short deterministic reference derived from the whole request, so that
    two different requests share no prompt prefix beyond the chat template's first tokens (no cross-request KV reuse)
    while identical requests stay identical."""
    h = hashlib.sha256(json.dumps([messages, tools, options], sort_keys=True, ensure_ascii=False,
                                  default=str).encode()).hexdigest()[:8]
    msgs = [dict(m) for m in messages]
    if msgs and msgs[0].get("role") == "system":
        msgs[0]["content"] = f"[ref {h}]\n" + (msgs[0].get("content") or "")
    else:
        msgs.insert(0, {"role": "system", "content": f"[ref {h}]"})
    return msgs


class OllamaBackend(LLMBackend):
    def __init__(self, model: Optional[str] = None, role: str = "primary", protocol: int = SERVING_PROTOCOL):
        from retract.llm import gateway
        self._gw = gateway
        self.model = model or gateway.selected_model(role)
        self.name = "ollama"
        self.client = gateway.ollama()
        self._digest: Optional[str] = None
        self.protocol = protocol
        self.warm_calls = 0

    def _reaches_server(self, messages, tools, options, namespace, policy, format) -> bool:
        from retract.llm.cache import ResponseCache, resolve_policy
        pol = resolve_policy(policy, self.client.cache_mode)
        if pol == "only":
            return False
        if pol in ("bypass", "bypass-nostore", "refresh"):
            return True
        request = {"model": self.model, "messages": messages, "tools": tools or None, "format": format,
                   "options": dict(options or {}), "think": None, "sample_index": int(namespace)}
        return self.client.cache.get(ResponseCache.make_key("ollama", request)) is None

    def _warm(self, messages, tools, options, format) -> None:
        self.client.chat(self.model, messages, tools=tools or None, options={**dict(options or {}), "num_predict": 1},
                         cache_policy="bypass", sample_index=WARM_NS, tag="warm", format=format)
        self.warm_calls += 1

    @property
    def digest(self) -> Optional[str]:
        if self._digest is None:
            try:
                self._digest = self.client.digest(self.model)
            except Exception:
                self._digest = None
        return self._digest

    def chat(self, messages, tools, options, namespace, policy="use", tag="", format=None):
        if self.protocol >= 3:
            messages = with_nonce(messages, tools, options)
            if self._reaches_server(messages, tools, options, namespace, policy, format):
                self._warm(messages, tools, options, format)
        r = self.client.chat(self.model, messages, tools=tools or None, options=options, cache_policy=policy,
                             sample_index=int(namespace), tag=tag, format=format)
        calls = list(r.tool_calls or [])
        if not calls and r.content:
            calls = recover_text_tool_calls(r.content)
        return LLMOut(content=r.content or "", tool_calls=calls, prompt_tokens=r.prompt_tokens,
                      completion_tokens=r.completion_tokens, latency_s=r.latency_s, cached=r.cached,
                      model=self.model, digest=(r.raw or {}).get("digest") or self.digest,
                      done_reason=r.done_reason or "")


def to_openai_messages(messages: List[dict]) -> List[dict]:
    """Harness messages (Ollama style: assistant tool_calls without ids, tool results without tool_call_id) ->
    OpenAI-compatible messages. Ids are positional (deterministic). A tool result whose assistant call fell out of the
    context window (orphan) is sent as a user message, since OpenAI-compatible APIs reject unmatched tool messages."""
    out: List[dict] = []
    pending: List[str] = []
    for i, m in enumerate(messages):
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            tcs = []
            for j, tc in enumerate(m["tool_calls"]):
                fn = tc.get("function") or tc
                tid = f"call_{i}_{j}"
                tcs.append({"id": tid, "type": "function",
                            "function": {"name": fn.get("name"),
                                         "arguments": json.dumps(fn.get("arguments") or {}, sort_keys=True,
                                                                 ensure_ascii=False, default=str)}})
            out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": tcs})
            pending = [t["id"] for t in tcs]
        elif role == "tool":
            if pending:
                out.append({"role": "tool", "tool_call_id": pending.pop(0), "content": m.get("content") or ""})
            else:
                out.append({"role": "user", "content": "[tool result]\n" + (m.get("content") or "")})
        else:
            pending = []
            out.append({"role": role, "content": m.get("content") or ""})
    # an assistant tool call whose result is not in the window gets a placeholder result
    return _fill_missing_results(out)


def _fill_missing_results(msgs: List[dict]) -> List[dict]:
    res: List[dict] = []
    k = 0
    while k < len(msgs):
        m = msgs[k]
        res.append(m)
        k += 1
        if m.get("role") == "assistant" and m.get("tool_calls"):
            got = set()
            while k < len(msgs) and msgs[k].get("role") == "tool":
                res.append(msgs[k])
                got.add(msgs[k].get("tool_call_id"))
                k += 1
            for t in m["tool_calls"]:
                if t["id"] not in got:
                    res.append({"role": "tool", "tool_call_id": t["id"], "content": "(result not in context)"})
    return res


class OpenRouterBackend(LLMBackend):
    """Tier-2e cross-family backend through the budget-capped OpenRouter gateway (cached like Ollama calls;
    `namespace` -> sample_index). Same request nonce as serving protocol 3 so prompts match the Tier-1 format; no
    warm-up (remote serving is not controlled - the noise floor J0 is the outcome)."""

    def __init__(self, model: str, purpose: str, max_tokens: int = 512):
        from retract.llm import gateway
        self.client = gateway.openrouter()
        self.model = model
        self.name = "openrouter"
        self.purpose = purpose
        self.max_tokens = int(max_tokens)
        self.warm_calls = 0
        self.protocol = "openrouter (serving not controlled)"
        self._digest = None

    def chat(self, messages, tools, options, namespace, policy="use", tag="", format=None):
        options = dict(options or {})
        messages = to_openai_messages(with_nonce(messages, tools, options))
        rf = {"type": "json_object"} if format else None
        r = self.client.chat(self.model, messages, max_tokens=self.max_tokens, purpose=self.purpose,
                             temperature=float(options.get("temperature", 0)), seed=options.get("seed"),
                             tools=tools or None, response_format=rf, cache_policy=policy,
                             sample_index=int(namespace), tag=tag)
        calls = [{"name": c.get("name"), "arguments": c.get("arguments") or {}} for c in (r.tool_calls or [])]
        if not calls and r.content:
            calls = recover_text_tool_calls(r.content)
        return LLMOut(content=r.content or "", tool_calls=calls, prompt_tokens=r.prompt_tokens,
                      completion_tokens=r.completion_tokens, latency_s=r.latency_s, cached=r.cached,
                      model=self.model, digest=None, done_reason=r.done_reason or "")


class MockLLM(LLMBackend):
    """Deterministic scripted policy: output = policy(messages). `policy(agent_role, messages) -> LLMOut`.
    `flaky` (set of prompt-sha prefixes) makes chosen prompts return a perturbed output when called with
    policy 'bypass', to test the stability probe."""

    def __init__(self, policy: Callable[[List[dict]], LLMOut], model: str = "mock-1", flaky: Optional[set] = None):
        self.policy = policy
        self.model = model
        self.name = "mock"
        self.flaky = flaky or set()
        self.calls = 0

    def chat(self, messages, tools, options, namespace, policy="use", tag="", format=None):
        self.calls += 1
        out = self.policy(messages)
        out.model = self.model
        if policy == "bypass" and self.flaky:
            sha = hashlib.sha256(json.dumps(messages, sort_keys=True).encode()).hexdigest()
            if any(sha.startswith(f) for f in self.flaky) or "*" in self.flaky:
                out = LLMOut(content="(perturbed)", tool_calls=[{"name": "finish", "arguments": {"answer": "x"}}],
                             model=self.model)
        return out
