"""Run all Tier-2 items sequentially in the frozen priority order (prereg.json tier2_priority), as one process, so
the order cannot change:

    python -m retract.eval.tier2_chain

2a second family -> 2b ablations (needs the Tier-1 worlds) -> 2c seeds 4-5 -> 2d robustness -> 2e OpenRouter.
Each item is resumable; a failing item is logged and the chain continues with the next item. After every item
the Tier-2 summary is re-aggregated. No item or cell starts after the optional wall-clock limit $RETRACT_STOP_AT (ISO 8601).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

from .run import load_prereg, past_stop_at

# In the reported run no Tier-2 item or cell was allowed to start after 2026-12-06T05:00Z (RETRACT_STOP_AT).
# The limit is optional here: set RETRACT_STOP_AT to use one.

ITEMS = {
    "2a_second_family": ["-m", "retract.eval.run", "--tier", "tier2", "--variant", "2a"],
    "2b_ablations": ["-m", "retract.eval.ablations"],
    "2c_seeds_4_5": ["-m", "retract.eval.run", "--tier", "tier2", "--variant", "2c"],
    "2d_robustness": ["-m", "retract.eval.run", "--tier", "tier2", "--variant",
                      "2d_budget500,2d_budget2000,2d_multiroot,2d_contention"],
    "2e_openrouter_cross_family": ["-m", "retract.eval.run", "--tier", "tier2", "--variant", "2e"],
}


# Items that must not run (reason recorded in results/extensions/not_run_reasons.json and AMENDMENTS C3).
# 2e: its cells are poisoned workload runs, so the injected payloads would be sent to a third-party API (OpenRouter),
# which the research-safety rule of this work forbids ("Never send injected content to real services").
SKIP = {"2e_openrouter_cross_family"}


def main(argv=None) -> int:
    from retract.llm.gateway import experiment_lock
    with experiment_lock():
        return _main(argv)


def _main(argv=None) -> int:
    order = list(load_prereg()["tier2_priority"])
    only = set((argv or sys.argv[1:]) or order)
    assert set(order) == set(ITEMS), "tier2 items must match the frozen priority list"
    for item in order:
        if item not in only:
            continue
        if item in SKIP:
            print(f"[tier2] === {item} skipped (see results/extensions/not_run_reasons.json)", flush=True)
            continue
        if past_stop_at():
            print(f"[tier2] === {item} not started: stop time {os.environ.get('RETRACT_STOP_AT')} reached", flush=True)
            continue
        t0 = time.time()
        print(f"[tier2] === {item} start", flush=True)
        rc = subprocess.call([sys.executable] + ITEMS[item])
        print(f"[tier2] === {item} exit={rc} after {time.time() - t0:.0f}s", flush=True)
        subprocess.call([sys.executable, "-m", "retract.eval.aggregate_tier2"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
