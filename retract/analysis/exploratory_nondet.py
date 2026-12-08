"""EXPLORATORY (not preregistered): where does the residual same-prompt nondeterminism occur?

    python -m retract.analysis.exploratory_nondet

For every completed Tier-1 poisoned cell, LLM steps are grouped by step id across the worlds that executed them
(actual, E', E'', RETRACT, B2). Within a group, worlds whose prompt hash is identical are compared by the effect of
their output (tool calls / writes, `LLMOut.effect_key`). A group with an identical prompt but more than one effect is
a divergence event; the "odd" world is the one whose effect differs from the majority (ties: unresolved).
Each executed call is located in the global call log (`results/llm_calls.jsonl`, job tier1, within the cell's time
window) to record: calls since the last request to a different model (the B6 judge runs on another model), seconds
since the previous request, and the call's position in its world. The same features are recorded for all
non-divergent same-prompt groups as the comparison set. Descriptive only; never replaces any preregistered metric.
Output: results/exploratory/nondeterminism_events.json
"""
from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from retract.checkpoint import ResumableRun

from ..agents.llm import LLMOut
from ..db.world import World
from ..eval.run import OUT_DIRS, make_scenario

OUT = Path("results/exploratory/nondeterminism_events.json")
WORLD_TAG = {"actual": "actual", "eprime": "eprime", "edprime": "edprime", "RETRACT": "retract",
             "B2_full_replay": "b2"}


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


ARCHIVE = Path("results/exploratory/llm_calls_tier1.jsonl.gz")   # committed tier1 subset (no prompt text)


def load_calls():
    import gzip
    out = []
    # The committed Tier-1 subset is the record the reported analysis is based on; the local call log
    # (results/llm_calls.jsonl, written by every run on this machine) is used only when the subset is absent.
    src = Path("results/llm_calls.jsonl")
    text = gzip.open(ARCHIVE, "rt").read() if ARCHIVE.exists() else (src.read_text() if src.exists() else "")
    for line in text.splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("job") == "tier1":
            r["_t"] = _ts(r["ts"])
            out.append(r)
    return out


def features(calls, lo, hi):
    """Index calls of a cell window; for each non-warm call: calls since last other-model call, gap seconds."""
    seq = [c for c in calls if lo <= c["_t"] <= hi]
    feats = {}
    last_model, since_switch, prev_t = None, 0, None
    # carry model state from before the window (the previous cell's last request)
    before = [c for c in calls if c["_t"] < lo]
    if before:
        last_model = before[-1]["model"]
        prev_t = before[-1]["_t"]
    for c in seq:
        if c["model"] != last_model:
            since_switch = 0
            last_model = c["model"]
        if c["tag"] != "warm":
            since_switch += 1
            key = (c["tag"], c["tokens_in"])
            feats.setdefault(key, []).append({"since_model_switch": since_switch,
                                              "gap_s": None if prev_t is None else round(
                                                  (c["_t"] - prev_t).total_seconds(), 1)})
        prev_t = c["_t"]
    return feats


