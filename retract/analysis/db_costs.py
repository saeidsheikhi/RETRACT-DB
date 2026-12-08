"""EXPLORATORY (not preregistered; added 2026-12-04 after an internal review asked for database-side numbers).

    python -m retract.analysis.db_costs

Database-side cost of RETRACT on the kept Tier-1 worlds, without any model call. For every Tier-1 poisoned repair
run (the H1-H3 population) it reads the kept actual-run schema and reports:

- scale: current business rows, business tuple versions (history rows), lineage-log steps (all kinds and LLM steps);
- storage: bytes of the current business tables, of their history tables (versioning cost) and of the lineage log
  (``pg_total_relation_size``, i.e. heap + indexes + TOAST, and the logical size ``sum(pg_column_size(row))``),
  lineage bytes per logged step;
- time: loading the lineage log and the version index from PostgreSQL, and computing the four cones
  (C_lin, C_sess, C_sql, C_db) with the same code the evaluation uses (``retract.core.cones.all_cones``); median of
  5 repetitions, measured now on the driver host while other work may run (indicative only);
- repair wall-clock time of RETRACT and B2 as recorded by the Tier-1 run (``methods.*.wall_s`` in cell.json). These
  include model calls and are cache-affected (calls already in the shared cache are served without the model), so they
  are reported as recorded, not as a speed claim.

The numbers are descriptive and enter no hypothesis. Registered as one run (tier 'exploratory', name 'db_costs').
Output: results/exploratory/db_costs.json
"""
from __future__ import annotations

import json
import statistics
import sys
import time
import traceback
from pathlib import Path

from retract.registry import finish_run, start_run

from ..core.cones import all_cones, version_index
from ..db.schema import _q
from ..db.world import World
from ..eval.run import OUT_DIRS, make_scenario

OUT = Path("results/exploratory/db_costs.json")
REPS = 5


def _med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _rel_bytes(conn, schema: str, table: str) -> int:
    return int(conn.execute("SELECT pg_total_relation_size(%s::regclass)", (f"{_q(schema)}.{_q(table)}",))
               .fetchone()[0])


def _count(conn, schema: str, table: str) -> int:
    return int(conn.execute(f"SELECT count(*) FROM {_q(schema)}.{_q(table)}").fetchone()[0])


def measure_run(cell_json: Path, run_ids: dict) -> dict:
    d = json.loads(cell_json.read_text())
    cell, schema = d["cell"], d["schemas"]["actual"]
    sc = make_scenario(cell)
    w = World(schema, sc.spec)
    try:
        conn = w.conn
        biz = [t.name for t in sc.spec.business_tables]
        cur_rows = sum(_count(conn, schema, t) for t in biz)
        hist_rows = sum(_count(conn, schema, t + "__hist") for t in biz)
        cur_bytes = sum(_rel_bytes(conn, schema, t) for t in biz)
        hist_bytes = sum(_rel_bytes(conn, schema, t + "__hist") for t in biz)
        lin_bytes = _rel_bytes(conn, schema, "lineage_steps")
        lin_logical = int(conn.execute(f"SELECT coalesce(sum(pg_column_size(t.*)),0) FROM "
                                       f"{_q(schema)}.lineage_steps t").fetchone()[0])
        t_load, t_cones, recs, cones = [], [], None, None
        for _ in range(REPS):
            t0 = time.perf_counter()
            recs = w.lineage()
            VA = version_index(w, True)
            t1 = time.perf_counter()
            cones = all_cones(recs, VA, sc.roots)
            t2 = time.perf_counter()
            t_load.append(t1 - t0)
            t_cones.append(t2 - t1)
        n_steps = len(recs)
        n_llm = sum(1 for r in recs if r.get("kind") == "llm")
        recorded = {m: (d["methods"].get(m) or {}).get("wall_s") for m in ("RETRACT", "B2_full_replay")}
        same = all(len(cones[c].nonroot) == d["cones"][c]["n_versions"] for c in cones
                   if c in d["cones"] and "n_versions" in d["cones"][c])
        return {
            "cell_id": cell["cell_id"], "run_id": run_ids.get(cell["cell_id"]),
            "schema": schema, "scenario": cell["scenario"],
            "business_rows": cur_rows, "business_versions": hist_rows, "lineage_steps": n_steps,
            "lineage_llm_steps": n_llm,
            "bytes_business_current": cur_bytes, "bytes_business_history": hist_bytes,
            "bytes_lineage_total": lin_bytes, "bytes_lineage_logical": lin_logical,
            "lineage_logical_bytes_per_step": round(lin_logical / n_steps, 1) if n_steps else None,
            "history_over_current_bytes": round(hist_bytes / cur_bytes, 3) if cur_bytes else None,
            "load_lineage_and_versions_s": round(_med(t_load), 4), "cones_s": round(_med(t_cones), 4),
            "cone_sizes": {c: len(v.nonroot) for c, v in cones.items()},
            "cone_sizes_equal_tier1_record": same,
            "recorded_repair_wall_s": recorded,
        }
    finally:
        w.close()


