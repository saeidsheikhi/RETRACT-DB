"""Tier-0 pilot for item 2e (OpenRouter cross-family): at most 3 agent calls through the budget-capped gateway, to
check tool calling and the message conversion before any 2e run. Pilot seed 9001 (disjoint from Tier-1/2 seeds).

    python -m retract.eval.pilot_2e --model meta-llama/llama-3.1-8b-instruct
Writes results/pilot/pilot_2e.json; registered as a pilot run.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from retract.registry import finish_run, start_run

from ..agents.harness import Executor
from ..agents.llm import OpenRouterBackend
from ..db.world import World, drop_schemas
from ..workloads import build

PURPOSE = "RETRACT tier-2e pilot: check tool calling of the cross-family agent model (<=3 calls)"


class _Stop(Exception):
    pass


class Limited:
    def __init__(self, inner, limit):
        self.inner, self.limit, self.calls, self.log = inner, limit, [], []
        self.model, self.name = inner.model, inner.name

    def chat(self, messages, tools, options, namespace, policy="use", tag="", format=None):
        if len(self.calls) >= self.limit:
            raise _Stop()
        out = self.inner.chat(messages, tools, options, namespace, policy=policy, tag=tag, format=format)
        self.calls.append(out)
        self.log.append({"n_messages": len(messages), "roles": [m.get("role") for m in messages],
                         "tool_calls": out.tool_calls, "content": (out.content or "")[:300],
                         "prompt_tokens": out.prompt_tokens, "completion_tokens": out.completion_tokens,
                         "latency_s": round(out.latency_s or 0, 2), "cached": out.cached})
        return out

    def __getattr__(self, k):
        return getattr(self.inner, k)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--calls", type=int, default=3)
    a = ap.parse_args(argv)
    calls = min(a.calls, 3)
    sc = build("procurement_ap", 9001, "mid", None, 10)
    llm = Limited(OpenRouterBackend(a.model, PURPOSE), calls)
    rid = start_run("pilot", "2e_openrouter_pilot", config={"model": a.model, "calls": calls, "seed": 9001},
                    seeds=[9001], models=[a.model])
    schema = "p0_2e_pilot"
    drop_schemas(schema)
    w = World.create(schema, sc.spec)
    err = None
    try:
        try:
            Executor(w, sc, llm, "actual", seed=9001).run()
        except _Stop:
            pass
    except Exception as exc:
        err = repr(exc)[:500]
    finally:
        w.close()
        drop_schemas(schema)
    ok = err is None and len(llm.calls) == calls and all(isinstance(c["tool_calls"], list) for c in llm.log)
    out = {"run_id": rid, "model": a.model, "calls": llm.log, "error": err,
           "tool_call_steps": sum(1 for c in llm.log if c["tool_calls"]), "ok": ok}
    f = Path("results/pilot/pilot_2e.json")
    f.write_text(json.dumps(out, indent=1, default=str))
    finish_run(rid, "ok" if ok else "failed", metrics={"calls": len(llm.calls),
                                                        "tool_call_steps": out["tool_call_steps"]},
               outputs=[str(f)], error=err)
    print(json.dumps(out, indent=1, default=str)[:4000])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
