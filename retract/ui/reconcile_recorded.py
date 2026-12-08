"""Reconciliation lists of the recorded demo configurations (strict replay; no request reaches the model server).

    python -m retract.ui.reconcile_recorded       # writes results/demo/reconciliation.json

For every configuration in results/demo/recorded.json whose cached replay was verified, replay the agents and the
recorded repairs in cached mode (cache policy 'only') through DemoSession, the code path of the demo, and record the
reconciliation list of each repair (retract/ui/reconcile.py: effect rows to reverse, owed, or to correct). Also checks
that the replayed repair's model-call count equals the recording. Registered as one run (tier 'demo',
name 'reconcile_recorded'). Descriptive only; enters no hypothesis.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from retract.registry import finish_run, start_run

REC = Path("results/demo/recorded.json")
OUT = Path("results/demo/reconciliation.json")


def _wait(s, limit: float = 1800) -> None:
    t0 = time.time()
    time.sleep(0.1)
    while s.busy:
        if time.time() - t0 > limit:
            raise TimeoutError(s.busy)
        time.sleep(0.2)
    if s.error:
        raise RuntimeError(s.error)


def main(argv=None) -> int:
    os.environ.setdefault("DEMO_SCHEMA_TAG", "recon")
    from retract.db.world import drop_schemas
    from retract.ui.engine import DemoSession
    repro = "--repro" in (sys.argv[1:] if argv is None else argv)   # retract/repro.py: no new run, keep run id
    rec = json.loads(REC.read_text())
    cfgs = rec.get("configs", [])
    if repro:
        rid = json.loads(OUT.read_text()).get("run_id") if OUT.exists() else None
    else:
        rid = start_run("demo", "reconcile_recorded", config={"source": str(REC), "n_configs": len(cfgs)},
                        seeds=sorted({c["seed"] for c in cfgs}),
                        models=sorted({c.get("model") for c in cfgs if c.get("model")}))
    out, errors = [], []
    for c in cfgs:
        entry = {"label": c["label"], "scenario": c["scenario"], "channel": c.get("channel"),
                 "control": c.get("control"), "repairs": {}}
        s = DemoSession({**{k: v for k, v in c.items() if k not in ("methods", "label", "recorded", "replay",
                                                                   "replay_identical", "run_id")},
                         "mode": "cached"})
        try:
            s.start_actual()
            _wait(s)
            s.discover(list(s.sc.roots))
            for m in c["methods"]:
                if m not in ("RETRACT", "B2_full_replay"):
                    continue
                s.start_repair(m)
                _wait(s)
                d = s.diff(m)
                recorded_calls = c["recorded"]["repairs"][m]["llm_calls"]
                entry["repairs"][m] = {"summary": d["reconciliation_summary"],
                                       "items": [{k: it[k] for k in ("rid", "kind", "what", "changed_fields")}
                                                 for it in d["reconciliation"]],
                                       "llm_calls": d["summary"]["llm_calls"],
                                       "llm_calls_equal_recording": d["summary"]["llm_calls"] == recorded_calls}
                if d["summary"]["llm_calls"] != recorded_calls:
                    errors.append(f"{c['label']} {m}: replayed {d['summary']['llm_calls']} calls, recorded "
                                  f"{recorded_calls}")
            print(json.dumps({"label": c["label"], **{m: r["summary"] for m, r in entry["repairs"].items()}}),
                  flush=True)
        except Exception as exc:
            errors.append(f"{c['label']}: {exc!r}"[:500])
            entry["error"] = repr(exc)[:500]
        finally:
            s.cleanup()
        out.append(entry)
    drop_schemas(f"demo{os.environ['DEMO_SCHEMA_TAG']}_")
    OUT.write_text(json.dumps({"note": "Reconciliation lists (effects outside the database) of the recorded demo "
                                       "configurations, from strict cached replay; derived view, descriptive only.",
                               "run_id": rid, "configs": out, "errors": errors}, indent=1, default=str))
    if not repro:
        finish_run(rid, "ok" if not errors else "failed", outputs=[str(OUT)],
                   metrics={"n_configs": len(out), "n_errors": len(errors)}, error="; ".join(errors)[:1000] or None)
    print(f"wrote {OUT}; errors: {errors}")
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