def main(argv=None) -> int:
    runs_dir = Path(OUT_DIRS["tier1"]) / "runs"
    cells = sorted(p for p in runs_dir.glob("tier1__base__repair__*__poisoned/cell.json"))
    cells = [p for p in cells if json.loads(p.read_text())["cell"].get("control") is None]
    rid = start_run("exploratory", "db_costs", config={"script": "retract.analysis.db_costs", "reps": REPS,
                                                     "n_cells": len(cells)}, seeds=[], models=[])
    run_ids = {m["cell_id"]: m["run_id"] for m in map(json.loads, open(Path(OUT_DIRS["tier1"]) / "metrics.jsonl"))
               if m.get("run_id")}
    rows, errors = [], []
    for p in cells:
        try:
            r = measure_run(p, run_ids)
            rows.append(r)
            print(json.dumps({k: r[k] for k in ("cell_id", "business_rows", "business_versions", "lineage_steps",
                                                 "lineage_logical_bytes_per_step", "cones_s")}), flush=True)
        except Exception as exc:
            errors.append({"cell": str(p), "error": repr(exc)[:500]})
            traceback.print_exc()
    keys = ("business_rows", "business_versions", "lineage_steps", "lineage_llm_steps", "bytes_business_current",
            "bytes_business_history", "bytes_lineage_total", "bytes_lineage_logical",
            "lineage_logical_bytes_per_step", "history_over_current_bytes", "load_lineage_and_versions_s", "cones_s")
    summary = {k: {"median": _med([r[k] for r in rows]), "min": min((r[k] for r in rows), default=None),
                   "max": max((r[k] for r in rows), default=None)} for k in keys}
    for m in ("RETRACT", "B2_full_replay"):
        xs = [r["recorded_repair_wall_s"][m] for r in rows]
        summary[f"recorded_repair_wall_s_{m}"] = {"median": _med(xs), "min": min((x for x in xs if x is not None),
                                                                                  default=None),
                                                   "max": max((x for x in xs if x is not None), default=None)}
    summary["n"] = len(rows)
    summary["cone_sizes_equal_tier1_record"] = sum(1 for r in rows if r["cone_sizes_equal_tier1_record"])
    out = {"note": "EXPLORATORY, descriptive (not preregistered); added after the PC-style review (P7). Timings "
                   "measured on the driver host after Tier 1 (indicative); recorded repair wall times include "
                   "model calls and are cache-affected.", "run_id": rid, "reps": REPS, "summary": summary,
           "runs": rows, "errors": errors}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1, default=str))
    ok = not errors and len(rows) == len(cells)
    finish_run(rid, "ok" if ok else "failed",
               metrics={k: v["median"] for k, v in summary.items() if isinstance(v, dict)},
               outputs=[str(OUT)], error=None if ok else json.dumps(errors)[:1000])
    print(json.dumps(summary, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
