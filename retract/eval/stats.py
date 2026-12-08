"""Statistics per prereg.json 'statistics': run-level bootstrap CIs for medians (10k resamples, 95% percentile),
paired Wilcoxon signed-rank tests (cost: RETRACT vs B2 LLM calls; agreement: J(R,E') of RETRACT vs B2, B3, B4),
matched-pairs rank-biserial effect sizes, median paired differences, Holm correction across the secondary tests.

    python -m retract.eval.stats --metrics results/main/metrics.jsonl --out results/stats.json
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
from pathlib import Path
from typing import Dict, List, Optional, Sequence

PRIMARY = ["canary_recall_C_lin", "cone_size_ratio_lin_over_sess", "noise_floor_gap_J0_minus_J_retract",
           "llm_call_ratio_retract_over_b2"]
DESCRIPTIVE = ["J0", "J_actual", "J_RETRACT", "J_B1_PITR", "J_B2_full_replay", "J_B3_sql_dependency",
               "J_B4_session_taint", "J_B5_delete_roots", "J_B6_llm_judge", "legit_RETRACT", "legit_B1_PITR",
               "legit_B4_session_taint", "legit_B6_llm_judge", "calls_RETRACT", "calls_B2_full_replay",
               "calls_B6_llm_judge", "residual_RETRACT", "residual_B3_sql_dependency", "residual_B4_session_taint",
               "residual_B5_delete_roots", "residual_B6_llm_judge", "canary_recall_C_sess", "canary_recall_C_sql",
               "canary_recall_C_db", "pr_C_lin_precision", "pr_C_lin_recall", "pr_C_sess_precision",
               "pr_C_sql_recall", "pr_C_db_recall", "scope_steps_rerun_over_sess", "scope_versions_changed_over_sess",
               "n_cstar", "n_unstable", "n_canary_versions", "size_C_lin", "size_C_sess", "size_C_sql", "size_C_db",
               "same_prompt_diff_output_retract", "same_prompt_diff_output_edprime", "retract_quarantine",
               "retract_cone_escapes", "latency_median_actual_s", "b6_flagged_precision_vs_cstar",
               "b6_flagged_recall_vs_cstar", "b4_flagged_precision_vs_cstar", "b4_flagged_recall_vs_cstar",
               "retract_changed_precision_vs_cstar", "retract_changed_recall_vs_cstar", "pr_C_sess_recall",
               "pr_C_sql_precision", "pr_C_db_precision", "retract_review", "retract_re_run", "retract_copy",
               "retract_invariant", "retract_unstable", "retract_probes"]
PAIRED = [("cost", "calls_RETRACT", "calls_B2_full_replay"),
          ("agreement", "J_RETRACT", "J_B2_full_replay"),
          ("agreement", "J_RETRACT", "J_B3_sql_dependency"),
          ("agreement", "J_RETRACT", "J_B4_session_taint")]


def bootstrap_median_ci(xs: Sequence[float], n_boot: int = 10000, seed: int = 12345) -> Optional[List[float]]:
    xs = list(xs)
    if not xs:
        return None
    rng = random.Random(seed)
    meds = sorted(statistics.median(rng.choices(xs, k=len(xs))) for _ in range(n_boot))
    return [meds[int(0.025 * n_boot)], meds[int(0.975 * n_boot) - 1]]


def rank_biserial(d: Sequence[float]) -> Optional[float]:
    """Matched-pairs rank-biserial correlation (Kerby): (sum of ranks of positive diffs - negative) / total."""
    nz = [x for x in d if x != 0]
    if not nz:
        return 0.0
    order = sorted(range(len(nz)), key=lambda i: abs(nz[i]))
    ranks = [0.0] * len(nz)
    i = 0
    while i < len(order):            # average ranks for ties in |d|
        j = i
        while j + 1 < len(order) and abs(nz[order[j + 1]]) == abs(nz[order[i]]):
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    pos = sum(r for r, x in zip(ranks, nz) if x > 0)
    neg = sum(r for r, x in zip(ranks, nz) if x < 0)
    return (pos - neg) / (pos + neg)


def wilcoxon(a: Sequence[float], b: Sequence[float]) -> dict:
    from scipy.stats import wilcoxon as _w
    d = [x - y for x, y in zip(a, b)]
    out = {"n_pairs": len(d), "n_nonzero": sum(1 for x in d if x != 0),
           "median_paired_difference": statistics.median(d) if d else None,
           "rank_biserial": rank_biserial(d)}
    if out["n_nonzero"] == 0:
        out.update({"statistic": None, "p_value": 1.0, "note": "all paired differences are zero"})
        return out
    r = _w(a, b, zero_method="wilcox", alternative="two-sided")
    out.update({"statistic": float(r.statistic), "p_value": float(r.pvalue)})
    return out


def holm(ps: List[float]) -> List[float]:
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    adj = [0.0] * m
    run = 0.0
    for rank, i in enumerate(order):
        run = max(run, min(1.0, (m - rank) * ps[i]))
        adj[i] = run
    return adj


def compute(rows: List[dict], population: str = "tier1_poisoned") -> dict:
    sel = [r for r in rows if population in (r.get("population") or [])]
    desc = {}
    for k in PRIMARY + DESCRIPTIVE:
        xs = [float(r[k]) for r in sel if r.get(k) is not None and not isinstance(r.get(k), (dict, list))]
        if not xs:
            desc[k] = {"n": 0}
            continue
        desc[k] = {"n": len(xs), "median": statistics.median(xs), "mean": statistics.fmean(xs), "min": min(xs),
                   "max": max(xs), "ci95_median": bootstrap_median_ci(xs)}
    tests = []
    for kind, a, b in PAIRED:
        pairs = [(float(r[a]), float(r[b])) for r in sel if r.get(a) is not None and r.get(b) is not None]
        t = {"family": "secondary", "kind": kind, "a": a, "b": b, **wilcoxon([x for x, _ in pairs],
                                                                            [y for _, y in pairs])}
        tests.append(t)
    adj = holm([t["p_value"] for t in tests])
    for t, p in zip(tests, adj):
        t["p_holm"] = p
    by_group = {}
    for key in ("scenario", "placement"):
        g: Dict[str, dict] = {}
        for val in sorted({r.get(key) for r in sel}):
            sub = [r for r in sel if r.get(key) == val]
            g[str(val)] = {k: (statistics.median([float(r[k]) for r in sub if r.get(k) is not None])
                               if any(r.get(k) is not None for r in sub) else None) for k in PRIMARY + ["J0", "J_RETRACT",
                                                                                                         "J_B2_full_replay"]}
            g[str(val)]["n"] = len(sub)
        by_group[key] = g
    return {"population": population, "n_runs": len(sel), "run_ids": [r["run_id"] for r in sel],
            "descriptive": desc, "tests": tests, "by_group": by_group,
            "method": "bootstrap 10000 resamples (seed 12345), 95% percentile intervals for medians; Wilcoxon "
                      "signed-rank (two-sided, zero_method=wilcox); matched-pairs rank-biserial; Holm across the "
                      "secondary tests"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--metrics", default="results/main/metrics.jsonl")
    ap.add_argument("--out", default="results/stats.json")
    ap.add_argument("--population", default="tier1_poisoned")
    a = ap.parse_args(argv)
    rows = [json.loads(l) for l in Path(a.metrics).read_text().splitlines() if l.strip()]
    res = compute(rows, a.population)
    # controls and overhead (descriptive)
    res["controls"] = {r["cell_id"]: {k: r.get(k) for k in ("J0", "J_actual", "J_RETRACT", "calls_RETRACT",
                                                             "size_C_lin", "retract_re_run", "retract_invariant",
                                                             "noise_floor_gap_J0_minus_J_retract")}
                       for r in rows if "tier1_control" in (r.get("population") or [])}
    ovh = [r for r in rows if "tier1_overhead" in (r.get("population") or [])]
    res["overhead"] = {"n": len(ovh), "runs": {r["cell_id"]: {k: r.get(k) for k in (
        "live_step_latency_overhead", "capture_time_fraction_median", "capture_s_median", "non_llm_overhead_median",
        "n_paired_steps", "n_steps_on")} for r in ovh}}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps({"n_runs": res["n_runs"], "tests": [{k: t[k] for k in ("a", "b", "p_value", "p_holm",
                                                                             "median_paired_difference")}
                                                          for t in res["tests"]]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
