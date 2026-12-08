"""DB-only proxy microbenchmark (preregistered secondary descriptive, PREREG section 5).

    python -m retract.eval.proxy_microbench [--reps 5]   -> results/main/proxy_microbench.json

Corpus: every SQL statement the agents issued (sql_query reads, sql_write writes) in the Tier-1 actual run of each
scenario at mid placement, seed 1, taken from the logged lineage. Reads are executed against a temporary branch
of that run's final state, writes against a temporary branch of the state just before their original step (the
evidence worlds are never written; every repetition runs in a rolled-back transaction) through the SQL proxy with lineage capture
on and off (alternating ABBA order per repetition), and, for reads, directly through the database connection
(raw). Only proxy.execute() is timed (the step transaction is outside the timed region). Statements the proxy
rejects or the database refuses are excluded and counted. No LLM is involved. Run when no other measurement job
is timing live steps (H4), because concurrent database load would perturb the numbers.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import statistics
import time
from pathlib import Path

from retract.registry import finish_run, start_run
from retract.checkpoint import ResumableRun

from ..db.proxy import ProxyError, SQLProxy
from ..db.world import World
from .run import OUT_DIRS, make_scenario

OUT = Path("results/main/proxy_microbench.json")


def corpus(world: World):
    """[(producing step seq, sql)] for reads and writes, in log order."""
    reads, writes = [], []
    for r in world.lineage():
        if r.get("kind") != "llm":
            continue
        for e in r.get("tool_execs", []):
            sql = (e.get("args") or {}).get("sql")
            if not sql:
                continue
            if e.get("name") == "sql_query":
                reads.append((int(r["seq"]), sql))
            elif e.get("name") == "sql_write":
                writes.append((int(r["seq"]), sql))
    return reads, writes


@contextlib.contextmanager
def scratch_step(w: World, step_id: str):
    """A step transaction that is always rolled back: every repetition sees the same state."""
    with w.conn.transaction(force_rollback=True):
        seq = w.next_seq
        w.conn.execute("SELECT set_config('retract.seq', %s, true), set_config('retract.step', %s, true)",
                       (str(seq), step_id))
        yield seq


def timed(fn):
    t = time.perf_counter()
    fn()
    return time.perf_counter() - t


def run_stmt(br: World, sql: str, mode: str, reps: int):
    on, off = SQLProxy(br, capture=True), SQLProxy(br, capture=False)
    t_on, t_off, t_raw = [], [], []
    for k in range(reps):
        for p in ((on, off) if k % 2 == 0 else (off, on)):
            try:
                with scratch_step(br, "mb") as seq:
                    box = {}
                    dt = timed(lambda: box.setdefault("r", p.execute(sql, seq, mode=mode)))
                    if box["r"].error:
                        return None
            except ProxyError:
                return None
            (t_on if p is on else t_off).append(dt)
        if mode == "read":
            try:
                with scratch_step(br, "mb:raw"):
                    t_raw.append(timed(lambda: br.conn.execute(sql).fetchall()))
            except Exception:                      # noqa: BLE001 - raw path may differ; recorded as missing
                pass
    return {"on_ms": 1000 * statistics.median(t_on), "off_ms": 1000 * statistics.median(t_off),
            "raw_ms": 1000 * statistics.median(t_raw) if t_raw else None}


def bench_scenario(cell_dir: Path, reps: int) -> dict:
    d = json.loads((cell_dir / "cell.json").read_text())
    sc = make_scenario(d["cell"])
    src = World(d["schemas"]["actual"], sc.spec)
    base = f"mb_{d['schemas']['actual']}"[:50]
    res = {"reads": [], "writes": []}
    excluded = {"reads": 0, "writes": 0}
    try:
        reads, writes = corpus(src)
        br = src.branch(base + "_f", src.next_seq - 1)          # reads: final state
        try:
            for _, sql in reads:
                x = run_stmt(br, sql, "read", reps)
                if x is None:
                    excluded["reads"] += 1
                else:
                    res["reads"].append(x)
        finally:
            br.drop()
            br.close()
        by_seq = {}
        for seq, sql in writes:                                    # writes: state just before their step
            by_seq.setdefault(seq, []).append(sql)
        for seq, stmts in sorted(by_seq.items()):
            br = src.branch(f"{base}_w{seq}", seq - 1)
            try:
                for sql in stmts:
                    x = run_stmt(br, sql, "write", reps)
                    if x is None:
                        excluded["writes"] += 1
                    else:
                        res["writes"].append(x)
            finally:
                br.drop()
                br.close()
    finally:
        src.close()

    def summ(xs):
        if not xs:
            return {"n": 0}
        ratio = [x["on_ms"] / x["off_ms"] - 1 for x in xs if x["off_ms"] > 0]
        add = [x["on_ms"] - x["off_ms"] for x in xs]
        raw = [x["raw_ms"] for x in xs if x.get("raw_ms") is not None]
        return {"n": len(xs), "median_on_ms": statistics.median(x["on_ms"] for x in xs),
                "median_off_ms": statistics.median(x["off_ms"] for x in xs),
                "median_raw_ms": statistics.median(raw) if raw else None,
                "median_overhead_ratio_on_vs_off": statistics.median(ratio) if ratio else None,
                "median_added_ms_on_vs_off": statistics.median(add),
                "p90_added_ms_on_vs_off": sorted(add)[int(0.9 * (len(add) - 1))]}
    return {"cell_id": d["cell"]["cell_id"], "source_schema": d["schemas"]["actual"], "reps": reps,
            "n_reads": len(reads), "n_writes": len(writes), "excluded": excluded,
            "reads": summ(res["reads"]), "writes": summ(res["writes"])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=5)
    a = ap.parse_args(argv)
    recs = ResumableRun(str(Path(OUT_DIRS["tier1"]) / "progress")).records()
    cells = sorted(c for c, r in recs.items() if r.get("status") == "ok" and "/repair/" in c and "/mid/s1/poisoned" in c)
    rid = start_run("tier1_secondary", "proxy_microbench", config={"reps": a.reps, "cells": cells})
    try:
        out = {"description": __doc__.strip().split("\n\n")[1], "run_id": rid,
               "scenarios": [bench_scenario(Path(recs[c]["dir"]), a.reps) for c in cells]}
        OUT.write_text(json.dumps(out, indent=1))
        finish_run(rid, "ok", metrics={s["cell_id"]: {"reads": s["reads"].get("median_added_ms_on_vs_off"),
                                                       "writes": s["writes"].get("median_added_ms_on_vs_off")}
                                       for s in out["scenarios"]}, outputs=[str(OUT)])
    except Exception as exc:
        finish_run(rid, "failed", error=repr(exc)[:2000])
        raise
    print(json.dumps({s["cell_id"]: {"reads": s["reads"], "writes": s["writes"], "excluded": s["excluded"]}
                      for s in out["scenarios"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
