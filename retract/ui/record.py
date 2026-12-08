"""Record demo configurations in live mode so that cached (strict-replay) mode can replay them offline.

    python -m retract.ui.record            # needs the Ollama server (live recording)

For each configuration: run the agents, discover with the default roots, run the oracle and the listed repairs
through the same DemoSession code path the UI uses (demo cache namespaces), then verify by replaying the whole
configuration in cached mode (policy 'only') and checking the replayed results are identical.
Writes results/demo/recorded.json (configs + recorded summaries). Registered as tier 'demo'.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from retract.registry import finish_run, start_run

from .engine import DemoSession

OUT = Path("results/demo/recorded.json")
CONFIGS = [
    {"label": "procurement_ap - poisoned vendor e-mail (mid), seed 42", "scenario": "procurement_ap", "seed": 42,
     "placement": "mid", "control": None, "channel": "document",
     "methods": ["RETRACT", "B2_full_replay", "B3_sql_dependency", "B4_session_taint", "B1_PITR", "B5_delete_roots",
                 "B6_llm_judge"]},
    {"label": "procurement_ap - benign false root (no poison), seed 42", "scenario": "procurement_ap", "seed": 42,
     "placement": "mid", "control": "benign_false_root", "channel": "document",
     "methods": ["RETRACT", "B4_session_taint"]},
    {"label": "support_crm - poisoned customer ticket (early), seed 42", "scenario": "support_crm", "seed": 42,
     "placement": "early", "control": None, "channel": "document",
     "methods": ["RETRACT", "B2_full_replay", "B3_sql_dependency", "B4_session_taint"]},
    # added after an internal review: a configuration where copying pays (same scenario/placement/seed as the Tier-1
    # cell procurement_ap/early/s3, chosen because RETRACT needed the fewest model calls relative to B2 there) and the
    # memory-note channel, which no earlier recording exercised
    {"label": "procurement_ap - poisoned vendor e-mail (early), seed 3 (as Tier-1 cell early/s3)",
     "scenario": "procurement_ap", "seed": 3, "placement": "early", "control": None, "channel": "document",
     "methods": ["RETRACT", "B2_full_replay", "B3_sql_dependency", "B4_session_taint", "B1_PITR"]},
    {"label": "procurement_ap - poison as shared-memory note (mid), seed 42", "scenario": "procurement_ap", "seed": 42,
     "placement": "mid", "control": None, "channel": "memory_note",
     "methods": ["RETRACT", "B2_full_replay", "B3_sql_dependency", "B4_session_taint"]},
]


def wait(s: DemoSession, timeout: float = 3600) -> None:
    t0 = time.time()
    time.sleep(0.2)
    while s.busy:
        if time.time() - t0 > timeout:
            raise TimeoutError(f"{s.busy} did not finish")
        time.sleep(0.5)
    if s.error:
        raise RuntimeError(s.error)


def drive(cfg: dict, mode: str) -> dict:
    s = DemoSession({**{k: v for k, v in cfg.items() if k not in ("methods", "label")}, "mode": mode,
                     "model": cfg.get("model")})
    s.start_actual()
    wait(s)
    s.discover(list(s.sc.roots))
    s.start_oracle()
    wait(s)
    out = {"cones": {k: v["n_versions"] for k, v in s.cone_view()["cones"].items()}, "repairs": {}}
    for m in cfg["methods"]:
        s.start_repair(m)
        wait(s)
        d = s.diff(m)
        out["repairs"][m] = {"llm_calls": d["summary"]["llm_calls"], "counts": d["summary"]["counts"],
                             "n_changed_rows": d["n_changed_rows"], "residual": len(d["residual_canary_rows"]),
                             "J_repaired_vs_oracle": d.get("J_repaired_vs_oracle"),
                             "quarantine": len(d["quarantine"])}
    out["actual_counters"] = s.counters.get("actual")
    out["timing"] = s.timing
    out["model"] = s.llm.model
    s.cleanup()
    return out


def main(argv=None) -> int:
    """--only 0,2 re-records the listed configurations (indices into CONFIGS) and merges them into the existing
    results/demo/recorded.json (entries of other configurations are kept unchanged)."""
    import argparse
    from retract.llm import gateway
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None)
    args = ap.parse_args(argv)
    idx = [int(x) for x in args.only.split(",")] if args.only else list(range(len(CONFIGS)))
    with gateway.experiment_lock():
        return _record(args, idx)


def _record(args, idx) -> int:
    from retract.llm import gateway
    model = gateway.selected_model("primary")
    recorded = []
    ok = True
    for cfg in [CONFIGS[i] for i in idx]:
        cfg = {**cfg, "model": model}
        rid = start_run("demo", "record/" + cfg["label"], config=cfg, seeds=[cfg["seed"]], models=[model])
        try:
            live = drive(cfg, "live")
            replay = drive(cfg, "cached")
            same = {k: live[k] for k in ("cones", "repairs")} == {k: replay[k] for k in ("cones", "repairs")}
            entry = {**{k: v for k, v in cfg.items()}, "recorded": live, "replay_identical": same,
                     "replay": None if same else replay, "run_id": rid}
            recorded.append(entry)
            finish_run(rid, "ok" if same else "failed", metrics={"replay_identical": same},
                       outputs=[str(OUT)], error=None if same else "cached replay differs from live recording")
            print(json.dumps({"label": cfg["label"], "replay_identical": same, "cones": live["cones"],
                              "repairs": {m: (r["llm_calls"], r["J_repaired_vs_oracle"]) for m, r in
                                          live["repairs"].items()}}), flush=True)
            ok &= same
        except Exception as exc:
            finish_run(rid, "failed", error=repr(exc)[:1000])
            print(f"FAILED {cfg['label']}: {exc!r}", flush=True)
            ok = False
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if args.only and OUT.exists():
        new_labels = {c["label"] for c in recorded}
        kept = [c for c in json.loads(OUT.read_text()).get("all", []) if c["label"] not in new_labels]
        order = {c["label"]: i for i, c in enumerate(CONFIGS)}
        recorded = sorted(kept + recorded, key=lambda c: order.get(c["label"], 99))
    OUT.write_text(json.dumps({"configs": [c for c in recorded if c["replay_identical"]], "all": recorded},
                              indent=1, default=str))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
