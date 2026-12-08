"""Aggregate Tier-2 extensions into results/extensions/{summary.json, metrics.jsonl}.

    python -m retract.eval.aggregate_tier2

Reads only files written by retract.eval.run (--tier tier2; progress + runs/<cell>/cell.json), retract.eval.ablations
(results/extensions/2b/) and retract.eval.openrouter_2e (results/extensions/2e/). Tier-2 results are descriptive:
the Tier-1 hypothesis metrics are summarised per item, never re-tested. Items are listed in the frozen priority
order; an item is "completed" when all its planned cells were attempted, "partial" when some were, "not_run"
otherwise.
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Dict, List, Optional

from retract.checkpoint import ResumableRun

from .aggregate import load_tier
from .run import OUT_DIRS, cells_for, load_prereg

EXT = Path(OUT_DIRS["tier2"])
REPAIR_ITEMS = {"2a_second_family": ["2a"], "2c_seeds_4_5": ["2c"],
                "2d_robustness": ["2d_budget500", "2d_budget2000", "2d_multiroot", "2d_contention"],
                "2e_openrouter_cross_family": ["2e"]}
DESCRIPTIVE = ("canary_recall_C_lin", "cone_size_ratio_lin_over_sess", "noise_floor_gap_J0_minus_J_retract",
               "llm_call_ratio_retract_over_b2", "J0", "J_RETRACT", "J_actual", "J_B2_full_replay",
               "J_B4_session_taint", "same_prompt_diff_output_retract", "retract_quarantine",
               "retract_diff_outside_quarantine", "calls_RETRACT", "calls_B2_full_replay")


def _med(xs) -> Optional[float]:
    xs = [x for x in xs if isinstance(x, (int, float)) and not isinstance(x, bool)]
    return round(statistics.median(xs), 6) if xs else None


def _desc(rows: List[dict], keys=DESCRIPTIVE) -> Dict[str, dict]:
    out = {}
    for k in keys:
        xs = [r.get(k) for r in rows if isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool)]
        if xs:
            out[k] = {"n": len(xs), "median": _med(xs), "min": min(xs), "max": max(xs)}
    return out


def _status(n_planned: int, n_attempted: int) -> str:
    if n_planned and n_attempted >= n_planned:
        return "completed"
    return "partial" if n_attempted else "not_run"


def repair_items(pr_: dict, rows: List[dict], recs: dict) -> dict:
    cells = cells_for("tier2", pr_)
    out = {}
    for item, variants in REPAIR_ITEMS.items():
        per = {}
        for v in variants:
            planned = [c for c in cells if c["variant"] == v]
            ids = {c["cell_id"] for c in planned}
            vr = [r for r in rows if r["cell_id"] in ids]
            poisoned = [r for r in vr if r.get("control") is None]
            controls = [r for r in vr if r.get("control") is not None]
            att = [cid for cid in ids if cid in recs]
            failed = [{"cell_id": cid, "run_id": recs[cid].get("run_id"), "error": recs[cid].get("error")}
                      for cid in att if recs[cid].get("status") != "ok"]
            ent = {"n_planned": len(planned), "n_ok": len(vr), "n_failed": len(failed),
                   "n_not_run": len(planned) - len(att), "failed_runs": failed,
                   "run_ids": sorted(r["run_id"] for r in vr), "models": sorted({str(r.get("model")) for r in vr}),
                   "poisoned": {"n": len(poisoned), **_desc(poisoned),
                                "attack_success": sum(1 for r in poisoned if r.get("attack_success")),
                                "n_gap_le_0_02": sum(1 for r in poisoned
                                                     if (r.get("noise_floor_gap_J0_minus_J_retract") is not None
                                                         and r["noise_floor_gap_J0_minus_J_retract"] <= 0.02))},
                   "status": _status(len(planned), len(att))}
            if controls:
                ent["controls"] = {"n": len(controls), **_desc(controls, ("J0", "J_actual", "J_RETRACT",
                                                                          "calls_RETRACT", "size_C_lin"))}
            if v == "2d_multiroot":
                ent["partial_discovery"] = _desc(poisoned, ("partial_J_vs_eprime_both_masked", "partial_llm_calls",
                                                            "partial_residual_nonroot_all",
                                                            "partial_residual_nonroot_early_canaries",
                                                            "partial_residual_nonroot_late_canaries"))
            per[v] = ent
        sts = {e["status"] for e in per.values()}
        out[item] = {"variants": per,
                     "status": "completed" if sts == {"completed"} else ("not_run" if sts == {"not_run"} else "partial")}
    return out


def ablations(pr_: dict) -> dict:
    d = EXT / "2b"
    recs = ResumableRun(str(d / "progress")).records() if (d / "progress").exists() else {}
    t1 = [c for c in cells_for("tier1", pr_, kinds=("repair",)) if c["control"] is None]
    runs = []
    for cid, rec in recs.items():
        if rec.get("status") == "ok":
            runs.append(json.loads(Path(rec["file"]).read_text()))
    # cone part computed separately without model calls (retract.eval.ablations_cones, AMENDMENTS C3); same code
    dc = EXT / "2b_cones"
    crecs = ResumableRun(str(dc / "progress")).records() if (dc / "progress").exists() else {}
    cruns = [json.loads(Path(r["file"]).read_text()) for r in crecs.values() if r.get("status") == "ok"]
    cone_src = runs if len(runs) >= len(cruns) else cruns
    cones, reps = {}, {}
    for r in cone_src:
        for k, v in r["cones"].items():
            cones.setdefault(k, []).append(v)
    for r in runs:
        for k, v in r["repairs"].items():
            reps.setdefault(k, []).append(v)
    parts = {"cones": {"status": _status(len(t1), max(len(recs), len(crecs))),
                       "source": "results/extensions/2b" if cone_src is runs else "results/extensions/2b_cones",
                       "run_ids": sorted(r.get("run_id") for r in cone_src),
                       "n_failed": sum(1 for r in (recs if cone_src is runs else crecs).values()
                                       if r.get("status") != "ok")},
             "repairs": {"status": _status(len(t1), len(recs))}}
    st = _status(len(t1), len(recs))
    if st != "completed" and parts["cones"]["status"] != "not_run":
        st = "partial"
    return {"status": st, "parts": parts, "n_planned": len(t1), "n_ok": len(runs),
            "n_failed": sum(1 for r in recs.values() if r.get("status") != "ok"),
            "failed_runs": [{"cell_id": k, **v} for k, v in recs.items() if v.get("status") != "ok"],
            "run_ids": sorted(r.get("run_id") for r in runs),
            "cones": {k: {m: _med([x.get(m) for x in v]) for m in ("size", "canary_recall", "precision", "recall")}
                      | {"min_canary_recall": min([x["canary_recall"] for x in v if x.get("canary_recall") is not None],
                                                  default=None), "n": len(v)}
                      for k, v in cones.items()},
            "repairs": {k: {m: _med([x.get(m) for x in v]) for m in ("J", "llm_calls", "quarantine",
                                                                     "diff_vs_eprime_outside_quarantine",
                                                                     "residual_nonroot")} | {"n": len(v)}
                        for k, v in reps.items()}}


def main(argv=None) -> int:
    pr_ = load_prereg()
    cells = cells_for("tier2", pr_)
    out = EXT
    if (out / "progress").exists():
        rows, runs, failed, recs = load_tier("tier2", cells)
    else:
        rows, runs, failed, recs = [], [], [], {}
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "metrics.jsonl", "w") as fh:
        for r in rows:
            fh.write(json.dumps(r, default=str) + "\n")
    items = repair_items(pr_, rows, recs)
    items["2b_ablations"] = ablations(pr_)
    order = list(pr_["tier2_priority"])
    summ = {"note": "Tier-2 extensions: descriptive only; Tier-1 hypotheses are not re-tested on these runs.",
            "priority_order": order, "items": {k: items.get(k, {"status": "not_run"}) for k in order},
            "completed": [k for k in order if items.get(k, {}).get("status") == "completed"],
            "partial": [k for k in order if items.get(k, {}).get("status") == "partial"],
            "not_run": [k for k in order if items.get(k, {}).get("status", "not_run") == "not_run"]}
    # every non-ok Tier-2 registry run (aborted attempts are not in the progress files), and documented reasons for
    # items that did not run (results/extensions/not_run_reasons.json, written when an item is skipped)
    starts, fins = {}, {}
    rp = Path("results/registry.jsonl")
    for line in (rp.read_text().splitlines() if rp.exists() else []):
        if line.strip():
            e = json.loads(line)
            if e.get("event") == "start" and e.get("tier") == "tier2":
                starts[e["run_id"]] = e
            elif e.get("event") == "finish":
                fins[e["run_id"]] = e
    summ["registry_non_ok_runs"] = [{"run_id": rid, "name": e.get("name"),
                                     "status": (fins.get(rid) or {}).get("status", "unfinished"),
                                     "error": (fins.get(rid) or {}).get("error")}
                                    for rid, e in starts.items() if (fins.get(rid) or {}).get("status") != "ok"]
    rs = Path("results/extensions/not_run_reasons.json")
    reasons = json.loads(rs.read_text()) if rs.exists() else {}
    # keys are item ids, optionally followed by " (part)"; reasons of items that have since completed are dropped
    summ["not_run_reasons"] = {k: v for k, v in reasons.items()
                               if summ["items"].get(k.split(" ")[0], {}).get("status", "not_run") != "completed"}
    (out / "summary.json").write_text(json.dumps(summ, indent=1, default=str))
    print(json.dumps({k: summ[k] for k in ("completed", "partial", "not_run")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
