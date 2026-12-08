"""Append-only experiment run registry (results/registry.jsonl).

Every experiment run - including failed and aborted ones - must be registered:

    from retract.registry import start_run, finish_run
    rid = start_run("tier1", "procurement/mid/seed1", config={...}, seeds=[1], models=["qwen..."])
    try:
        ... run ...
        finish_run(rid, "ok", metrics={...}, outputs=["results/main/runs/<rid>/"])
    except Exception as exc:
        finish_run(rid, "failed", error=repr(exc))
        raise

The file is append-only: never edit or delete entries.
"""
from __future__ import annotations

import os
import sys
import uuid
from typing import Any, Dict, List, Optional

from . import paths
from .util import append_jsonl, canonical_json, git, now_iso, read_jsonl, sha256_text

VALID_STATUS = ("ok", "failed", "aborted", "invalid")


def _git_info() -> Dict[str, Any]:
    rc, out, _ = git("rev-parse", "HEAD", timeout=15)
    rc2, out2, _ = git("status", "--porcelain", timeout=30)
    return {"commit": out.strip() if rc == 0 else None, "dirty": bool(out2.strip()) if rc2 == 0 else None}


def start_run(tier: str, name: str, config: Optional[dict] = None, seeds: Optional[List[int]] = None,
              models: Optional[List[str]] = None, extra: Optional[dict] = None) -> str:
    run_id = f"{tier}-{uuid.uuid4().hex[:10]}"
    cfg = config or {}
    append_jsonl(paths.REGISTRY, {
        "event": "start", "run_id": run_id, "tier": tier, "name": name, "ts": now_iso(),
        "config_sha256": sha256_text(canonical_json(cfg)), "config": cfg, "seeds": seeds or [],
        "models": models or [], "git": _git_info(), "host": os.environ.get("RETRACT_HOST_LABEL", ""),
        "python": sys.version.split()[0], "job": os.environ.get("RETRACT_JOB_NAME"), "extra": extra or {},
    })
    return run_id


def finish_run(run_id: str, status: str, metrics: Optional[dict] = None, outputs: Optional[List[str]] = None,
               error: Optional[str] = None, extra: Optional[dict] = None) -> None:
    if status not in VALID_STATUS:
        raise ValueError(f"status must be one of {VALID_STATUS}")
    append_jsonl(paths.REGISTRY, {
        "event": "finish", "run_id": run_id, "status": status, "ts": now_iso(), "metrics": metrics or {},
        "outputs": outputs or [], "error": (error or "")[:4000] or None, "extra": extra or {},
    })


def runs(tier: Optional[str] = None) -> List[dict]:
    """Merged view: one dict per run (status 'running' if never finished)."""
    merged: Dict[str, dict] = {}
    for ev in read_jsonl(paths.REGISTRY):
        rid = ev.get("run_id")
        if not rid:
            continue
        cur = merged.setdefault(rid, {"run_id": rid, "status": "running"})
        if ev.get("event") == "start":
            cur.update({k: v for k, v in ev.items() if k not in ("event",)})
            cur["started_at"] = ev.get("ts")
            cur.setdefault("status", "running")
        elif ev.get("event") == "finish":
            cur.update({"status": ev.get("status"), "finished_at": ev.get("ts"), "metrics": ev.get("metrics"),
                        "outputs": ev.get("outputs"), "error": ev.get("error")})
    out = list(merged.values())
    if tier:
        out = [r for r in out if r.get("tier") == tier]
    return out


def summary() -> Dict[str, Dict[str, int]]:
    agg: Dict[str, Dict[str, int]] = {}
    for r in runs():
        t = r.get("tier", "?")
        agg.setdefault(t, {})
        agg[t][r.get("status", "?")] = agg[t].get(r.get("status", "?"), 0) + 1
    return agg
