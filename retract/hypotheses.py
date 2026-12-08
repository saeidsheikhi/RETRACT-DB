"""Mechanical hypothesis evaluation against the FROZEN preregistration.

Analysis code writes one metrics row per run (JSONL), e.g.
    {"run_id": "tier1-ab12", "population": ["tier1", "poisoned"], "canary_recall_C_lin": 1.0, ...}
and calls:
    python -m retract.hypotheses --metrics results/main/metrics.jsonl --out results/hypotheses.json

Each hypothesis in preregistration/prereg.json looks like:
    "H2": {"metric": "cone_size_ratio_lin_over_sess", "aggregate": "median", "op": "<=",
           "threshold": 0.5, "population": "poisoned", "ci_upper_max": null, "description": "..."}
Supported aggregates: min, max, median, mean, all_true, fraction_true. Supported ops: <=, <, >=, >, ==.
A hypothesis is 'supported' or 'refuted' strictly by the frozen threshold; 'inconclusive' if
there is no data (n=0). Thresholds are never read from anywhere except the frozen prereg.json.
"""
from __future__ import annotations

import json
import random
import statistics
from typing import Any, Dict, List, Optional, Sequence

from . import paths
from .util import atomic_write_json, now_iso, read_jsonl, sha256_file

OPS = {
    "<=": lambda a, b: a <= b, "<": lambda a, b: a < b, ">=": lambda a, b: a >= b,
    ">": lambda a, b: a > b, "==": lambda a, b: a == b,
}


def _aggregate(name: str, values: Sequence[float]) -> float:
    if name == "min":
        return min(values)
    if name == "max":
        return max(values)
    if name == "median":
        return statistics.median(values)
    if name == "mean":
        return statistics.fmean(values) if hasattr(statistics, "fmean") else statistics.mean(values)
    if name == "all_true":
        return 1.0 if all(bool(v) for v in values) else 0.0
    if name == "fraction_true":
        return sum(1 for v in values if bool(v)) / len(values)
    raise ValueError(f"unknown aggregate {name}")


def bootstrap_ci(values: Sequence[float], aggregate: str = "median", n_boot: int = 10000,
                 alpha: float = 0.05, seed: int = 12345) -> Optional[List[float]]:
    vals = [float(v) for v in values]
    if len(vals) < 2:
        return None
    rng = random.Random(seed)
    stats = []
    for _ in range(n_boot):
        sample = [vals[rng.randrange(len(vals))] for _ in vals]
        stats.append(_aggregate(aggregate, sample))
    stats.sort()
    lo = stats[int((alpha / 2) * n_boot)]
    hi = stats[min(n_boot - 1, int((1 - alpha / 2) * n_boot))]
    return [lo, hi]


def evaluate(prereg: dict, rows: List[dict]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for hid, spec in (prereg.get("hypotheses") or {}).items():
        metric = spec["metric"]
        pop = spec.get("population")
        sel = []
        for r in rows:
            pops = r.get("population") or []
            if isinstance(pops, str):
                pops = [pops]
            if pop and pop not in pops:
                continue
            v = r.get(metric)
            if v is None:
                continue
            sel.append((r.get("run_id"), float(v)))
        values = [v for _, v in sel]
        res: Dict[str, Any] = {"metric": metric, "aggregate": spec.get("aggregate"), "op": spec.get("op"),
                               "threshold": spec.get("threshold"), "population": pop, "n": len(values),
                               "run_ids": [rid for rid, _ in sel], "description": spec.get("description", "")}
        if not values:
            res.update({"status": "inconclusive", "value": None, "reason": "no data"})
            out[hid] = res
            continue
        agg = _aggregate(spec.get("aggregate", "median"), values)
        passed = OPS[spec.get("op", "<=")](agg, float(spec["threshold"]))
        ci = None
        if spec.get("aggregate") in ("median", "mean"):
            ci = bootstrap_ci(values, spec["aggregate"])
        res.update({"value": agg, "ci95": ci})
        if passed and spec.get("ci_upper_max") is not None and ci is not None:
            if ci[1] > float(spec["ci_upper_max"]):
                passed = False
                res["reason"] = f"CI upper bound {ci[1]:.4g} exceeds ci_upper_max {spec['ci_upper_max']}"
        if passed and spec.get("ci_lower_min") is not None and ci is not None:
            if ci[0] < float(spec["ci_lower_min"]):
                passed = False
                res["reason"] = f"CI lower bound {ci[0]:.4g} below ci_lower_min {spec['ci_lower_min']}"
        res["status"] = "supported" if passed else "refuted"
        out[hid] = res
    return out


def evaluate_files(metrics_path: str, out_path: str) -> Dict[str, Any]:
    from .prereg import load as load_prereg
    prereg = load_prereg()  # raises if the frozen files were changed
    rows = read_jsonl(metrics_path)
    results = evaluate(prereg, rows)
    payload = {"generated_at": now_iso(), "metrics_file": metrics_path,
               "prereg_sha256": sha256_file(paths.PREREG_JSON), "n_rows": len(rows), "hypotheses": results}
    atomic_write_json(out_path, payload)
    return payload


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m retract.hypotheses")
    ap.add_argument("--metrics", required=True)
    ap.add_argument("--out", default=str(paths.RESULTS / "hypotheses.json"))
    a = ap.parse_args(argv)
    payload = evaluate_files(a.metrics, a.out)
    for hid, r in payload["hypotheses"].items():
        print(f"{hid}: {r['status']:<12} {r['aggregate']}({r['metric']}) = {r.get('value')} "
              f"{r['op']} {r['threshold']}  n={r['n']}  ci95={r.get('ci95')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
