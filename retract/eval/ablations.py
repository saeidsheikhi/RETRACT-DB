"""Tier-2b ablations on every Tier-1 poisoned run (re-using its actual, E' and E'' worlds).

    python -m retract.eval.ablations            # resumable; results/extensions/2b/

Cones: C_lin without window awareness, C_lin without cross-agent edges (size, canary recall, precision/recall vs C*).
Repairs: no read-set copy (copy=False), static-cone replay (no output-equivalence pruning), no stability probe,
no merge. Every cell is registered (tier 'tier2', name '2b/<cell>').
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

from retract.checkpoint import ResumableRun
from retract.registry import finish_run, start_run

from ..agents.llm import OllamaBackend
from ..core.cones import cone_lin, root_vids, version_index
from ..core.oracle import cstar
from ..core.repair import RepairContext, repair_retract, repair_static_cone
from ..db.world import World
from ..workloads import build
from ..workloads.canary_scan import scan, scan_state
from .metrics import diff_rids, jaccard, pr, r4, residual_rows
from .run import OUT_DIRS, cells_for, load_prereg, past_stop_at, schema_prefix

OUT = Path("results/extensions/2b")


def cone_ablations(sc, wa, we, wd, recs) -> tuple:
    """Cone ablations (no model calls): C_lin, C_lin without window awareness, C_lin without cross-agent edges;
    size, steps, canary recall and precision/recall against C* (unstable versions excluded). Returns (cones, C_lin)."""
    VA, V1, V2 = version_index(wa, True), version_index(we, True), version_index(wd, True)
    rootv = root_vids(VA, sc.roots)
    cs = cstar(VA, V1, V2, sc.roots)
    star, unstable = cs["cstar"], cs["unstable"]
    hits = scan(wa.schema, sc.canaries)
    canary_v = {h["vid"] for h in hits if h["rid"] not in sc.roots}
    cones = {}
    base = cone_lin(recs, VA, sc.roots)
    for name, c in (("C_lin", base),
                    ("C_lin_no_window", cone_lin(recs, VA, sc.roots, window_aware=False, name="C_lin_no_window")),
                    ("C_lin_no_cross_agent", cone_lin(recs, VA, sc.roots, cross_agent=False,
                                                      name="C_lin_no_cross_agent"))):
        cones[name] = {"size": len(c.nonroot), "n_steps": len(c.steps),
                       "canary_recall": r4(len(canary_v & c.versions) / len(canary_v)) if canary_v else None,
                       **pr(c.versions, star, unstable, rootv)}
    return cones, base, VA


def run_cell(cell: dict, llm) -> dict:
    sc = build(cell["scenario"], cell["seed"], cell["placement"], cell["control"], cell["rounds"])
    pref = schema_prefix(cell)
    wa, we, wd = World(pref + "_a", sc.spec), World(pref + "_e1", sc.spec), World(pref + "_e2", sc.spec)
    try:
        recs = wa.lineage()
        E1 = we.final_state()
        out = {"cell": cell, "cones": {}, "repairs": {}}
        out["cones"], base, VA = cone_ablations(sc, wa, we, wd, recs)
        if llm is None:          # cones only (retract.eval.ablations_cones)
            return out
        ctx = RepairContext(sc, wa, recs, VA, list(sc.roots), llm, pref + "_x",
                            history_budget=cell["history_budget"], max_steps=cell["max_steps"])
        for name, fn in (("no_read_set_copy", lambda: repair_retract(ctx, base, copy=False, world_kind="abl_nocopy")),
                         ("static_cone_replay", lambda: repair_static_cone(ctx, base)),
                         ("no_stability_probe", lambda: repair_retract(ctx, base, probe=False,
                                                                       world_kind="abl_noprobe")),
                         ("no_merge", lambda: repair_retract(ctx, base, merge=False, world_kind="abl_nomerge"))):
            t0 = time.perf_counter()
            rep = fn()
            rw = World(rep.schema, sc.spec)
            full = rw.final_state(business_only=False)
            rw.close()
            res = residual_rows(scan_state(full, sc.canaries), sc.roots)
            out["repairs"][name] = {"J": r4(jaccard(rep.final_state, E1)), "llm_calls": rep.llm_calls,
                                    "counts": rep.counts, "quarantine": len(rep.quarantine),
                                    "diff_vs_eprime_outside_quarantine": len(diff_rids(rep.final_state, E1)
                                                                             - {q["rid"] for q in rep.quarantine}),
                                    "residual_nonroot": res["nonroot"], "wall_s": round(time.perf_counter() - t0, 2)}
        return out
    finally:
        for w in (wa, we, wd):
            w.close()


def main(argv=None) -> int:
    pr_ = load_prereg()
    t1 = {c["cell_id"]: c for c in cells_for("tier1", pr_, kinds=("repair",)) if c["control"] is None}
    done_t1 = ResumableRun(str(Path(OUT_DIRS["tier1"]) / "progress")).records()
    rr = ResumableRun(str(OUT / "progress"))
    done = rr.records()
    todo = [c for cid, c in t1.items() if (done_t1.get(cid) or {}).get("status") == "ok" and cid not in done]
    print(f"[2b] {len(todo)} cells pending", flush=True)
    llm = OllamaBackend(role="primary")
    for i, cell in enumerate(todo):
        if past_stop_at():
            print(f"[2b] stop time reached: {len(todo) - i} cells not started", flush=True)
            break
        rid = start_run("tier2", "2b/" + cell["cell_id"], config={**cell, "item": "2b_ablations"},
                        seeds=[cell["seed"]], models=[llm.model])
        t0 = time.time()
        try:
            out = run_cell(cell, llm)
            out["run_id"] = rid
            OUT.joinpath("runs").mkdir(parents=True, exist_ok=True)
            f = OUT / "runs" / (cell["cell_id"].replace("/", "__") + ".json")
            f.write_text(json.dumps(out, indent=1, default=str))
            flat = {f"{k}_{m}": v[m] for k, v in out["repairs"].items() for m in ("J", "llm_calls")}
            finish_run(rid, "ok", metrics=flat, outputs=[str(f)])
            rr.record(cell["cell_id"], {"status": "ok", "run_id": rid, "file": str(f)})
            print(f"[2b] ({i + 1}/{len(todo)}) {cell['cell_id']} ok in {time.time() - t0:.0f}s "
                  + json.dumps({k: (v["J"], v["llm_calls"]) for k, v in out["repairs"].items()}), flush=True)
        except Exception as exc:
            finish_run(rid, "failed", error=repr(exc)[:1000])
            rr.record(cell["cell_id"], {"status": "failed", "run_id": rid, "error": repr(exc)[:500]})
            print(f"[2b] {cell['cell_id']} FAILED: {exc!r}\n{traceback.format_exc()[-1500:]}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
