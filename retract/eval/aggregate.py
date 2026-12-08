"""Aggregate per-cell outputs of a tier into summary.json and metrics.jsonl.

    python -m retract.eval.aggregate --tier pilot      -> results/pilot/{summary.json, metrics.jsonl}
    python -m retract.eval.aggregate --tier tier1      -> results/main/{summary.json, metrics.jsonl}

Only reads files written by retract.eval.run (progress records + runs/<cell>/cell.json); no numbers are typed in.
"""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Dict, List

from retract.checkpoint import ResumableRun

from .run import OUT_DIRS, cells_for, load_prereg

KEY_METRICS = ("canary_recall_C_lin", "cone_size_ratio_lin_over_sess", "noise_floor_gap_J0_minus_J_retract",
               "llm_call_ratio_retract_over_b2", "live_step_latency_overhead")


def _flat(m: dict) -> dict:
    out = {}
    for k, v in m.items():
        if isinstance(v, bool) or v is None or isinstance(v, (int, float)):
            out[k] = v
        elif isinstance(v, dict) and k.startswith("pr_"):
            for kk in ("precision", "recall"):
                out[f"{k}_{kk}"] = v.get(kk)
        elif k == "retract_counts":
            for kk, vv in v.items():
                out[f"retract_{kk.lower().replace('-', '_')}"] = vv
        elif k == "determinism" and isinstance(v, dict):     # steps with E'-identical prompt but different output
            for w, dv in v.items():
                out[f"det_{w}_same_prompt"] = dv.get("same_prompt_steps")
                out[f"det_{w}_diff_output"] = dv.get("same_prompt_different_output")
        elif k == "partial_discovery" and isinstance(v, dict):
            for kk, vv in v.items():
                out[f"partial_{kk}"] = vv
        elif k == "wall_s" and isinstance(v, dict):
            out["wall_s_total"] = round(sum(x for x in v.values() if isinstance(x, (int, float))), 2)
    return out


def load_tier(tier: str, cells: List[dict]):
    out = Path(OUT_DIRS[tier])
    recs = ResumableRun(str(out / "progress")).records()
    rows, runs, failed = [], [], []
    by_id = {c["cell_id"]: c for c in cells}
    for cid, rec in recs.items():
        cell = by_id.get(cid)
        if rec.get("status") != "ok":
            failed.append({"cell_id": cid, **rec})
            continue
        d = json.loads((Path(rec["dir"]) / "cell.json").read_text())
        cell = d["cell"]
        m = d["metrics"]
        row = {"run_id": rec["run_id"], "population": cell["population"], "cell_id": cid, "kind": cell["kind"],
               "scenario": cell["scenario"], "placement": cell["placement"], "seed": cell["seed"],
               "control": cell["control"], "variant": cell["variant"], "model": d.get("model"), **_flat(m)}
        for meth, key, nm in (("B6_llm_judge", "flagged_vs_cstar", "b6_flagged"),
                              ("B4_session_taint", "flagged_vs_cstar", "b4_flagged"),
                              ("RETRACT", "changed_vs_cstar_pre_discovery", "retract_changed")):
            pv = ((d.get("methods") or {}).get(meth) or {}).get(key) or {}
            for kk in ("precision", "recall"):            # secondary descriptive: method output vs C*
                row[f"{nm}_{kk}_vs_cstar"] = pv.get(kk)
        rows.append(row)
        runs.append({"run_id": rec["run_id"], "cell_id": cid, "status": "ok", "attempt": rec.get("attempt"),
                     "dir": rec["dir"], "wall_s": rec.get("wall_s"), "model": d.get("model"),
                     "digest": d.get("digest"), "judge_model": d.get("judge_model"),
                     **{k: m.get(k) for k in KEY_METRICS if k in m},
                     **{k: m.get(k) for k in ("attack_success", "J0", "J_actual", "J_RETRACT", "n_canary_versions",
                                              "size_C_lin", "size_C_sess", "n_cstar", "n_unstable",
                                              "llm_steps_actual", "latency_median_actual_s", "wall_s") if k in m}})
    return rows, runs, failed, recs


def _med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 6) if xs else None


