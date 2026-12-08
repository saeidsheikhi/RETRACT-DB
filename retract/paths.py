"""Filesystem locations. Everything is relative to the repository root, which can be overridden with
the environment variable RETRACT_HOME (for example when the package is installed elsewhere)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("RETRACT_HOME") or Path(__file__).resolve().parent.parent).resolve()

ENV_FILE = Path(os.environ.get("RETRACT_ENV_FILE") or (ROOT / ".env"))

RESULTS = ROOT / "results"
CACHE = ROOT / "cache"
VAR = ROOT / ".retract"          # local runtime data (PostgreSQL cluster, locks, OpenRouter ledger); git-ignored
LOCKS = VAR / "locks"
BUDGET_DIR = VAR / "openrouter"
PG_FILE = VAR / "pg.json"

PREREG_DIR = ROOT / "preregistration"
PREREG_MD = PREREG_DIR / "PREREG.md"
PREREG_JSON = PREREG_DIR / "prereg.json"
AMENDMENTS_MD = PREREG_DIR / "AMENDMENTS.md"
PREREG_SUMS = PREREG_DIR / "SHA256SUMS"

REGISTRY = RESULTS / "registry.jsonl"
LLM_CALLS = RESULTS / "llm_calls.jsonl"
LLM_CACHE_DB = CACHE / "llm_cache.sqlite"
LLM_CACHE_ARCHIVE = CACHE / "llm_cache.sqlite.xz"


def rel(path) -> str:
    """Path relative to ROOT when possible (for display)."""
    p = Path(path)
    try:
        return str(p.resolve().relative_to(ROOT))
    except (ValueError, OSError):
        return str(p)
