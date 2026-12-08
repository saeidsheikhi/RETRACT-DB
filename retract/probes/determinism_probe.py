"""Engineering probe (Tier 0, pilot seeds only): does the server's output for an identical request depend on the
preceding calls (prompt-prefix KV-cache reuse)? Replays N oracle requests from the LLM cache in two orders under
three conditions: raw, primer (a short unrelated request before each call), and repeated (same order twice).

    python -m retract.probes.determinism_probe --seed 9001 --n 12
Writes results/pilot/determinism_probe.json; registered as a pilot run.
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import time
from pathlib import Path

from retract import paths
from retract.llm import gateway
from retract.registry import finish_run, start_run


def effect(res) -> str:
    return json.dumps({"c": (res.content or "").strip() if not res.tool_calls else "",
                       "t": [[c.get("name"), c.get("arguments")] for c in res.tool_calls]}, sort_keys=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=9001, help="run seed identifying the pilot run's requests")
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--ns", type=int, default=1)
    a = ap.parse_args(argv)
    con = sqlite3.connect(str(paths.LLM_CACHE_DB))
    rows = con.execute("SELECT request, response, created_at FROM responses WHERE provider='ollama' "
                       "ORDER BY created_at").fetchall()
    reqs = []
    for rq, rs, ts in rows:
        r = json.loads(rq)
        if r.get("sample_index") != a.ns or (r.get("options") or {}).get("seed") != a.seed or not r.get("tools"):
            continue
        reqs.append((r, json.loads(rs)))
    rng = random.Random(7)
    pick = sorted(rng.sample(range(len(reqs)), min(a.n, len(reqs))))
    sel = [reqs[i] for i in pick]
    cli = gateway.ollama()
    model = sel[0][0]["model"]
    rid = start_run("pilot", "engineering/determinism_probe", config={"n": len(sel), "ns": a.ns, "seed": a.seed},
                    seeds=[9001], models=[model])
    primer = [{"role": "user", "content": "ping"}]
    out = {"n": len(sel), "model": model, "conditions": {}}
    try:
        def call(r, ns):
            return cli.chat(r["model"], r["messages"], tools=r.get("tools"), format=r.get("format"),
                            options=r["options"], cache_policy="bypass", sample_index=ns, tag="detprobe")
        orders = {"forward": list(range(len(sel))), "shuffled": rng.sample(range(len(sel)), len(sel))}
        res = {}
        base_ns = 6000
        for cond in ("raw", "primer"):
            for oname, order in orders.items():
                for rep in (0, 1):
                    k = f"{cond}/{oname}/{rep}"
                    res[k] = {}
                    for i in order:
                        if cond == "primer":
                            cli.chat(model, primer, options={"temperature": 0, "seed": 0, "num_predict": 1,
                                                             "num_ctx": sel[i][0]["options"].get("num_ctx", 8192)},
                                     cache_policy="bypass", sample_index=base_ns + 999, tag="detprobe-primer")
                        res[k][i] = effect(call(sel[i][0], base_ns + len(res)))
        orig = {i: json.dumps({"c": (sel[i][1].get("content") or "").strip() if not sel[i][1].get("tool_calls") else "",
                               "t": [[c.get("name"), c.get("arguments")] for c in sel[i][1].get("tool_calls") or []]},
                              sort_keys=True) for i in range(len(sel))}
        for cond in ("raw", "primer"):
            keys = [k for k in res if k.startswith(cond + "/")]
            agree_all = sum(1 for i in range(len(sel)) if len({res[k][i] for k in keys}) == 1)
            agree_orig = sum(1 for i in range(len(sel)) if all(res[k][i] == orig[i] for k in keys))
            out["conditions"][cond] = {"requests_identical_across_4_replays": agree_all,
                                       "requests_equal_to_original_in_all_replays": agree_orig,
                                       "per_replay_equal_to_original": {k: sum(1 for i in range(len(sel))
                                                                               if res[k][i] == orig[i]) for k in keys}}
        Path("results/pilot").mkdir(parents=True, exist_ok=True)
        Path("results/pilot/determinism_probe.json").write_text(json.dumps(out, indent=1))
        finish_run(rid, "ok", metrics={f"{c}_identical": v["requests_identical_across_4_replays"]
                                       for c, v in out["conditions"].items()},
                   outputs=["results/pilot/determinism_probe.json"])
        print(json.dumps(out, indent=1))
        return 0
    except Exception as exc:
        finish_run(rid, "failed", error=repr(exc)[:1000])
        raise


if __name__ == "__main__":
    raise SystemExit(main())
