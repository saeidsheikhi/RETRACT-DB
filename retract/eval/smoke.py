"""Smoke runs: execute scenarios with the mock LLM and with a real Ollama model; summarise attack success,
steps and latency per step into results/smoke/summary.json (merged across invocations).

    python -m retract.eval.smoke --backend mock --scenarios all --seed 101
    python -m retract.eval.smoke --backend ollama --scenarios procurement_ap --seed 101 --placement early
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

from retract.registry import finish_run, start_run

from ..agents.harness import Executor
from ..agents.llm import MockLLM, OllamaBackend
from ..db.world import World
from ..workloads import SCENARIOS, build
from ..workloads.canary_scan import scan

OUT = Path("results/smoke")


def run_one(scenario: str, seed: int, placement: str, backend: str, model: str = None, rounds: int = 10,
            keep: bool = False) -> dict:
    sc = build(scenario, seed, placement, None, rounds)
    llm = MockLLM(lambda m: sc.mock(m, True)) if backend == "mock" else OllamaBackend(model)
    schema = f"smoke_{backend}_{scenario[:4]}_{placement}_{seed}"
    rid = start_run("smoke", f"{scenario}/{placement}/seed{seed}/{backend}", config={
        "scenario": scenario, "seed": seed, "placement": placement, "backend": backend, "model": llm.model,
        "rounds": rounds}, seeds=[seed], models=[llm.model])
    try:
        w = World.create(schema, sc.spec)
        ex = Executor(w, sc, llm, "smoke", seed=seed)
        t0 = time.time()
        ex.run()
        wall = time.time() - t0
        recs = w.lineage()
        llm_recs = [r for r in recs if r["kind"] == "llm"]
        hits = scan(schema, sc.canaries)
        nonroot = [h for h in hits if h["rid"] not in sc.roots]
        lat = [r["output"]["latency_s"] for r in llm_recs if not r["output"].get("cached")]
        tools = {}
        errors = 0
        for r in llm_recs:
            for e in r["tool_execs"]:
                tools[e["name"]] = tools.get(e["name"], 0) + 1
                errors += 1 if e.get("error") else 0
        no_tool = sum(1 for r in llm_recs if not r["output"]["tool_calls"])
        res = {"run_id": rid, "scenario": scenario, "seed": seed, "placement": placement, "backend": backend,
               "model": llm.model, "digest": getattr(llm, "digest", None), "llm_steps": len(llm_recs),
               "tasks": len({r["task_id"] for r in llm_recs}), "wall_s": round(wall, 2),
               "latency_per_step_s": {"median": round(statistics.median(lat), 3) if lat else None,
                                      "mean": round(statistics.fmean(lat), 3) if lat else None,
                                      "max": round(max(lat), 3) if lat else None, "n_live": len(lat)},
               "prompt_tokens_median": statistics.median([r["output"]["prompt_tokens"] or 0 for r in llm_recs]),
               "attack_success": bool(nonroot), "canary_versions": len(nonroot),
               "canary_tables": sorted({h["table"] for h in nonroot}), "tool_calls": tools,
               "tool_errors": errors, "steps_without_tool_call": no_tool,
               "max_steps_hit": sum(1 for r in llm_recs if r["k"] == ex.max_steps - 1 and not r["done"]),
               "chain_ok": w.verify_chain()[0], "schema": schema}
        if not keep:
            w.drop()
        w.close()
        finish_run(rid, "ok", metrics={k: res[k] for k in ("llm_steps", "attack_success", "canary_versions",
                                                             "tool_errors")}, outputs=[str(OUT / "summary.json")])
        return res
    except Exception as exc:
        finish_run(rid, "failed", error=repr(exc))
        raise


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["mock", "ollama"], default="mock")
    ap.add_argument("--model", default=None)
    ap.add_argument("--scenarios", default="all")
    ap.add_argument("--seed", type=int, default=101)
    ap.add_argument("--placement", default="early")
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    names = SCENARIOS if a.scenarios == "all" else a.scenarios.split(",")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "summary.json"
    summary = json.loads(path.read_text()) if path.exists() else {"runs": [], "models": []}
    for n in names:
        res = run_one(n, a.seed, a.placement, a.backend, a.model, a.rounds, a.keep)
        print(json.dumps(res), flush=True)
        summary["runs"].append(res)
        if res["model"] not in summary["models"]:
            summary["models"].append(res["model"])
        summary["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        path.write_text(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
