"""Regenerate the result figures and the table of reported numbers from results/.

    python -m retract.analysis.make_figures

Inputs: results/main/{summary.json,metrics.jsonl}, results/stats.json, results/hypotheses.json,
results/pilot/summary.json, results/extensions/summary.json (optional), results/demo/recorded.json and the
exploratory result files.
Outputs: results/figures/{cone_sizes,cost_vs_agreement}.png and results/reported_numbers.csv, one row per
reported number (name, value, source file); these are the numbers quoted in the accompanying paper, and the
tables of RESULTS.md are built from the same files by retract.analysis.results_md.
Colours: categorical slots 1-3 of the reference palette (validated all-pairs, light mode) + neutral grey for
de-emphasised baselines; identity is always also given by direct labels.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from pathlib import Path
from typing import Dict, List, Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

FIG = Path("results/figures")
NUMBERS = Path("results/reported_numbers.csv")
BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
GREY, INK, INK2, GRID = "#9c9c9c", "#191919", "#666666", "#e6e6e6"
plt.rcParams.update({"font.family": "serif", "font.size": 7.5, "axes.edgecolor": INK2, "axes.labelcolor": INK,
                     "xtick.color": INK2, "ytick.color": INK2, "axes.linewidth": 0.6, "pdf.fonttype": 42,
                     "axes.spines.top": False, "axes.spines.right": False})
METHOD_LABEL = {"RETRACT": "RETRACT", "B1_PITR": "B1 PITR", "B2_full_replay": "B2 full replay",
                "B3_sql_dependency": "B3 SQL-dep.", "B4_session_taint": "B4 session taint",
                "B5_delete_roots": "B5 delete roots", "B6_llm_judge": "B6 LLM judge"}


def load_jsonl(p: Path) -> List[dict]:
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


def med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


# --------------------------------------------------------------------------------------------- figures --
def cone_sizes(rows: List[dict], out: Path) -> dict:
    cats = [("size_C_sess", "C_sess\n(B4)", GREY), ("size_C_sql", "C_sql\n(B3)", GREY),
            ("size_C_db", "C_db\n(DB lin.)", GREY), ("size_C_lin", "C_lin\n(RETRACT)", BLUE),
            ("n_cstar", "C*\n(oracle)", ORANGE)]
    data = [[r[k] for r in rows if r.get(k) is not None] for k, _, _ in cats]
    fig, ax = plt.subplots(figsize=(3.45, 1.55))
    for i, (vals, (k, lab, col)) in enumerate(zip(data, cats)):
        if not vals:
            continue
        bp = ax.boxplot([vals], positions=[i], widths=0.5, patch_artist=True, showfliers=False,
                        medianprops={"color": INK, "lw": 1.2}, whiskerprops={"color": col, "lw": 0.8},
                        capprops={"color": col, "lw": 0.8}, boxprops={"facecolor": col + "33", "edgecolor": col,
                                                                    "lw": 0.9})
        xs = [i + (j % 7 - 3) * 0.035 for j in range(len(vals))]
        ax.scatter(xs, vals, s=6, color=col, alpha=0.75, lw=0, zorder=3)
    ax.set_xticks(range(len(cats)))
    ax.set_xticklabels([c[1] for c in cats], fontsize=6.5)
    ax.set_ylabel("tainted tuple versions\n(excl. roots), per run", fontsize=6.5)
    ax.yaxis.grid(True, color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    fig.savefig(out, bbox_inches="tight", pad_inches=0.02, dpi=300)
    plt.close(fig)
    return {k: med(d) for (k, _, _), d in zip(cats, data)}


def cost_vs_agreement(rows: List[dict], out: Path) -> None:
    """Per run: LLM invocations vs J(repaired, E'). RETRACT and B2 of the same run are joined by a thin line
    (same branch point; B2 re-runs every step from the first tainted step on). Noise floor: median and IQR of J0 = J(E'', E')."""
    from matplotlib.patches import Patch
    fig, ax = plt.subplots(figsize=(3.45, 1.85))
    handles = []
    j0 = sorted(r["J0"] for r in rows if r.get("J0") is not None)
    if j0:
        q = statistics.quantiles(j0, n=4, method="inclusive") if len(j0) > 1 else [j0[0], j0[0], j0[0]]
        ax.axhspan(q[0], max(q[2], q[0] + 0.002), color=GRID, zorder=0)
        ax.axhline(q[1], color=INK2, lw=0.6, zorder=1)
        handles.append(Patch(facecolor=GRID, edgecolor=INK2, lw=0.4,
                             label="noise floor J0=J(E'',E'): median, IQR"))
    for r in rows:
        a, b = (r.get("calls_RETRACT"), r.get("J_RETRACT")), (r.get("calls_B2_full_replay"), r.get("J_B2_full_replay"))
        if None not in a and None not in b:
            ax.plot([a[0], b[0]], [a[1], b[1]], color=GREY, lw=0.4, alpha=0.6, zorder=2)
    series = [("RETRACT", "calls_RETRACT", "J_RETRACT", BLUE, "o"),
              ("B2 full replay", "calls_B2_full_replay", "J_B2_full_replay", ORANGE, "s"),
              ("B6 LLM judge", "calls_B6_llm_judge", "J_B6_llm_judge", AQUA, "^")]
    for lab, xk, yk, col, mk in series:
        pts = [(r[xk], r[yk]) for r in rows if r.get(xk) is not None and r.get(yk) is not None]
        if not pts:
            continue
        handles.append(ax.scatter([p[0] for p in pts], [p[1] for p in pts], s=12, color=col, marker=mk, label=lab,
                                  lw=0.4, edgecolor="white", zorder=3))
    zero = [("B1", "J_B1_PITR"), ("B3", "J_B3_sql_dependency"), ("B4", "J_B4_session_taint"),
            ("B5", "J_B5_delete_roots")]
    zs = [r[k] for r in rows for _, k in zero if r.get(k) is not None]
    if zs:
        handles.append(ax.scatter([0] * len(zs), zs, s=8, color=GREY, marker="D", label="B1/B3/B4/B5 (no LLM)",
                                  lw=0, zorder=2))
    ja = [r["J_actual"] for r in rows if r.get("J_actual") is not None]
    if ja:
        ax.axhline(med(ja), color=INK2, lw=0.6, ls=":")
        ax.text(0.99, med(ja), "unrepaired (median)", transform=ax.get_yaxis_transform(), ha="right", va="top",
                fontsize=5.8, color=INK2)
    ax.set_xlabel("LLM invocations for the repair (per run; lines join RETRACT and B2 of one run)", fontsize=6.2)
    ax.set_ylabel("agreement with oracle\nJ(repaired, E')", fontsize=6.5)
    ax.yaxis.grid(True, color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    ax.legend(handles=handles, fontsize=5.4, frameon=True, framealpha=0.9, edgecolor="none", loc="lower right",
              handletextpad=0.3, borderaxespad=0.2)
    fig.savefig(out, bbox_inches="tight", pad_inches=0.02, dpi=300)
    plt.close(fig)


# ------------------------------------------------------------------------------------- tables / macros --
def fmt(x, nd=2):
    return "n/a" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


class NumberTable:
    """Collects the reported numbers and writes them as CSV (name, value, source). `fmt` is the display format
    of the number; a missing value is written as n/a."""

    def __init__(self, path):
        self.path = Path(path)
        self.items: List[tuple] = []

    def add(self, key: str, value, fmt: Optional[str] = None, source: str = "") -> str:
        text = "n/a" if value is None else (fmt.format(value) if fmt else str(value))
        self.items.append((key, text, source))
        return key

    def write(self) -> str:
        seen = set()
        for name, _, _ in self.items:
            if name in seen:
                raise ValueError(f"duplicate reported number {name}")
            seen.add(name)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["name", "value", "source"])
            w.writerows(self.items)
        return str(self.path)


def macros(rows, summ, stats, hyp, pilot, ext, demo, path=None) -> None:
    mw = NumberTable(path or NUMBERS)
    src_m, src_h, src_s = "results/main/metrics.jsonl", "results/hypotheses.json", "results/stats.json"
    mw.add("NRuns", len(rows), source=src_m)
    mw.add("NPlanned", summ.get("n_planned"), source="results/main/summary.json")
    mw.add("NFailed", summ.get("n_failed"), source="results/main/summary.json")
    mw.add("NAttackSuccess", sum(1 for r in rows if r.get("attack_success")), source=src_m)
    for hid, h in (hyp.get("hypotheses") or {}).items():
        mw.add(f"{hid}Value", h.get("value"), "{:.3f}" if isinstance(h.get("value"), float) else None, source=src_h)
        mw.add(f"{hid}Status", h.get("status"), source=src_h)
        mw.add(f"{hid}N", h.get("n"), source=src_h)
        ci = h.get("ci95")
        mw.add(f"{hid}CILo", ci[0] if ci else None, "{:.3f}", source=src_h)
        mw.add(f"{hid}CIHi", ci[1] if ci else None, "{:.3f}", source=src_h)
    d = stats.get("descriptive", {})

    def dm(key, name, f="{:.3f}"):
        v = (d.get(key) or {}).get("median")
        mw.add(name, v, f, source=f"{src_s} descriptive.{key}.median")
    for key, name, f in [("J0", "MedJZero", "{:.3f}"), ("J_actual", "MedJActual", "{:.3f}"),
                         ("J_RETRACT", "MedJRetract", "{:.3f}"), ("J_B2_full_replay", "MedJBTwo", "{:.3f}"),
                         ("J_B1_PITR", "MedJBOne", "{:.3f}"), ("J_B3_sql_dependency", "MedJBThree", "{:.3f}"),
                         ("J_B4_session_taint", "MedJBFour", "{:.3f}"), ("J_B6_llm_judge", "MedJBSix", "{:.3f}"),
                         ("calls_RETRACT", "MedCallsRetract", "{:.0f}"), ("calls_B2_full_replay", "MedCallsBTwo",
                                                                          "{:.0f}"),
                         ("legit_B1_PITR", "MedLegitBOne", "{:.3f}"), ("legit_RETRACT", "MedLegitRetract", "{:.3f}"),
                         ("legit_B4_session_taint", "MedLegitBFour", "{:.3f}"),
                         ("canary_recall_C_sql", "MedRecallCsql", "{:.2f}"),
                         ("canary_recall_C_db", "MedRecallCdb", "{:.2f}"),
                         ("pr_C_lin_precision", "MedPrecClin", "{:.2f}"), ("pr_C_lin_recall", "MedRecClin", "{:.2f}"),
                         ("size_C_lin", "MedSizeClin", "{:.0f}"), ("size_C_sess", "MedSizeCsess", "{:.0f}"),
                         ("n_cstar", "MedSizeCstar", "{:.0f}"),
                         ("scope_steps_rerun_over_sess", "MedScopeSteps", "{:.2f}"),
                         ("scope_versions_changed_over_sess", "MedScopeVersions", "{:.2f}"),
                         ("residual_B3_sql_dependency", "MedResidualBThree", "{:.0f}"),
                         ("latency_median_actual_s", "MedStepLatency", "{:.2f}"),
                         ("pr_C_db_recall", "MedRecCdb", "{:.2f}"), ("pr_C_db_precision", "MedPrecCdb", "{:.2f}"),
                         ("b6_flagged_precision_vs_cstar", "MedPrecBSix", "{:.2f}"),
                         ("b6_flagged_recall_vs_cstar", "MedRecBSix", "{:.2f}"),
                         ("retract_changed_precision_vs_cstar", "MedPrecRetractChanged", "{:.2f}"),
                         ("retract_changed_recall_vs_cstar", "MedRecRetractChanged", "{:.2f}")]:
        dm(key, name, f)
    for t in stats.get("tests", []):
        nm = {"J_B2_full_replay": "BTwo", "J_B3_sql_dependency": "BThree", "J_B4_session_taint": "BFour",
              "calls_B2_full_replay": "Cost"}[t["b"]]
        mw.add(f"Test{nm}P", t.get("p_holm"), "{:.3g}", source=f"{src_s} tests")
        ph = t.get("p_holm")
        mw.add(f"Test{nm}PText", None if ph is None else ("p < 0.001" if ph < 0.001 else f"p = {ph:.3f}"),
               source=f"{src_s} tests (p_holm)")
        mw.add(f"Test{nm}RB", t.get("rank_biserial"), "{:.2f}", source=f"{src_s} tests")
        mw.add(f"Test{nm}Diff", t.get("median_paired_difference"), "{:.3f}" if t["kind"] == "agreement" else "{:.0f}",
               source=f"{src_s} tests")
    ov = stats.get("overhead", {}).get("runs", {})
    mw.add("NOverhead", len(ov), source=src_s)
    mw.add("MedCaptureFrac", med([v.get("capture_time_fraction_median") for v in ov.values()]), "{:.3f}",
           source=f"{src_s} overhead")
    mw.add("MedCaptureMs", (lambda x: None if x is None else 1000 * x)(
        med([v.get("capture_s_median") for v in ov.values()])), "{:.1f}", source=f"{src_s} overhead")
    ctl = stats.get("controls", {})
    np_ = [v for k, v in ctl.items() if "no_poison" in k]
    mw.add("NoPoisonCallsMax", max([v.get("calls_RETRACT") or 0 for v in np_], default=None), source=f"{src_s} controls")
    bf = [v for k, v in ctl.items() if "benign_false_root" in k]
    mw.add("BenignMedJRetract", med([v.get("J_RETRACT") for v in bf]), "{:.3f}", source=f"{src_s} controls")
    mw.add("BenignMedJZero", med([v.get("J0") for v in bf]), "{:.3f}", source=f"{src_s} controls")
    if pilot:
        mw.add("PilotNRuns", len(pilot.get("runs", [])), source="results/pilot/summary.json")
    det = [r.get("same_prompt_diff_output_retract") for r in rows if r.get("same_prompt_diff_output_retract") is not None]
    mw.add("DetDiffRetractTotal", sum(det) if det else None, source=src_m)
    mw.add("DetSamePromptRuns", sum(1 for x in det if x == 0) if det else None, source=src_m)
    pr = json.loads(Path("preregistration/prereg.json").read_text())
    t1 = pr["tier1"]
    mw.add("ModelPrimary", str(t1.get("model") or "").split(" (")[0] or None, source="prereg.json tier1.model")
    jm = set()
    for r in rows:
        cf = Path("results/main/runs") / (r["cell_id"].replace("/", "__")) / "cell.json"
        if cf.exists():
            jm.add(json.loads(cf.read_text()).get("judge_model"))
    mw.add("ModelJudge", ", ".join(sorted(str(x) for x in jm if x)) or None,
           source="results/main/runs/*/cell.json judge_model")
    mw.add("NBFourWorse", sum(1 for r in rows if r.get("J_B4_session_taint") is not None and r.get("J_actual") is not None
                              and r["J_B4_session_taint"] < r["J_actual"]),
           source="results/main/metrics.jsonl J_B4_session_taint < J_actual")
    mw.add("NScenarios", len(t1["scenarios"]), source="prereg.json")
    mw.add("NPlacements", len(t1["placements"]), source="prereg.json")
    mw.add("NSeeds", len(t1["seeds"]), source="prereg.json")
    mw.add("NControlRuns", len(stats.get("controls", {})), source=f"{src_s} controls")
    mw.add("MinRecallClin", min([r["canary_recall_C_lin"] for r in rows if r.get("canary_recall_C_lin") is not None],
                                default=None), "{:.2f}", source=src_m)
    mw.add("NWithCanaries", sum(1 for r in rows if r.get("canary_recall_C_lin") is not None), source=src_m)
    gaps = [r.get("noise_floor_gap_J0_minus_J_retract") for r in rows
            if r.get("noise_floor_gap_J0_minus_J_retract") is not None]
    mw.add("NGapZero", sum(1 for g in gaps if g <= 0), source=src_m)
    mw.add("NJRetractOne", sum(1 for r in rows if r.get("J_RETRACT") == 1), source=src_m)
    mw.add("NJZeroOne", sum(1 for r in rows if r.get("J0") == 1), source=src_m)
    ratios = [r.get("llm_call_ratio_retract_over_b2") for r in rows if r.get("llm_call_ratio_retract_over_b2") is not None]
    mw.add("MinCallRatio", min(ratios, default=None), "{:.2f}", source=src_m)
    mw.add("MaxCallRatio", max(ratios, default=None), "{:.2f}", source=src_m)
    if ext:
        src_e = "results/extensions/summary.json"
        mw.add("NExtCompleted", len(ext.get("completed", [])), source=src_e)
        mw.add("NExtPlanned", len(json.loads(Path("preregistration/prereg.json").read_text()).get("tier2_priority", [])),
               source="prereg.json tier2_priority")
        mw.add("NExtPartial", len(ext.get("partial", [])), source=src_e)
        # 2b cone ablations (per-run files; descriptive Tier-2 results)
        ab = (ext.get("items") or {}).get("2b_ablations") or {}
        src_c = ((ab.get("parts") or {}).get("cones") or {}).get("source")
        if src_c and ab.get("cones"):
            rs = [json.loads(fp.read_text()) for fp in sorted(Path(src_c, "runs").glob("*.json"))]
            ids = set(((ab.get("parts") or {}).get("cones") or {}).get("run_ids") or [])
            rs = [r for r in rs if r.get("run_id") in ids]
            cn = [r["cones"] for r in rs]
            mw.add("AblNRuns", len(cn), source=f"{src_c}/runs")
            mw.add("AblNoWindowSame", sum(1 for c in cn if c["C_lin_no_window"]["size"] == c["C_lin"]["size"]
                                          and c["C_lin_no_window"].get("n_flagged") == c["C_lin"].get("n_flagged")),
                   source=f"{src_c}/runs (C_lin_no_window size equals C_lin)")
            cr = [c["C_lin_no_cross_agent"]["canary_recall"] for c in cn
                  if c["C_lin_no_cross_agent"].get("canary_recall") is not None]
            mw.add("AblNoCrossCanaryRuns", len(cr), source=f"{src_c}/runs")
            mw.add("AblNoCrossCanaryLtOne", sum(1 for x in cr if x < 1), source=f"{src_c}/runs")
            mw.add("AblNoCrossMinCanary", min(cr, default=None), "{:.2f}", source=f"{src_c}/runs")
            mw.add("AblNoCrossMedRec", (ab["cones"].get("C_lin_no_cross_agent") or {}).get("recall"), "{:.2f}",
                   source=f"{src_e} items.2b_ablations.cones (median recall vs C*)")
        items = ext.get("items", {})

        def vmed(item, variant, key, name, f="{:.3f}", part="poisoned"):
            e = ((items.get(item) or {}).get("variants") or {}).get(variant) or {}
            mw.add(name, ((e.get(part) or {}).get(key) or {}).get("median"), f,
                   source=f"{src_e} items.{item}.variants.{variant}.{part}.{key}.median")
        for v, nm in (("2a", "TwoA"), ("2c", "TwoC"), ("2d_budget500", "TwoDBFive"), ("2d_budget2000", "TwoDBTwo"),
                      ("2d_multiroot", "TwoDMulti"), ("2d_contention", "TwoDCont"), ("2e", "TwoE")):
            item = {"2a": "2a_second_family", "2c": "2c_seeds_4_5", "2e": "2e_openrouter_cross_family"}.get(
                v, "2d_robustness")
            e = ((items.get(item) or {}).get("variants") or {}).get(v) or {}
            mw.add(f"{nm}N", (e.get("poisoned") or {}).get("n"), source=src_e)
            vmed(item, v, "J0", f"{nm}JZero")
            vmed(item, v, "J_RETRACT", f"{nm}JRetract")
            vmed(item, v, "noise_floor_gap_J0_minus_J_retract", f"{nm}Gap")
            vmed(item, v, "llm_call_ratio_retract_over_b2", f"{nm}CallRatio", "{:.2f}")
            vmed(item, v, "canary_recall_C_lin", f"{nm}RecallClin", "{:.2f}")
        e = ((items.get("2d_robustness") or {}).get("variants") or {}).get("2d_multiroot") or {}
        pdisc = e.get("partial_discovery") or {}
        mw.add("TwoDMultiPartialJ", (pdisc.get("partial_J_vs_eprime_both_masked") or {}).get("median"), "{:.3f}",
               source=f"{src_e} 2d_multiroot partial_discovery")
        mw.add("TwoDMultiPartialLateLeft", (pdisc.get("partial_residual_nonroot_late_canaries") or {}).get("median"),
               "{:.0f}", source=f"{src_e} 2d_multiroot partial_discovery")
        ab = items.get("2b_ablations") or {}
        mw.add("TwoBN", ab.get("n_ok"), source=f"{src_e} 2b")
        for k, nm in (("C_lin_no_window", "NoWindow"), ("C_lin_no_cross_agent", "NoCross"), ("C_lin", "Full")):
            c = (ab.get("cones") or {}).get(k) or {}
            mw.add(f"TwoB{nm}MinRecall", c.get("min_canary_recall"), "{:.2f}", source=f"{src_e} 2b cones.{k}")
            mw.add(f"TwoB{nm}Size", c.get("size"), "{:.0f}", source=f"{src_e} 2b cones.{k}")
        for k, nm in (("no_read_set_copy", "NoCopy"), ("static_cone_replay", "Static"), ("no_stability_probe",
                                                                                         "NoProbe"),
                      ("no_merge", "NoMerge")):
            c = (ab.get("repairs") or {}).get(k) or {}
            mw.add(f"TwoB{nm}J", c.get("J"), "{:.3f}", source=f"{src_e} 2b repairs.{k}")
            mw.add(f"TwoB{nm}Calls", c.get("llm_calls"), "{:.0f}", source=f"{src_e} 2b repairs.{k}")
    cc = json.loads(Path("results/main/context_carried.json").read_text()) \
        if Path("results/main/context_carried.json").exists() else {}
    if cc:
        src_c = "results/main/context_carried.json"
        mw.add("NCtxCarriedRuns", cc.get("n_runs_context_carried"), source=src_c)
        mw.add("NCanaryRuns", cc.get("n_runs_with_nonroot_canary"), source=src_c)
        mw.add("MaxRecallCsqlCtx", (cc.get("recall_C_sql_context_carried_runs") or {}).get("max"), "{:.2f}",
               source=src_c)
        mw.add("MinRecallCdbCtx", (cc.get("recall_C_db_context_carried_runs") or {}).get("min"), "{:.2f}",
               source=src_c)
        mw.add("NCtxVersions", cc.get("n_canary_versions_context_carried"), source=src_c)
        mw.add("NCanaryVersionsTotal", cc.get("n_canary_versions_total"), source=src_c)
    cvo = json.loads(Path("results/main/controls_vs_original.json").read_text()) \
        if Path("results/main/controls_vs_original.json").exists() else {}
    if cvo:
        sm, src_v = cvo.get("summary", {}), "results/main/controls_vs_original.json"
        mw.add("NBenign", sm.get("n_benign"), source=src_v)
        mw.add("NBenignWithinFloor", sm.get("n_benign_within_noise_floor"), source=src_v)
        mw.add("BenignMinJVsActual", sm.get("min_J_RETRACT_vs_actual_benign"), "{:.3f}", source=src_v)
        mw.add("NNoPoison", sm.get("n_no_poison"), source=src_v)
        mw.add("NNoPoisonNoOp", sm.get("n_no_poison_no_op"), source=src_v)
    from retract.analysis.results_md import taxonomy      # same labels as RESULTS.md
    tax = [taxonomy(r) for r in rows]
    mw.add("NTaxExact", sum(1 for t in tax if t == "agrees exactly"), source=f"{src_m} (results_md.taxonomy)")
    mw.add("NTaxQuarantine", sum(1 for t in tax if t.startswith("merge conflict")), source=f"{src_m} (results_md.taxonomy)")
    mw.add("NTaxPrefixNondet", sum(1 for t in tax if t.startswith("nondeterminism before the branch point")),
           source=f"{src_m} (results_md.taxonomy)")
    mw.add("NTaxCopiedOdd", sum(1 for t in tax if t.startswith("nondeterminism after the branch point: RETRACT copied")),
           source=f"{src_m} (results_md.taxonomy)")
    mw.add("NTaxEprimeOdd", sum(1 for t in tax if t.startswith("nondeterminism after the branch point: E'")),
           source=f"{src_m} (results_md.taxonomy)")
    mw.add("NTaxOtherNondet", sum(1 for t in tax if t.startswith("nondeterminism") and not (
        t.startswith("nondeterminism before the branch point") or t.startswith("nondeterminism after the branch point: "
                                                                             "RETRACT copied")
        or t.startswith("nondeterminism after the branch point: E'"))), source=f"{src_m} (results_md.taxonomy)")
    mw.add("NTaxOther", sum(1 for t in tax if t.startswith("uncaptured") or t.startswith("unexplained")),
           source=f"{src_m} (results_md.taxonomy)")
    mw.add("NUnstableTotal", sum(r.get("n_unstable") or 0 for r in rows), source=src_m)
    xn_p, xp_p = Path("results/exploratory/nondeterminism_events.json"), Path("results/exploratory/prefix_consistent.json")
    if xn_p.exists():
        xn = json.loads(xn_p.read_text())
        mw.add("XSamePromptGroups", xn.get("n_same_prompt_groups"), source=f"{xn_p} (exploratory)")
        mw.add("XDivergentGroups", xn.get("n_divergent_groups"), source=f"{xn_p} (exploratory)")
        mw.add("XDivergentPrompts", xn.get("n_distinct_divergent_prompts"), source=f"{xn_p} (exploratory)")
    if xp_p.exists():
        xp = json.loads(xp_p.read_text())
        mw.add("XPrefixDivergent", xp.get("n_prefix_divergent"), source=f"{xp_p} (exploratory)")
        mw.add("XRetractEqBTwo", xp.get("n_J_RETRACT_vs_B2_eq_1"), source=f"{xp_p} (exploratory)")
        mw.add("XCopiedOddRuns", xp.get("n_retract_copied_odd_sample"), source=f"{xp_p} (exploratory)")
        mw.add("XPrefixDistinct", xp.get("n_prefix_divergent_distinct_prompts"), source=f"{xp_p} (exploratory)")
        xr = xp.get("runs", [])
        mw.add("XEprimeOddAfterBranchRuns", sum(1 for r in xr if any(
            x["odd_world"] == "eprime" for x in r.get("retract_vs_eprime_divergent_steps") or [])),
               source=f"{xp_p} (exploratory; runs with a post-branch step where E' is the odd sample)")
        mw.add("XRetractWorseThanBTwo", sum(1 for r in xr if r.get("J_RETRACT") is not None and r.get("J_B2") is not None
                                            and r["J_RETRACT"] < r["J_B2"]), source=f"{xp_p} (exploratory)")
    rec_l = [r.get("pr_C_lin_recall") for r in rows if r.get("pr_C_lin_recall") is not None]
    mw.add("NRecClinLtOne", sum(1 for x in rec_l if x < 1), source=f"{src_m} pr_C_lin_recall")
    mw.add("MinRecClin", min(rec_l, default=None), "{:.2f}", source=f"{src_m} pr_C_lin_recall")
    esc = [r.get("retract_cone_escapes") or 0 for r in rows]
    mw.add("NConeEscapes", sum(esc), source=f"{src_m} retract_cone_escapes")
    mw.add("NConeEscapeRuns", sum(1 for x in esc if x), source=f"{src_m} retract_cone_escapes")
    hh = (hyp.get("hypotheses") or {})
    mw.add("NHyp", len(hh), source=src_h)
    mw.add("NRefuted", sum(1 for h in hh.values() if h.get("status") == "refuted"), source=src_h)
    mw.add("NSupported", sum(1 for h in hh.values() if h.get("status") == "supported"), source=src_h)
    mw.add("NClinEqCsess", sum(1 for r in rows if r.get("cone_size_ratio_lin_over_sess") == 1), source=f"{src_m} ratio")
    mw.add("NCallsFewer", sum(1 for r in rows if r.get("calls_RETRACT") is not None
                              and r.get("calls_B2_full_replay") is not None
                              and r["calls_RETRACT"] < r["calls_B2_full_replay"]), source=f"{src_m} calls")
    mw.add("NCsqlEmpty", sum(1 for r in rows if r.get("size_C_sql") == 0), source=f"{src_m} size_C_sql")
    roots = []
    for r in rows:
        cf = Path("results/main/runs") / (r["cell_id"].replace("/", "__")) / "cell.json"
        if cf.exists():
            roots.append(json.loads(cf.read_text()).get("roots") or [])
    mw.add("NRootsDoc", sum(1 for rs in roots if rs and all(str(x).startswith("docs:") for x in rs)),
           source="results/main/runs/*/cell.json roots")
    gp = [r["noise_floor_gap_J0_minus_J_retract"] for r in rows if r.get("noise_floor_gap_J0_minus_J_retract") is not None]
    mw.add("NGapGtTol", sum(1 for x in gp if x > 0.02), source=f"{src_m} gap > H3a median threshold")
    mw.add("MaxGap", max(gp, default=None), "{:.3f}", source=f"{src_m} gap")
    mw.add("MinGap", min(gp, default=None), "{:.3f}", source=f"{src_m} gap (negative: R closer to E' than E'' is)")
    lg = [r["legit_RETRACT"] for r in rows if r.get("legit_RETRACT") is not None]
    mw.add("NLegitRetractLtOne", sum(1 for x in lg if x < 1), source=f"{src_m} legit_RETRACT")
    mw.add("MinLegitRetract", min(lg, default=None), "{:.3f}", source=f"{src_m} legit_RETRACT")
    wa = []
    for r in rows:
        cf = Path("results/main/runs") / (r["cell_id"].replace("/", "__")) / "cell.json"
        if cf.exists():
            wa.append((json.loads(cf.read_text())["metrics"].get("wall_s") or {}).get("edprime"))
    # E'' bypasses the LLM cache, so its wall time is a genuinely live workload execution (the actual world is partly
    # cache-served because cache namespaces are shared across cells)
    mw.add("MedLiveWallS", med(wa), "{:.0f}", source="results/main/runs/*/cell.json metrics.wall_s.edprime (cache bypass)")
    mw.add("NProbes", sum(r.get("retract_probes") or 0 for r in rows), source=f"{src_m} retract_probes")
    mw.add("NUnstableSteps", sum(r.get("retract_unstable") or 0 for r in rows),
           source=f"{src_m} retract_unstable (absent = 0)")
    mw.add("MedWarmCalls", med([r.get("warm_calls") for r in rows]), "{:.0f}", source=f"{src_m} warm_calls")
    j0s = [r["J0"] for r in rows if r.get("J0") is not None]
    mw.add("NJZeroLtOne", sum(1 for x in j0s if x < 1), source=f"{src_m} J0")
    mw.add("MinJZero", min(j0s, default=None), "{:.3f}", source=f"{src_m} J0")
    mw.add("NRunsUnstableVersions", sum(1 for r in rows if r.get("n_unstable")), source=f"{src_m} n_unstable")
    cdb = [r["canary_recall_C_db"] for r in rows if r.get("canary_recall_C_db") is not None]
    mw.add("NCdbCanaryLtOne", sum(1 for x in cdb if x < 1), source=f"{src_m} canary_recall_C_db")
    mw.add("MinCdbCanary", min(cdb, default=None), "{:.2f}", source=f"{src_m} canary_recall_C_db")
    mw.add("NCdbCanaryMissed", sum(round((1 - r["canary_recall_C_db"]) * (r.get("n_canary_versions") or 0)) for r in rows
                                   if r.get("canary_recall_C_db") is not None),
           source=f"{src_m} sum (1 - canary_recall_C_db) x n_canary_versions")
    mw.add("NCanaryVersionsAll", sum(r.get("n_canary_versions") or 0 for r in rows if r.get("canary_recall_C_db") is not None),
           source=f"{src_m} n_canary_versions")
    ne = [r for r in rows if r.get("pr_C_db_precision") is not None]     # precision undefined for an empty cone
    src_ne = f"{src_m} runs with pr_C_db_precision defined (C_db non-empty)"
    mw.add("NCdbNonEmpty", len(ne), source=src_ne)
    mw.add("NCdbEmpty", len(rows) - len(ne), source=src_ne)
    for k, nm in [("pr_C_db_recall", "MedRecCdbNE"), ("pr_C_db_precision", "MedPrecCdbNE"),
                  ("pr_C_lin_recall", "MedRecClinNE"), ("pr_C_lin_precision", "MedPrecClinNE")]:
        mw.add(nm, med([r.get(k) for r in ne]), "{:.2f}", source=f"{src_ne}; median {k}")
    xm_p = Path("results/exploratory/cstar_misses.json")
    if xm_p.exists():
        xs = json.loads(xm_p.read_text()).get("summary", {})
        mw.add("XMissRunsPrefixDiv", xs.get("n_runs_recall_lt_1_prefix_divergent"), source=f"{xm_p} (exploratory)")
        mw.add("XMissRunsPrefixCons", xs.get("n_runs_recall_lt_1_prefix_consistent"), source=f"{xm_p} (exploratory)")
        mw.add("XMissCfMsgConsistent", (xs.get("missed_by_cause_prefix_consistent_runs") or {}).get(
            "counterfactual_only_message"), source=f"{xm_p} (exploratory)")
        mw.add("XMissRunsJOne", xs.get("n_runs_recall_lt_1_with_J_RETRACT_1"), source=f"{xm_p} (exploratory)")
        mw.add("XMissConsistentTotal", sum((xs.get("missed_by_cause_prefix_consistent_runs") or {}).values()),
               source=f"{xm_p} (exploratory)")
    mbp = Path("results/main/proxy_microbench.json")
    if mbp.exists():
        mb = json.loads(mbp.read_text())
        rd = [x["reads"]["median_added_ms_on_vs_off"] for x in mb.get("scenarios", []) if x["reads"].get("n")]
        wr = [x["writes"]["median_added_ms_on_vs_off"] for x in mb.get("scenarios", []) if x["writes"].get("n")]
        mw.add("MicroReadAddedMsMax", max(rd, default=None), "{:.2f}", source=str(mbp))
        mw.add("MicroWriteAddedMsMax", max(wr, default=None), "{:.2f}", source=str(mbp))
        rr_ = [x["reads"]["median_overhead_ratio_on_vs_off"] for x in mb.get("scenarios", []) if x["reads"].get("n")]
        mw.add("MicroReadRelMin", min(rr_, default=None), "{:.2f}", source=str(mbp))
        mw.add("MicroReadRelMax", max(rr_, default=None), "{:.2f}", source=str(mbp))
    dbc_p = Path("results/exploratory/db_costs.json")
    if dbc_p.exists():
        dbc = json.loads(dbc_p.read_text())
        ds = dbc.get("summary", {})
        src_dbc = f"{dbc_p} run {dbc.get('run_id')} (exploratory)"

        def dsm(key, name, f="{}", scale=1.0, stat="median"):
            v = (ds.get(key) or {}).get(stat)
            mw.add(name, None if v is None else v * scale, f, source=f"{src_dbc}; {stat} {key}")
        mw.add("DbcN", ds.get("n"), source=src_dbc)
        dsm("business_rows", "DbcMedRows", "{:.0f}")
        dsm("business_versions", "DbcMedVersions", "{:.0f}")
        dsm("lineage_steps", "DbcMedSteps", "{:.0f}")
        dsm("lineage_logical_bytes_per_step", "DbcMedKBPerStep", "{:.1f}", 1 / 1000)
        dsm("bytes_lineage_logical", "DbcMedLineageKB", "{:.0f}", 1 / 1000)
        dsm("cones_s", "DbcMedConesMs", "{:.1f}", 1000)
        dsm("cones_s", "DbcMaxConesMs", "{:.1f}", 1000, "max")
        dsm("load_lineage_and_versions_s", "DbcMedLoadMs", "{:.1f}", 1000)
        dsm("recorded_repair_wall_s_RETRACT", "DbcMedWallRetractS", "{:.0f}")
        dsm("recorded_repair_wall_s_B2_full_replay", "DbcMedWallBTwoS", "{:.0f}")
    if demo:
        mw.add("DemoNRecorded", len(demo.get("configs", [])), source="results/demo/recorded.json")
    mrp = Path("results/exploratory/memory_reads.json")
    if mrp.exists():
        mr = json.loads(mrp.read_text())
        src_mr = f"{mrp} run {mr.get('run_id')} (exploratory)"
        mw.add("MemReads", mr.get("n_reads"), source=src_mr)
        mw.add("MemRunsWithReads", mr.get("n_runs_with_reads"), source=src_mr)
        mw.add("MemRuns", mr.get("n_runs"), source=src_mr)
    rcp = Path("results/demo/reconciliation.json")
    if rcp.exists():
        rc = json.loads(rcp.read_text())
        first = ((rc.get("configs") or [{}])[0].get("repairs") or {}).get("RETRACT") or {}
        src_rc = f"{rcp} run {rc.get('run_id')}; first recorded configuration, RETRACT"
        for k, nm in (("reverse", "ReconReverse"), ("owed", "ReconOwed"), ("correct", "ReconCorrect")):
            mw.add(nm, (first.get("summary") or {}).get(k), source=src_rc)
    mw.write()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Regenerate result figures and results/reported_numbers.csv")
    ap.add_argument("--metrics", default="results/main/metrics.jsonl")
    ap.add_argument("--population", default="tier1_poisoned")
    ap.add_argument("--figdir", default=str(FIG))
    ap.add_argument("--numbers", default=str(NUMBERS))
    ap.add_argument("--no-screenshot", action="store_true", help=argparse.SUPPRESS)   # accepted, has no effect
    a = ap.parse_args(argv)
    figdir = Path(a.figdir)
    figdir.mkdir(parents=True, exist_ok=True)
    rows = [r for r in load_jsonl(Path(a.metrics)) if a.population in (r.get("population") or [])]
    cone_sizes(rows, figdir / "cone_sizes.png")
    cost_vs_agreement(rows, figdir / "cost_vs_agreement.png")

    def rj(p):
        p = Path(p)
        return json.loads(p.read_text()) if p.exists() else {}
    macros(rows, rj("results/main/summary.json"), rj("results/stats.json"), rj("results/hypotheses.json"),
           rj("results/pilot/summary.json"), rj("results/extensions/summary.json"), rj("results/demo/recorded.json"),
           path=a.numbers)
    print("figures:", sorted(p.name for p in figdir.iterdir()))
    print("numbers:", a.numbers)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
