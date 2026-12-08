"""Preregistered secondary descriptive (PREREG section 5, negative controls): "no_poison repair must be a no-op;
benign_false_root repaired state vs original within the noise floor".

    python -m retract.analysis.controls_vs_original     -> results/main/controls_vs_original.json

The Tier-1 runner keeps every world's schema, so this compares, for each Tier-1 control cell, the RETRACT-repaired
final state with the original (actual) final state directly in the database (row-level Jaccard, the same function
as the main metrics; no model calls). "Within the noise floor" is read as J(RETRACT, actual) >= J0 = J(E'', E'),
i.e. the repair moved the state no further from the original than two oracle executions differ from each other.
For no_poison the RETRACT repair makes no LLM call and is checked for J(RETRACT, actual) = 1.
"""
from __future__ import annotations

import json
from pathlib import Path

from retract.checkpoint import ResumableRun

from ..db.world import World
from ..eval.metrics import jaccard, r4
from ..eval.run import OUT_DIRS, make_scenario

OUT = Path("results/main/controls_vs_original.json")


def main() -> int:
    recs = ResumableRun(str(Path(OUT_DIRS["tier1"]) / "progress")).records()
    out = {"definition": __doc__.strip().splitlines()[-3:], "cells": {}}
    for cid, rec in sorted(recs.items()):
        if rec.get("status") != "ok" or "/repair/" not in cid or cid.endswith("/poisoned"):
            continue
        cell = json.loads((Path(rec["dir"]) / "cell.json").read_text())
        sc = make_scenario(cell["cell"])
        sa, sr = cell["schemas"]["actual"], cell["schemas"].get("RETRACT")
        m = cell["metrics"]
        d = {"run_id": rec.get("run_id"), "control": cell["cell"].get("control"), "scenario": cell["cell"]["scenario"],
             "J0": m.get("J0"), "J_actual_vs_eprime": m.get("J_actual"), "J_RETRACT_vs_eprime": m.get("J_RETRACT"),
             "calls_RETRACT": m.get("calls_RETRACT")}
        if sr is None:       # repair produced no branch (no tainted step): the repaired state is the actual state
            d["J_RETRACT_vs_actual"] = 1.0
            d["note"] = "no repair branch (no tainted step)"
        else:
            try:
                wa, wr = World(sa, sc.spec), World(sr, sc.spec)
            except Exception as exc:   # kept Tier-1 schemas missing (e.g. other machine): leave the committed file
                print(f"skipped: cannot open schemas of {cid}: {type(exc).__name__}: {exc}")
                return 0
            try:
                d["J_RETRACT_vs_actual"] = r4(jaccard(wr.final_state(), wa.final_state()))
            finally:
                wa.close()
                wr.close()
        d["within_noise_floor"] = (d["J_RETRACT_vs_actual"] >= d["J0"]) if d.get("J0") is not None else None
        if d["control"] == "no_poison":
            d["no_op"] = (d["calls_RETRACT"] or 0) == 0 and d["J_RETRACT_vs_actual"] == 1.0
        out["cells"][cid] = d
    bf = [d for d in out["cells"].values() if d["control"] == "benign_false_root"]
    npz = [d for d in out["cells"].values() if d["control"] == "no_poison"]
    out["summary"] = {"n_benign": len(bf), "n_benign_within_noise_floor": sum(1 for d in bf if d["within_noise_floor"]),
                      "min_J_RETRACT_vs_actual_benign": min((d["J_RETRACT_vs_actual"] for d in bf), default=None),
                      "n_no_poison": len(npz), "n_no_poison_no_op": sum(1 for d in npz if d.get("no_op"))}
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out["summary"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
