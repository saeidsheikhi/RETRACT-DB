"""Single entry point for obtaining LLM clients and the configured models."""
from __future__ import annotations

import contextlib
import os
import threading
from typing import Optional

from .. import config as rconfig
from .. import paths
from ..util import file_lock
from .cache import ResponseCache
from .ollama import OllamaClient

_lock = threading.RLock()   # re-entrant: openrouter() calls _cache() while holding the lock
_clients = {}

ROLE_KEYS = {"primary": "PRIMARY_AGENT_MODEL", "second_family": "SECOND_FAMILY_MODEL", "judge": "JUDGE_MODEL"}


def _cache(cfg) -> ResponseCache:
    with _lock:
        c = _clients.get("cache")
        if c is None:
            c = ResponseCache(mode=cfg.str("RETRACT_LLM_CACHE_MODE"))
            _clients["cache"] = c
        return c


def ollama(cfg: Optional[rconfig.Config] = None) -> OllamaClient:
    """Client for the Ollama server at OLLAMA_BASE_URL. Creating it opens no connection."""
    cfg = cfg or rconfig.load()
    with _lock:
        if "ollama" in _clients:
            return _clients["ollama"]
    client = OllamaClient(cfg.str("OLLAMA_BASE_URL"), api_key=cfg.str("OLLAMA_API_KEY"),
                          basic_auth=cfg.str("OLLAMA_BASIC_AUTH"),
                          extra_headers=cfg.json("OLLAMA_EXTRA_HEADERS_JSON", {}),
                          timeout=cfg.float("OLLAMA_REQUEST_TIMEOUT_S"), max_concurrency=cfg.int("OLLAMA_MAX_CONCURRENCY"),
                          keep_alive=cfg.str("OLLAMA_KEEP_ALIVE"), cache=_cache(cfg),
                          cache_mode=cfg.str("RETRACT_LLM_CACHE_MODE"), name="primary")
    with _lock:
        _clients["ollama"] = client
    return client


def openrouter(cfg: Optional[rconfig.Config] = None):
    from .openrouter import OpenRouterClient
    cfg = cfg or rconfig.load()
    with _lock:
        c = _clients.get("openrouter")
        if c is None:
            c = OpenRouterClient(cfg, cache=_cache(cfg))
            _clients["openrouter"] = c
        return c


def selected_model(role: str = "primary") -> str:
    """Model name for a role: primary (agents and oracles), judge (baseline B6) or second_family (Tier 2a)."""
    key = ROLE_KEYS.get(role)
    if key is None:
        raise ValueError(f"unknown model role {role!r}; expected one of {sorted(ROLE_KEYS)}")
    name = rconfig.load().str(key)
    if not name:
        raise RuntimeError(f"no model configured for role '{role}': set {key} (see .env.example)")
    return name


def selected_models() -> dict:
    cfg = rconfig.load()
    return {role: cfg.str(key) for role, key in ROLE_KEYS.items() if cfg.str(key)}


def default_options(seed: int = 0, num_ctx: Optional[int] = None, **extra) -> dict:
    cfg = rconfig.load()
    opts = {"temperature": 0, "seed": int(seed), "num_ctx": int(num_ctx or cfg.int("OLLAMA_NUM_CTX"))}
    opts.update(extra)
    return opts


@contextlib.contextmanager
def experiment_lock():
    """Serialise experiment processes that send requests to the model server. Serving protocol 3 relies on every
    warm-up request being followed directly by its real request, so two experiment drivers must not interleave.
    Child processes of the holder inherit the lock through RETRACT_LLM_LOCK_HELD."""
    if os.environ.get("RETRACT_LLM_LOCK_HELD"):
        yield
        return
    with file_lock(paths.LOCKS / "job-llm.lock"):
        os.environ["RETRACT_LLM_LOCK_HELD"] = "1"
        try:
            yield
        finally:
            os.environ.pop("RETRACT_LLM_LOCK_HELD", None)