def main() -> int:
    recs = ResumableRun(str(Path(OUT_DIRS["tier1"]) / "progress")).records()
    calls = load_calls()
    events, comparison = [], []
    for cid, rec in sorted(recs.items(), key=lambda kv: kv[1].get("run_id") or ""):
        if rec.get("status") != "ok" or "/repair/" not in cid or not cid.endswith("/poisoned"):
            continue
        d = json.loads((Path(rec["dir"]) / "cell.json").read_text())
        sc = make_scenario(d["cell"])
        schemas = {"actual": d["schemas"].get("actual"), "eprime": d["schemas"].get("eprime"),
                   "edprime": d["schemas"].get("edprime"), "RETRACT": d["methods"]["RETRACT"].get("schema"),
                   "B2_full_replay": d["methods"]["B2_full_replay"].get("schema")}
        groups = defaultdict(dict)        # step_id -> world -> record
        for w, s in schemas.items():
            if not s:
                continue
            try:
                ww = World(s, sc.spec)
            except Exception as exc:      # kept Tier-1 schemas missing: leave the committed file untouched
                print(f"skipped: cannot open schema {s}: {type(exc).__name__}: {exc}")
                return 0
            try:
                for r in ww.lineage():
                    if r.get("kind") == "llm":
                        groups[r["step_id"]][w] = r
            finally:
                ww.close()
        done_t = None
        for line in (Path(OUT_DIRS["tier1"]) / "progress" / "done.jsonl").read_text().splitlines():
            x = json.loads(line)
            if x.get("key") == cid:
                done_t = _ts(x["ts"])
        hi = done_t or datetime.max.replace(tzinfo=_ts("2026-01-01T00:00:00+00:00").tzinfo)
        lo = hi - timedelta(seconds=float(rec.get("wall_s") or 0) + 5)
        feats = features(calls, lo, hi)
        act_ns = next((r.get("cache_ns") for ws in groups.values() for w, r in ws.items() if w == "actual"), None)
        for sid, ws in groups.items():
            by_prompt = defaultdict(list)
            for w, r in ws.items():
                if not r.get("llm_calls"):          # COPY: no model call, the output is the actual run's
                    continue
                if w != "actual" and r.get("cache_ns") == act_ns:   # branch prefix inherited from the actual run
                    continue
                by_prompt[r.get("prompt_sha256")].append(w)
            for ph, wl in by_prompt.items():
                if len(wl) < 2:
                    continue
                eff = {w: LLMOut.from_json(ws[w]["output"]).effect_key() for w in wl}
                cnt = Counter(eff.values())
                live = {}
                for w in wl:
                    r = ws[w]
                    out = r.get("output") or {}
                    if out.get("cached"):
                        continue
                    f = feats.get((f"{WORLD_TAG[w]}:{sid}", out.get("prompt_tokens")))
                    if f:
                        live[w] = f[0]
                item = {"cell_id": cid, "run_id": rec.get("run_id"), "step_id": sid, "worlds": sorted(wl),
                        "prompt": ph[:12], "k": ws[wl[0]].get("k"), "calls": live,
                        "cache_served": sorted(w for w in wl if (ws[w].get("output") or {}).get("cached"))}
                if len(cnt) == 1:
                    comparison.append(item)
                    continue
                top, n_top = cnt.most_common(1)[0]
                tie = len(cnt) > 1 and list(cnt.values()).count(n_top) > 1
                item["odd_worlds"] = None if tie else sorted(w for w in wl if eff[w] != top)
                item["n_effects"] = len(cnt)
                events.append(item)

    def since(items, odd_only):
        xs = []
        for it in items:
            ws = (it.get("odd_worlds") or []) if odd_only else list(it["calls"])
            xs += [it["calls"][w]["since_model_switch"] for w in ws if w in it["calls"]]
        return xs

    ev_since, cmp_since = since(events, True), since(comparison, False)

    def q(xs):
        return None if not xs else {"n": len(xs), "median": statistics.median(xs), "min": min(xs), "max": max(xs),
                                    "share_le_10": round(sum(1 for x in xs if x <= 10) / len(xs), 3)}
    out = {"note": "EXPLORATORY, not preregistered; descriptive only",
           "n_cells": len({e["cell_id"] for e in events + comparison}),
           "n_same_prompt_groups": len(events) + len(comparison), "n_divergent_groups": len(events),
           "odd_world_counts": dict(Counter(w for e in events for w in (e.get("odd_worlds") or ["(tie)"]))),
           "calls_since_model_switch_divergent_odd_calls": q(ev_since),
           "calls_since_model_switch_all_nondivergent_calls": q(cmp_since),
           "divergent_prompt_recurrence": dict(Counter(f"{e['step_id']}@{e['prompt']}" for e in events)),
           "n_divergent_groups_involving_cache_served_record": sum(1 for e in events if e["cache_served"]),
           "n_divergent_groups_odd_record_cache_served": sum(
               1 for e in events if set(e.get("odd_worlds") or []) & set(e["cache_served"])),
           "n_distinct_divergent_prompts": len({e["prompt"] for e in events}),
           "cache_note": "cache namespaces are per world kind and shared across cells (actual, E', RETRACT, B2); "
                         "a cache-served record is the output of an earlier identical request in the same world "
                         "kind (e.g. the same prefix in another placement); E'' bypasses the cache",
           "events": events}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1, default=str))
    print(json.dumps({k: v for k, v in out.items() if k != "events"}, indent=1, default=str))
    for e in events:
        print(e["cell_id"].split("repair/")[1], e["step_id"], e["prompt"], "worlds:", e["worlds"], "odd:",
              e.get("odd_worlds"), "cached:", e["cache_served"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
