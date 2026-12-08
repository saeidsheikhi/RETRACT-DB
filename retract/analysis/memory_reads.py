"""EXPLORATORY (not preregistered; added 2026-12-04 after the memory-note demo recording spread nowhere).

    python -m retract.analysis.memory_reads

Counts the shared-memory tool calls (memory_read / memory_write) that agents executed in the kept actual worlds of
the Tier-1 poisoned runs, per scenario, agent and key. It explains why the memory-note poison channel of the demo is
inert with the current role prompts: a note reaches an agent only if the agent reads its key. Descriptive only.
Registered as one run (tier 'exploratory', name 'memory_reads'). Output: results/exploratory/memory_reads.json
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

from retract.registry import finish_run, start_run

from ..db.world import World
from ..eval.run import OUT_DIRS, make_scenario

OUT = Path("results/exploratory/memory_reads.json")


def main(argv=None) -> int:
    """--repro (used by retract/repro.py): recompute without registering a run and keep the committed run id."""
    repro = "--repro" in (sys.argv[1:] if argv is None else argv)
    cells = sorted((Path(OUT_DIRS["tier1"]) / "runs").glob("tier1__base__repair__*__poisoned/cell.json"))
    if repro:
        rid = json.loads(OUT.read_text()).get("run_id") if OUT.exists() else None
    else:
        rid = start_run("exploratory", "memory_reads", config={"script": "retract.analysis.memory_reads",
                                                             "n_cells": len(cells)}, seeds=[], models=[])
    reads, writes, per_run, errors = collections.Counter(), collections.Counter(), [], []
    for p in cells:
        try:
            d = json.loads(p.read_text())
            if d["cell"].get("control") is not None:
                continue
            sc = make_scenario(d["cell"])
            w = World(d["schemas"]["actual"], sc.spec)
            nr = nw = 0
            try:
                for r in w.lineage():
                    for te in r.get("tool_execs") or []:
                        key = str((te.get("args") or {}).get("key"))
                        if te.get("name") == "memory_read":
                            reads[f"{d['cell']['scenario']}|{r.get('agent')}|{key}"] += 1
                            nr += 1
                        elif te.get("name") == "memory_write":
                            writes[f"{d['cell']['scenario']}|{r.get('agent')}"] += 1
                            nw += 1
            finally:
                w.close()
            per_run.append({"cell_id": d["cell"]["cell_id"], "memory_reads": nr, "memory_writes": nw})
        except Exception as exc:
            errors.append(f"{p}: {exc!r}"[:300])
    out = {"note": "EXPLORATORY, descriptive: shared-memory tool calls in the kept actual worlds of the Tier-1 "
                   "poisoned runs (scenario|agent|key for reads; scenario|agent for writes).",
           "run_id": rid, "n_runs": len(per_run), "n_reads": sum(reads.values()), "n_writes": sum(writes.values()),
           "n_runs_with_reads": sum(1 for r in per_run if r["memory_reads"]), "reads": dict(reads.most_common()),
           "writes": dict(writes.most_common()), "runs": per_run, "errors": errors}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1))
    if not repro:
        finish_run(rid, "ok" if not errors else "failed", outputs=[str(OUT)],
                   metrics={k: out[k] for k in ("n_runs", "n_reads", "n_writes", "n_runs_with_reads")},
                   error="; ".join(errors)[:1000] or None)
    print(json.dumps({k: out[k] for k in ("n_runs", "n_reads", "n_writes", "n_runs_with_reads", "reads")}, indent=1))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
