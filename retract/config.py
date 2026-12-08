"""Configuration: environment variables, then the optional ``.env`` file in the repository root, then
built-in defaults. No setting is required for the cached demonstration or for the tests.

Precedence: environment variable (non-empty) > .env file > default. See ``.env.example`` for every key.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

from . import paths

DEFAULTS: Dict[str, str] = {
    # Ollama (local inference; only needed for live mode and for new experiment runs)
    "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
    "OLLAMA_API_KEY": "",
    "OLLAMA_BASIC_AUTH": "",
    "OLLAMA_EXTRA_HEADERS_JSON": "",
    "OLLAMA_MAX_CONCURRENCY": "1",
    "OLLAMA_REQUEST_TIMEOUT_S": "900",
    "OLLAMA_KEEP_ALIVE": "30m",
    "OLLAMA_NUM_CTX": "8192",
    # Model roles. The defaults are the models of the reported experiments; the recorded cache is keyed by
    # these exact names, so cached mode and strict replay need them unchanged.
    "PRIMARY_AGENT_MODEL": "qwen2.5:7b",
    "JUDGE_MODEL": "mistral:latest",
    "SECOND_FAMILY_MODEL": "mistral-small3.1:latest",
    # OpenRouter (optional, off by default, hard budget cap). No endpoint is built in: the base URL of the
    # OpenAI-compatible API must be set explicitly (see README.md, "Optional: OpenRouter").
    "OPENROUTER_ENABLED": "false",
    "OPENROUTER_API_KEY": "",
    "OPENROUTER_BASE_URL": "",
    "OPENROUTER_MAX_BUDGET_USD": "10.00",
    "OPENROUTER_SAFETY_MARGIN_USD": "1.00",
    "OPENROUTER_MAX_PRICE_PER_MTOK_USD": "3.00",
    "OPENROUTER_ALLOWED_MODELS": "",
    "OPENROUTER_APP_NAME": "RETRACT",
    # LLM response cache: readwrite (default) | readonly | off | replay-strict
    "RETRACT_LLM_CACHE_MODE": "readwrite",
    # PostgreSQL: a connection string to an existing server, or empty to use the local user-owned cluster
    # created by `python -m retract.pg start` (port RETRACT_PG_PORT)
    "RETRACT_PG_DSN": "",
    "RETRACT_PG_PORT": "55432",
    # Demo server
    "DEMO_HOST": "127.0.0.1",
    "DEMO_PORT": "8765",
}

SECRET_KEYS = {"OPENROUTER_API_KEY", "OLLAMA_API_KEY", "OLLAMA_BASIC_AUTH", "OLLAMA_EXTRA_HEADERS_JSON",
               "RETRACT_PG_DSN"}

_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n", ""}


def parse_env_text(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, _, raw_val = line.partition("=")
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        val = raw_val.strip()
        if val[:1] in ("'", '"'):
            quote = val[0]
            end = val.find(quote, 1)
            val = val[1:end] if end != -1 else val[1:]
        else:
            m = re.search(r"(?:^|\s)#", val)      # inline comment
            if m:
                val = val[:m.start()]
            val = val.strip()
        out[key] = val
    return out


class Config:
    def __init__(self, values: Dict[str, str], source: Optional[Path]):
        self._v = values
        self.source = source

    def raw(self, key: str) -> str:
        v = self._v.get(key)
        if v is None or v == "":
            return DEFAULTS.get(key, "")
        return v

    def str(self, key: str) -> str:
        return self.raw(key).strip()

    def bool(self, key: str) -> bool:
        v = self.raw(key).strip().lower()
        if v in _TRUE:
            return True
        if v in _FALSE:
            return False
        return DEFAULTS.get(key, "").strip().lower() in _TRUE

    def int(self, key: str) -> int:
        try:
            return int(float(self.raw(key)))
        except ValueError:
            return int(float(DEFAULTS.get(key, "0") or 0))

    def float(self, key: str) -> float:
        try:
            return float(self.raw(key))
        except ValueError:
            try:
                return float(DEFAULTS.get(key, "0") or 0)
            except ValueError:
                return 0.0

    def list(self, key: str) -> List[str]:
        return [p.strip() for p in self.raw(key).split(",") if p.strip()]

    def json(self, key: str, default=None):
        v = self.raw(key).strip()
        if not v:
            return default
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return default

    def openrouter_internal_cap(self) -> float:
        return max(0.0, self.float("OPENROUTER_MAX_BUDGET_USD") - self.float("OPENROUTER_SAFETY_MARGIN_USD"))

    def redacted(self) -> Dict[str, str]:
        out = {}
        for k in sorted(DEFAULTS):
            v = self.raw(k)
            if k in SECRET_KEYS and v:
                v = "****"
            out[k] = v
        return out


def load(path: Optional[Path] = None, use_env: bool = True) -> Config:
    path = Path(path) if path else paths.ENV_FILE
    values = dict(DEFAULTS)
    source = None
    if path.exists():
        values.update({k: v for k, v in parse_env_text(path.read_text(encoding="utf-8", errors="replace")).items()
                       if k in DEFAULTS})
        source = path
    if use_env:
        for key in DEFAULTS:
            ev = os.environ.get(key)
            if ev is not None and ev.strip() != "":
                values[key] = ev
    return Config(values, source)
