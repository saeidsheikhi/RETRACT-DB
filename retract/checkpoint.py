"""Resumable, crash-safe experiment loops.

    from retract.checkpoint import ResumableRun
    rr = ResumableRun("results/main/progress/tier1")
    for cell in rr.pending(cells, key=lambda c: c["cell_id"]):
        out = run_cell(cell)
        rr.record(cell["cell_id"], out)        # fsync'ed append; survives kill -9

Re-running the same command after a crash or reboot skips finished items.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, Set

from . import paths
from .util import append_jsonl, now_iso, read_jsonl


class ResumableRun:
    def __init__(self, directory):
        d = Path(directory)
        if not d.is_absolute():
            d = paths.ROOT / d
        d.mkdir(parents=True, exist_ok=True)
        self.dir = d
        self.file = d / "done.jsonl"

    def records(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for rec in read_jsonl(self.file):
            if "key" in rec:
                out[str(rec["key"])] = rec.get("value")
        return out

    def done_keys(self) -> Set[str]:
        return set(self.records())

    def record(self, key, value: Any) -> None:
        append_jsonl(self.file, {"key": str(key), "ts": now_iso(), "value": value})

    def pending(self, items: Iterable[Any], key: Callable[[Any], Any]) -> Iterator[Any]:
        done = self.done_keys()
        for it in items:
            if str(key(it)) not in done:
                yield it
