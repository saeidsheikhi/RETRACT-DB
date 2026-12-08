"""SQLite response cache shared by all LLM clients (safe across processes).

Cache policies per call:
  "use"     - return a cached response if present, otherwise call and store (default)
  "bypass"  - always call; do not read the cache (still stores under the same key)
  "refresh" - always call and overwrite the cached entry
  "only"    - never call; raise CacheMiss if absent (strict replay, e.g. the demo's cached mode)
Global mode via RETRACT_LLM_CACHE_MODE: readwrite (default) | readonly | off | replay-strict.

The repository ships the recorded cache as ``cache/llm_cache.sqlite.xz``; it is unpacked to
``cache/llm_cache.sqlite`` the first time the default cache is opened (see ``ensure_unpacked``).
"""
from __future__ import annotations

import json
import lzma
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .. import paths
from ..util import canonical_json, file_lock, sha256_text


class CacheMiss(KeyError):
    pass


def ensure_unpacked(db: Optional[Path] = None, archive: Optional[Path] = None) -> bool:
    """Unpack the shipped cache archive next to it if the SQLite file does not exist yet.
    Returns True if the database exists afterwards. Safe when several processes start at once."""
    db = Path(db or paths.LLM_CACHE_DB)
    archive = Path(archive or paths.LLM_CACHE_ARCHIVE)
    if db.exists():
        return True
    if not archive.exists():
        return False
    db.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(str(db) + ".unpack.lock"):
        if db.exists():
            return True
        tmp = db.with_name(db.name + f".tmp{os.getpid()}")
        with lzma.open(archive, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(tmp, db)
    return True


class ResponseCache:
    def __init__(self, path: Optional[Path] = None, mode: str = "readwrite"):
        self.path = Path(path or paths.LLM_CACHE_DB)
        self.mode = mode
        self._local = threading.local()
        if mode != "off":
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if path is None:
                ensure_unpacked()
            con = self._con()
            con.execute("""CREATE TABLE IF NOT EXISTS responses (
                key TEXT PRIMARY KEY, provider TEXT, model TEXT, request TEXT, response TEXT,
                created_at REAL, latency_s REAL, tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL)""")
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(str(self.path), timeout=60, isolation_level=None)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("PRAGMA busy_timeout=60000")
            self._local.con = con
        return con

    @staticmethod
    def make_key(provider: str, request: dict) -> str:
        return sha256_text(provider + "\n" + canonical_json(request))

    def get(self, key: str) -> Optional[dict]:
        if self.mode == "off":
            return None
        row = self._con().execute("SELECT response FROM responses WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, provider: str, model: str, request: dict, response: dict,
            latency_s: float = 0.0, tokens_in: int = 0, tokens_out: int = 0, cost_usd: float = 0.0) -> None:
        if self.mode in ("off", "readonly", "replay-strict"):
            return
        for attempt in range(5):
            try:
                self._con().execute(
                    "INSERT OR REPLACE INTO responses VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (key, provider, model, canonical_json(request), json.dumps(response), time.time(),
                     latency_s, int(tokens_in or 0), int(tokens_out or 0), float(cost_usd or 0.0)))
                return
            except sqlite3.OperationalError:
                time.sleep(0.2 * (attempt + 1))

    def stats(self) -> dict:
        if self.mode == "off" or not self.path.exists():
            return {"entries": 0}
        row = self._con().execute(
            "SELECT COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0), "
            "COALESCE(SUM(cost_usd),0) FROM responses").fetchone()
        return {"entries": row[0], "tokens_in": row[1], "tokens_out": row[2], "cost_usd": row[3]}


def resolve_policy(policy: str, global_mode: str) -> str:
    if global_mode == "off":
        return "bypass-nostore"
    if global_mode == "replay-strict":
        return "only"
    if global_mode == "readonly" and policy in ("refresh",):
        return "bypass"
    return policy
