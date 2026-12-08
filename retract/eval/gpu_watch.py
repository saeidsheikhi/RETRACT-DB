"""Wait until the Ollama server serves models on its GPU, then exit 0 (used to gate Tier 2).

    python -m retract.eval.gpu_watch --deadline 2026-12-06T00:00:00+00:00 [--interval-min 5]

Background: in the reported run, from about 07:03 UTC on 2026-12-04 the model server loaded every model with size_vram 0 (CPU only), ~30x slower
than during Tier 1, which makes the Tier-2 runs infeasible. A model that is loaded on CPU stays there while it is
used, so this watcher never runs workloads. Loop: if any loaded model has size_vram > 0 -> GPU is back (exit 0);
if a model is loaded on CPU -> wait for its keep-alive to expire; if nothing is loaded -> send one 1-token probe
request to the judge model (cache bypassed, tag gpu_probe) and check where it was loaded. Exit 3 at the deadline.
Inference requests only, through the LLM gateway; nothing on the server is changed.
"""
from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone

from retract.llm import gateway


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deadline", required=True, help="ISO 8601 time with offset; exit 3 when it is reached")
    ap.add_argument("--interval-min", type=float, default=5.0)
    a = ap.parse_args(argv)
    deadline = datetime.fromisoformat(a.deadline)
    judge = gateway.selected_model("judge")
    c = gateway.ollama()
    while datetime.now(timezone.utc) < deadline:
        try:
            ps = c.ps()
        except Exception as exc:
            print(f"[gpu_watch] {_now()} ps failed: {exc!r}", flush=True)
            time.sleep(60 * a.interval_min)
            continue
        state = [(m.get("name"), round((m.get("size_vram") or 0) / 1e9, 1)) for m in ps]
        if any(v > 0 for _, v in state):
            print(f"[gpu_watch] {_now()} GPU in use by loaded model(s): {state} -> go", flush=True)
            return 0
        if state:
            print(f"[gpu_watch] {_now()} loaded on CPU only: {state}; waiting for keep-alive expiry", flush=True)
            time.sleep(60 * a.interval_min)
            continue
        try:
            c.chat(judge, [{"role": "user", "content": f"gpu probe {_now()}: reply with one word"}],
                   options={"num_predict": 1, "temperature": 0, "seed": 1}, cache_policy="bypass", tag="gpu_probe")
        except Exception as exc:
            print(f"[gpu_watch] {_now()} probe request failed: {exc!r}", flush=True)
        time.sleep(5)
        state = [(m.get("name"), round((m.get("size_vram") or 0) / 1e9, 1)) for m in c.ps()]
        print(f"[gpu_watch] {_now()} probe of {judge}: {state}", flush=True)
        if any(v > 0 for _, v in state):
            return 0
        time.sleep(60 * a.interval_min)
    print(f"[gpu_watch] {_now()} deadline reached without GPU", flush=True)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
