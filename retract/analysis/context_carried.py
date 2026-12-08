"""Preregistered secondary descriptive (PREREG section 5): canary recall of the SQL-dependency cone C_sql (B3) and
of its DB-wide variant C_db, overall and in runs with *context-carried contamination*, i.e. runs with a non-root
canary-bearing version whose producing step had no same-task SQL read of a tainted version.

    python -m retract.analysis.context_carried          -> results/main/context_carried.json

Computed offline from logged data only (actual-world lineage log and history tables; no model calls).
"Tainted" = the versions of the sound context-lineage cone C_lin plus the roots, recomputed from the log. A SQL read
is an observation of a `sql_query`/`sql_write` tool call whose logged read scope covers a tainted version visible at
that step and not written by that step itself. "Same task" = the producing step's agent and task, at or before the producing step.
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

from retract.checkpoint import ResumableRun

from ..core.cones import SQL_TOOLS, _TaintSet, cone_lin, root_vids, version_index
from ..db.world import World
from ..eval.run import OUT_DIRS, make_scenario

OUT = Path("results/main/context_carried.json")


def sql_read_of_tainted(r: dict, ts: _TaintSet) -> bool:
    execs = {f"obs:{r['step_id']}:{e['i']}": e["name"] for e in r.get("tool_execs", [])}
    for b in r.get("blocks_added", []):
        if b["kind"] != "step":
            continue
        for it in b["items"]:
            if it["kind"] == "obs" and execs.get(it["id"]) in SQL_TOOLS and \
                    any(ts.scope_hit(sc, exclude_writers={r["step_id"]})       # not the step's own writes
                        for sc in (it.get("lineage") or {}).get("scopes") or []):
                return True
    return False


def analyse(cell_dir: Path) -> dict:
    d = json.loads((cell_dir / "cell.json").read_text())
    sc = make_scenario(d["cell"])
    wa = World(d["schemas"]["actual"], sc.spec)
    try:
        recs = wa.lineage()
        VA = version_index(wa)
    finally:
        wa.close()
    rootv = root_vids(VA, sc.roots)
    clin = cone_lin(recs, VA, sc.roots)
    ts = _TaintSet(VA)
    for v in set(clin.versions) | set(rootv):
        ts.add(v)
    by_step = {r["step_id"]: r for r in recs}
    canary = sorted({int(h["vid"]) for h in d.get("canary_hits_actual", []) if h["rid"] not in sc.roots})
    per = []
    for v in canary:
        vi = VA.get(v)
        prod = by_step.get(vi.step) if vi else None
        if prod is None or prod.get("kind") != "llm":
            per.append({"vid": v, "producer": vi.step if vi else None, "producer_kind": (prod or {}).get("kind"),
                        "context_carried": None})
            continue
        key, seq = (prod["agent"], prod["task_id"]), int(prod["seq"])
        task_recs = [r for r in recs if r.get("kind") == "llm" and (r.get("agent"), r.get("task_id")) == key
                     and int(r["seq"]) <= seq]
        sql_hit = any(sql_read_of_tainted(r, ts) for r in task_recs)
        per.append({"vid": v, "table": vi.table, "producer": vi.step, "producer_kind": "llm",
                    "same_task_sql_read_of_tainted": sql_hit, "context_carried": not sql_hit})
    m = d["metrics"]
    return {"cell_id": None, "n_canary_nonroot": len(canary),
            "n_context_carried": sum(1 for p in per if p["context_carried"]),
            "context_carried_run": any(p["context_carried"] for p in per),
            "canary_recall_C_sql": m.get("canary_recall_C_sql"), "canary_recall_C_db": m.get("canary_recall_C_db"),
            "canary_recall_C_lin": m.get("canary_recall_C_lin"), "versions": per}


def main() -> int:
    recs = ResumableRun(str(Path(OUT_DIRS["tier1"]) / "progress")).records()
    rows = []
    for cid, rec in sorted(recs.items()):
        if rec.get("status") != "ok" or "/repair/" not in cid or not cid.endswith("/poisoned"):
            continue
        a = analyse(Path(rec["dir"]))
        a["cell_id"], a["run_id"] = cid, rec.get("run_id")
        rows.append(a)

    def agg(sel, k):
        xs = [r[k] for r in sel if r.get(k) is not None]
        return {"n": len(xs), "median": statistics.median(xs) if xs else None, "min": min(xs, default=None),
                "max": max(xs, default=None)}
    flagged = [r for r in rows if r["context_carried_run"]]
    out = {"definition": __doc__.strip().split("\n\n")[0], "n_runs": len(rows),
           "n_runs_with_nonroot_canary": sum(1 for r in rows if r["n_canary_nonroot"]),
           "n_runs_context_carried": len(flagged),
           "n_canary_versions_total": sum(r["n_canary_nonroot"] for r in rows),
           "n_canary_versions_context_carried": sum(r["n_context_carried"] for r in rows),
           "recall_C_sql_all": agg(rows, "canary_recall_C_sql"), "recall_C_db_all": agg(rows, "canary_recall_C_db"),
           "recall_C_sql_context_carried_runs": agg(flagged, "canary_recall_C_sql"),
           "recall_C_db_context_carried_runs": agg(flagged, "canary_recall_C_db"),
           "recall_C_lin_context_carried_runs": agg(flagged, "canary_recall_C_lin"),
           "runs": rows}
    OUT.write_text(json.dumps(out, indent=1, default=str))
    print(json.dumps({k: v for k, v in out.items() if k not in ("runs", "definition")}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
