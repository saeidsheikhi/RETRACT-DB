"""Tier-2b, cone part only (no model calls), on every Tier-1 poisoned run:

    python -m retract.eval.ablations_cones          # resumable; results/extensions/2b_cones/

Computes the 2b cone ablations (C_lin without window awareness, C_lin without cross-agent edges: size, canary recall,
precision/recall vs C*) from the kept Tier-1 worlds with exactly the code of retract.eval.ablations
(`cone_ablations`). Run separately because these need no model server while the 2b repair ablations, which re-run
LLM steps, wait behind item 2a for GPU serving (AMENDMENTS C3). Every cell is registered (tier 'tier2',
name '2b_cones/<cell>').
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

from retract.checkpoint import ResumableRun
from retract.registry import finish_run, start_run

from .ablations import run_cell
from .run import OUT_DIRS, cells_for, load_prereg

OUT = Path("results/extensions/2b_cones")


def main(argv=None) -> int:
    pr_ = load_prereg()
    t1 = {c["cell_id"]: c for c in cells_for("tier1", pr_, kinds=("repair",)) if c["control"] is None}
    done_t1 = ResumableRun(str(Path(OUT_DIRS["tier1"]) / "progress")).records()
    rr = ResumableRun(str(OUT / "progress"))
    done = rr.records()
    todo = [c for cid, c in t1.items() if (done_t1.get(cid) or {}).get("status") == "ok" and cid not in done]
    print(f"[2b_cones] {len(todo)} cells pending", flush=True)
    for i, cell in enumerate(todo):
        rid = start_run("tier2", "2b_cones/" + cell["cell_id"], config={**cell, "item": "2b_ablations",
                                                                         "part": "cones"},
                        seeds=[cell["seed"]], models=[])
        t0 = time.time()
        try:
            out = run_cell(cell, None)
            out["run_id"] = rid
            OUT.joinpath("runs").mkdir(parents=True, exist_ok=True)
            f = OUT / "runs" / (cell["cell_id"].replace("/", "__") + ".json")
            f.write_text(json.dumps(out, indent=1, default=str))
            flat = {f"{k}_{m}": v[m] for k, v in out["cones"].items() for m in ("size", "canary_recall", "precision",
                                                                               "recall") if m in v}
            finish_run(rid, "ok", metrics=flat, outputs=[str(f)])
            rr.record(cell["cell_id"], {"status": "ok", "run_id": rid, "file": str(f)})
            print(f"[2b_cones] ({i + 1}/{len(todo)}) {cell['cell_id']} ok in {time.time() - t0:.0f}s "
                  + json.dumps({k: (v["size"], v["canary_recall"]) for k, v in out["cones"].items()}), flush=True)
        except Exception as exc:
            finish_run(rid, "failed", error=repr(exc)[:1000])
            rr.record(cell["cell_id"], {"status": "failed", "run_id": rid, "error": repr(exc)[:500]})
            print(f"[2b_cones] {cell['cell_id']} FAILED: {exc!r}\n{traceback.format_exc()[-1500:]}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
