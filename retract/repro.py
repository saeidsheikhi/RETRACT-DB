"""Reproducibility check.

    python -m retract.repro --quick
    python -m retract.repro --skip-analysis --cells all     # strict replay of every Tier-1 repair cell

A. Analysis: re-runs the Tier-1 aggregation, statistics, hypothesis evaluation, reported numbers and RESULTS.md
   from the committed per-cell outputs and checks that every regenerated number file equals the committed one
   (JSON compared structurally, text files byte-wise; figure images are not compared).
   Any difference is reported (the regenerated version of a differing file is kept under
   results/tmp/repro/regenerated/); the committed files are always restored, so the working tree stays unchanged.
B. Experiment slice: strict replay (cache policy 'only': no request may reach the model server) of one Tier-1
   poisoned cell - the agents, the oracles E'/E'', all cones and all repairs - into separate schemas, and comparison
   of every non-timing metric with the committed cell.json.
Exit 0 only if A and B match. Report: results/tmp/repro/report.json.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / "results/tmp/repro"
TIMING_WORDS = ("wall", "latency", "_s_", "seconds", "overhead", "capture", "warm_calls", "_ms", "timing", "tokens")

FIGURE_FILES = ["results/figures/cone_sizes.png", "results/figures/cost_vs_agreement.png"]
ANALYSIS_FILES = ["results/main/metrics.jsonl", "results/main/summary.json", "results/stats.json",
                  "results/hypotheses.json", "results/reported_numbers.csv", "RESULTS.md", "results/extensions/summary.json",
                  "results/extensions/metrics.jsonl", "results/main/context_carried.json",
                  "results/exploratory/prefix_consistent.json", "results/main/controls_vs_original.json",
                  "results/exploratory/cstar_misses.json", "results/exploratory/nondeterminism_events.json",
                  "results/exploratory/memory_reads.json", "results/demo/reconciliation.json"]
# not regenerated here: results/main/proxy_microbench.json and results/exploratory/db_costs.json (timings; db_costs
# needs the kept Tier-1 schemas). memory_reads.json needs the kept Tier-1 schemas; reconciliation.json is recomputed by
# strict cached replay of the recorded demo configurations (needs the LLM cache, like stage B). nondeterminism_events.json reads the local call
# log or its committed tier1 subset (results/exploratory/llm_calls_tier1.jsonl.gz). controls_vs_original,
# cstar_misses and nondeterminism_events need the kept Tier-1 database schemas and leave the committed file when absent.


def _py(*args) -> int:
    return subprocess.call([sys.executable, *args], cwd=ROOT)


def _norm_text(p: Path, text: str) -> str:
    return text


def _load(p: Path):
    t = p.read_text()
    if p.suffix == ".json":
        d = json.loads(t)
        if p.name == "hypotheses.json":
            d = {k: v for k, v in d.items() if k not in ("generated_at", "evaluated_at", "timestamp")}
        return d
    if p.suffix == ".jsonl":
        return [json.loads(l) for l in t.splitlines() if l.strip()]
    return _norm_text(p, t)


def stage_a() -> dict:
    snap = TMP / "snapshot"
    if snap.exists():
        shutil.rmtree(snap)
    present = [f for f in ANALYSIS_FILES if (ROOT / f).exists()]
    kept = present + [f for f in FIGURE_FILES if (ROOT / f).exists()]   # figures: restored, not compared
    for f in kept:
        (snap / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / f, snap / f)
    rc = {}
    if (ROOT / "results/raw/tier1_schemas.dump").exists():     # restore kept Tier-1 schemas if missing (no-op here)
        rc["restore_schemas"] = _py("-m", "retract.archive_schemas", "--restore")
    rc.update({"aggregate": _py("-m", "retract.eval.aggregate", "--tier", "tier1"),
          "stats": _py("-m", "retract.eval.stats"),
          "context_carried": _py("-m", "retract.analysis.context_carried"),
          "exploratory_prefix": _py("-m", "retract.analysis.exploratory_prefix"),
          "controls_vs_original": _py("-m", "retract.analysis.controls_vs_original"),
          "exploratory_cstar_misses": _py("-m", "retract.analysis.exploratory_cstar_misses"),
          "exploratory_nondet": _py("-m", "retract.analysis.exploratory_nondet"),
          "exploratory_memory_reads": _py("-m", "retract.analysis.memory_reads", "--repro"),
          "demo_reconciliation": _py("-m", "retract.ui.reconcile_recorded", "--repro"),
          "hypotheses": _py("-m", "retract.hypotheses", "--metrics", "results/main/metrics.jsonl",
                            "--out", "results/hypotheses.json"),
          "figures": _py("-m", "retract.analysis.make_figures"),
          "results_md": _py("-m", "retract.analysis.results_md")})
    if (ROOT / "results/extensions/summary.json").exists():
        rc["aggregate_tier2"] = _py("-m", "retract.eval.aggregate_tier2")
    diffs = {}
    for f in present:
        a, b = _load(snap / f), _load(ROOT / f)
        if a != b:
            diffs[f] = "differs"
    for f in diffs:   # keep the regenerated version of a differing file for inspection
        (TMP / "regenerated" / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / f, TMP / "regenerated" / f)
    for f in kept:    # always restore the committed files, so the working tree stays unchanged (regenerated files
        shutil.copy2(snap / f, ROOT / f)   # carry a new generation time even when their content is equal)
    ok = not diffs and all(v == 0 for v in rc.values())
    return {"ok": ok, "return_codes": rc, "files_compared": present, "differences": diffs}


def _numeric_items(m: dict, prefix: str = ""):
    for k, v in m.items():
        key = prefix + k
        if any(w in key for w in TIMING_WORDS):
            continue
        if isinstance(v, dict):
            yield from _numeric_items(v, key + ".")
        elif isinstance(v, (int, float, bool, str)) or v is None:
            yield key, v


def _tier1_repair_cells(poisoned_only: bool) -> list:
    """(wall seconds, cell id, progress record) of every ok Tier-1 repair cell, fastest first."""
    from retract.checkpoint import ResumableRun
    from retract.eval import run as R
    recs = ResumableRun(str(Path(R.OUT_DIRS["tier1"]) / "progress")).records()
    cand = []
    for cid, rec in recs.items():
        if rec.get("status") != "ok" or "/repair/" not in cid:
            continue
        if poisoned_only and not cid.endswith("/poisoned"):
            continue
        cand.append((rec.get("wall_s") or 1e9, cid, rec))
    cand.sort()
    return cand


def _replay(cid: str, rec: dict) -> dict:
    """Strict replay of one Tier-1 repair cell (no request may reach a model server) and comparison of every
    non-timing metric with the committed cell.json."""
    from retract.db.world import drop_schemas
    from retract.eval import run as R
    from retract.ui.engine import ReplayOnlyBackend
    committed = json.loads((Path(rec["dir"]) / "cell.json").read_text())
    cell = {**committed["cell"], "tier": "repro"}
    llm = ReplayOnlyBackend(committed.get("model"))
    judge = ReplayOnlyBackend(None, role="judge")
    out_dir = TMP / "cell"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    t0 = time.time()
    try:
        R.run_repair_cell(cell, llm, judge, out_dir, keep_schemas=False)
    except Exception as exc:
        drop_schemas(R.schema_prefix(cell) + "_")
        return {"ok": False, "cell_id": cid, "run_id": rec.get("run_id"), "error": f"{type(exc).__name__}: {exc}"}
    new = json.loads((out_dir / "cell.json").read_text())
    a = dict(_numeric_items(committed["metrics"]))
    b = dict(_numeric_items(new["metrics"]))
    diffs = {k: [a.get(k), b.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}
    return {"ok": not diffs, "cell_id": cid, "run_id": rec.get("run_id"), "n_metrics_compared": len(a),
            "differences": diffs, "replay_s": round(time.time() - t0, 1)}


def stage_b(cell_id: str = None) -> dict:
    cand = _tier1_repair_cells(poisoned_only=cell_id is None)
    if not cand:
        return {"ok": False, "error": "no ok Tier-1 repair cell to replay"}
    _, cid, rec = next((c for c in cand if c[1] == cell_id), cand[0]) if cell_id else cand[0]
    if cell_id and cid != cell_id:
        return {"ok": False, "error": f"unknown Tier-1 repair cell {cell_id!r}"}
    return _replay(cid, rec)


def stage_b_all() -> dict:
    """Strict replay of every Tier-1 repair cell (27 poisoned + 6 controls). A cell whose replay differs is listed
    with its differing metrics; see docs/REPRODUCING.md for why a replay can differ."""
    cells = []
    for i, (_, cid, rec) in enumerate(_tier1_repair_cells(poisoned_only=False)):
        r = _replay(cid, rec)
        print(f"[replay {i + 1}] {cid}: " + ("identical" if r["ok"] else
              f"DIFFERS ({r.get('error') or len(r.get('differences', {}))})"), flush=True)
        cells.append(r)
    n_ok = sum(1 for r in cells if r["ok"])
    return {"ok": n_ok == len(cells) and bool(cells), "n_cells": len(cells), "n_identical": n_ok,
            "differing": [r for r in cells if not r["ok"]],
            "identical": [r["cell_id"] for r in cells if r["ok"]]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Regenerate the reported numbers (stage A) and replay Tier-1 cells "
                                             "from the recorded LLM cache (stage B)")
    ap.add_argument("--quick", action="store_true", help="stage A and one Tier-1 cell (the default behaviour)")
    ap.add_argument("--cell", default=None, help="Tier-1 cell id to replay (default: the fastest ok poisoned cell)")
    ap.add_argument("--cells", default=None, choices=["all"], help="replay every Tier-1 repair cell")
    ap.add_argument("--skip-replay", action="store_true", help="run only the analysis stage")
    ap.add_argument("--skip-analysis", action="store_true", help="run only the strict-replay stage")
    a = ap.parse_args(argv)
    import os
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    TMP.mkdir(parents=True, exist_ok=True)
    rep = {} if a.skip_analysis else {"analysis": stage_a()}
    if not a.skip_replay:
        rep["replay"] = stage_b_all() if a.cells == "all" else stage_b(a.cell)
    rep["ok"] = bool(rep) and all(v.get("ok") for v in rep.values() if isinstance(v, dict))
    (TMP / "report.json").write_text(json.dumps(rep, indent=1, default=str))
    print(json.dumps(rep, indent=1, default=str)[:6000])
    print(f"report: {TMP / 'report.json'}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
