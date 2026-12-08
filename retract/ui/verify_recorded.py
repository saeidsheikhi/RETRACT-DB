"""Verify the prepared demo configurations: replay each one in cached mode and compare it with its recording.

    python -m retract.ui.verify_recorded

For every configuration in results/demo/recorded.json the agents, the oracle and all recorded repair methods are
replayed through DemoSession (the code path of the demo) in cached mode: every model call must be answered from
the recorded LLM cache (policy 'only'), so no model server, GPU or API key is needed. The replayed cone sizes and
the per-method results (model calls, decision counts, changed rows, residual canary rows, agreement with the
oracle, quarantined rows) must equal the recording. Exit 0 if all configurations replay identically.
Nothing is written to results/.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

REC = Path("results/demo/recorded.json")


def main(argv=None) -> int:
    os.environ.setdefault("DEMO_SCHEMA_TAG", "verify")
    from retract import paths
    os.chdir(paths.ROOT)
    from retract.db.world import drop_schemas
    from retract.ui.record import drive
    cfgs = json.loads(REC.read_text()).get("configs", [])
    bad = []
    try:
        for i, c in enumerate(cfgs, 1):
            t0 = time.time()
            cfg = {k: v for k, v in c.items() if k not in ("recorded", "replay", "replay_identical", "run_id")}
            try:
                out = drive(cfg, "cached")
                same = all(out[k] == c["recorded"][k] for k in ("cones", "repairs"))
                detail = "" if same else " (replay differs from the recording)"
            except Exception as exc:
                same, detail = False, f" ({type(exc).__name__}: {str(exc)[:200]})"
            r = c["recorded"]["repairs"].get("RETRACT", {})
            print(f"[{i}/{len(cfgs)}] {'identical' if same else 'DIFFERS  '}  {c['label']}{detail}\n"
                  f"       cones {c['recorded']['cones']}, methods {len(c['methods'])}, RETRACT calls "
                  f"{r.get('llm_calls')}, J(RETRACT, oracle) {r.get('J_repaired_vs_oracle')}, "
                  f"{time.time() - t0:.1f}s", flush=True)
            if not same:
                bad.append(c["label"])
    finally:
        drop_schemas(f"demo{os.environ['DEMO_SCHEMA_TAG']}_")
    print(json.dumps({"ok": not bad and bool(cfgs), "n_configurations": len(cfgs), "differing": bad}))
    return 0 if (not bad and cfgs) else 1


if __name__ == "__main__":
    sys.exit(main())