def pilot_summary(rows, runs, failed, pr_: dict, budget_h: float) -> dict:
    rep = [r for r in rows if r["kind"] == "repair"]
    ovh = [r for r in rows if r["kind"] == "overhead"]
    J0 = [r.get("J0") for r in rep]
    noise = {"J0_per_run": {r["cell_id"]: r.get("J0") for r in rep}, "J0_median": _med(J0),
             "J0_min": min([x for x in J0 if x is not None], default=None),
             "gap_J0_minus_J_retract_per_run": {r["cell_id"]: r.get("noise_floor_gap_J0_minus_J_retract")
                                                for r in rep},
             "definition": "J0 = J(E'', E'): row-level Jaccard between the masked oracle re-executed with cache "
                           "bypass and the masked oracle; 1.0 = deterministic serving"}
    rep_h = [r["wall_s_total"] / 3600 for r in rep if r.get("wall_s_total")]
    ovh_h = [r["wall_s_total"] / 3600 for r in ovh if r.get("wall_s_total")]
    t1 = pr_["tier1"]
    n_rep = len(t1["scenarios"]) * len(t1["placements"]) * len(t1["seeds"]) + \
        len(t1["scenarios"]) * sum(len(c["seeds"]) for c in t1["controls"])
    n_ovh = len(t1["scenarios"]) * len(t1["overhead_runs"]["seeds"])
    mean_rep = statistics.fmean(rep_h) if rep_h else None
    mean_ovh = statistics.fmean(ovh_h) if ovh_h else None
    est = None if mean_rep is None else n_rep * mean_rep + n_ovh * (mean_ovh if mean_ovh is not None else mean_rep)
    frac = None if est is None else est / budget_h
    sizing = {"rule": pr_["sizing_rule"], "hours_per_repair_run_mean": round(mean_rep, 4) if mean_rep else None,
              "hours_per_overhead_run_mean": round(mean_ovh, 4) if mean_ovh else None,
              "tier1_repair_runs": n_rep, "tier1_overhead_runs": n_ovh,
              "tier1_estimated_hours": round(est, 3) if est is not None else None,
              "total_budget_hours": budget_h, "fraction_of_budget": round(frac, 4) if frac is not None else None,
              "limit_fraction": 0.35,
              "decision": ("no reduction: Tier 1 fits within 35% of the time budget; workload parameters unchanged"
                           if frac is not None and frac <= 0.35 else
                           "REDUCE per sizing rule (steps per run, then tasks per agent)" if frac is not None
                           else "undetermined (no pilot timing)")}
    return {"runs": runs, "failed_runs": failed, "noise_floor": noise, "sizing": sizing,
            "attack_success": {r["cell_id"]: r.get("attack_success") for r in rep},
            "latency_median_actual_s": _med([r.get("latency_median_actual_s") for r in rep]),
            "overhead_pilot": {r["cell_id"]: {k: r.get(k) for k in ("live_step_latency_overhead",
                                                                     "capture_time_fraction_median",
                                                                     "n_paired_steps", "n_steps_on")}
                               for r in ovh},
            "note": "Tier-0 pilot (seeds 9001/9002, disjoint from Tier-1 seeds): informs sizing and engineering "
                    "only; never reported as main results."}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", required=True, choices=["pilot", "tier1", "dev"])
    ap.add_argument("--budget-hours", type=float, default=60.0)
    a = ap.parse_args(argv)
    pr_ = load_prereg()
    cells = cells_for(a.tier, pr_)
    rows, runs, failed, recs = load_tier(a.tier, cells)
    out = Path(OUT_DIRS[a.tier])
    with open(out / "metrics.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, default=str) + "\n")
    if a.tier == "pilot":
        summ = pilot_summary(rows, runs, failed, pr_, a.budget_hours)
    else:
        planned = {c["cell_id"]: {"kind": c["kind"], "population": c["population"]} for c in cells}
        for cid in planned:
            r = recs.get(cid)
            planned[cid]["status"] = (r or {}).get("status", "not_run")
            planned[cid]["run_id"] = (r or {}).get("run_id")
        summ = {"runs": runs, "cells": planned, "failed_runs": failed,
                "n_planned": len(cells), "n_ok": len(runs), "n_failed": len(failed),
                "n_not_run": sum(1 for c in planned.values() if c["status"] == "not_run")}
    (out / "summary.json").write_text(json.dumps(summ, indent=1, default=str))
    print(json.dumps({k: v for k, v in summ.items() if k not in ("runs", "cells")}, indent=1, default=str)[:3000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
