"""Engineering probe 3 (derived from probe 2) (Tier 0, pilot seed 9001 requests only): is the output for an identical request independent
of the server's call history when a deterministic per-request nonce is placed at the start of the prompt
(preventing cross-request prompt-prefix KV reuse)? Compares 'raw' requests with 'nonce' requests under three call
histories: forward order, reverse order, and forward order with an interloper request before each call.

    python -m retract.probes.determinism_probe3 --seed 9001 --ns 1001 --n 30
Conditions: nonce, nonce+warm (a num_predict=1 copy of the request immediately before it); histories forward,
reverse, interloper, repeat (each request twice in a row). Writes results/pilot/determinism_probe3.json (registered as a pilot engineering run).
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

from retract.agents.llm import with_nonce


def effect(res) -> str:
    return json.dumps({"c": (res.content or "").strip() if not res.tool_calls else "",
                       "t": [[c.get("name"), c.get("arguments")] for c in res.tool_calls]}, sort_keys=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=9001)
    ap.add_argument("--ns", type=int, default=1001)
    ap.add_argument("--n", type=int, default=24)
    a = ap.parse_args(argv)
    con = sqlite3.connect(str(paths.LLM_CACHE_DB))
    reqs = []
    for rq, ts in con.execute("SELECT request, created_at FROM responses WHERE provider='ollama' ORDER BY created_at"):
        r = json.loads(rq)
        if r.get("sample_index") == a.ns and (r.get("options") or {}).get("seed") == a.seed and r.get("tools"):
            reqs.append(r)
    start = len(reqs) // 3
    sel = reqs[start:start + a.n]            # consecutive requests: same-agent steps share long prefixes
    cli = gateway.ollama()
    model = sel[0]["model"]
    rid = start_run("pilot", "engineering/determinism_probe3", config=vars(a), seeds=[a.seed], models=[model])
    rng = random.Random(11)
    try:
        res, timing = {}, {}

        def send(i, ns, warm, tag):
            msgs = with_nonce(sel[i]["messages"], sel[i]["tools"], sel[i]["options"])
            if warm:
                cli.chat(model, msgs, tools=sel[i]["tools"], options={**sel[i]["options"], "num_predict": 1},
                         cache_policy="bypass", sample_index=7300, tag="detprobe3-warm")
            return cli.chat(model, msgs, tools=sel[i]["tools"], options=sel[i]["options"], cache_policy="bypass",
                            sample_index=ns, tag=tag)
        for cond in ("nonce", "nonce_warm"):
            for hist in ("forward", "reverse", "interloper", "repeat"):
                key = f"{cond}/{hist}"
                order = list(range(len(sel)))
                if hist == "reverse":
                    order.reverse()
                res[key], lat = {}, []
                for i in order:
                    if hist == "interloper":
                        j = rng.choice([x for x in range(len(sel)) if x != i])
                        send(j, 7200, False, "detprobe3-interloper")
                    if hist == "repeat":
                        send(i, 7201, cond == "nonce_warm", "detprobe3-repeat1")
                    t0 = time.time()
                    r = send(i, 7210 + len(res), cond == "nonce_warm", "detprobe3")
                    lat.append(time.time() - t0)
                    res[key][i] = effect(r)
                timing[key] = round(sum(lat) / len(lat), 3)
        out = {"n": len(sel), "model": model, "mean_latency_s": timing, "conditions": {}}
        for cond in ("nonce", "nonce_warm"):
            keys = [k for k in res if k.startswith(cond + "/")]
            out["conditions"][cond] = {
                "identical_across_histories": sum(1 for i in range(len(sel)) if len({res[k][i] for k in keys}) == 1),
                "differing_requests": [{"i": i, "variants": len({res[k][i] for k in keys}),
                                        "by_history": {k.split("/")[1]: res[k][i][:160] for k in keys}}
                                       for i in range(len(sel)) if len({res[k][i] for k in keys}) > 1],
                "pairwise_equal": {f"{x}~{y}": sum(1 for i in range(len(sel)) if res[x][i] == res[y][i])
                                   for ii, x in enumerate(keys) for y in keys[ii + 1:]}}
        Path("results/pilot/determinism_probe3.json").write_text(json.dumps(out, indent=1))
        finish_run(rid, "ok", metrics={f"{c}_identical": v["identical_across_histories"]
                                       for c, v in out["conditions"].items()},
                   outputs=["results/pilot/determinism_probe3.json"])
        print(json.dumps(out, indent=1))
        return 0
    except Exception as exc:
        finish_run(rid, "failed", error=repr(exc)[:1000])
        raise


if __name__ == "__main__":
    raise SystemExit(main())
