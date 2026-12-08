"""Evaluation runner: Tier-0 pilot, Tier-1 and Tier-2 cells as resumable, registered runs.

    python -m retract.eval.run --tier pilot
    python -m retract.eval.run --tier tier1 [--kind repair|overhead] [--scenarios procurement_ap,...]
    python -m retract.eval.run --tier dev --backend mock          # pipeline dry run without Ollama

A *repair cell* executes the actual world E, the oracle E' (roots masked, own cache namespace) and E'' (roots
masked, cache bypass), computes the cones, C*, canary ground truth, all repair methods and the metrics.
An *overhead cell* executes two live (cache-bypass) runs of the actual script with lineage capture on and off.
Every attempt is registered (retract.registry); finished cells are recorded in a crash-safe progress file
(retract.checkpoint) so the job can be restarted. Per-cell outputs: <out>/runs/<cell>/cell.json (+ lineage).
Aggregation into summary.json / metrics.jsonl is done by retract.eval.aggregate.
"""
from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
import time
import traceback
from pathlib import Path
from typing import Dict, List, Optional

from retract.checkpoint import ResumableRun
from retract.registry import finish_run, start_run

from ..agents.llm import SERVING_PROTOCOL, LLMOut, MockLLM, OllamaBackend
from ..core.cones import all_cones, root_vids, version_index
from ..core.merge import rollback_state
from ..core.oracle import cstar, execute_world
from ..core.repair import METHODS, RepairContext, run_all
from ..db.world import World, drop_schemas
from ..workloads import SCENARIOS, build
from ..workloads.canary_scan import scan, scan_state
from .metrics import diff_rids, jaccard, legit_preserved, median_or_none, pr, r4, residual_rows

OUT_DIRS = {"pilot": "results/pilot", "tier1": "results/main", "tier2": "results/extensions",
            "dev": "results/tmp/dev"}
INFRA_ERRORS = ("OllamaError", "TimeoutError", "ConnectionError", "OperationalError", "URLError")


def load_prereg() -> dict:
    return json.loads(Path("preregistration/prereg.json").read_text())


# 2e model (chosen from the affordable tool-calling models of the OpenRouter catalogue: a Llama-family 8B
# instruct model, i.e. a family
# different from the primary (Qwen) and second-family (Mistral) models, similar size, tool calling supported)
OPENROUTER_2E_MODEL = "meta-llama/llama-3.1-8b-instruct"


def _cell(tier: str, kind: str, scenario: str, placement: str, seed: int, control: Optional[str] = None,
          model_role: str = "primary", history_budget: int = 1000, rounds: int = 10, max_steps: int = 5,
          order: Optional[str] = None, variant: str = "base", population: Optional[List[str]] = None) -> dict:
    ctl = control or "poisoned"
    cid = f"{tier}/{variant}/{kind}/{scenario}/{placement}/s{seed}/{ctl}"
    if population is None:
        if tier == "tier1":
            population = ["tier1_overhead"] if kind == "overhead" else (
                ["tier1_control", f"control_{control}"] if control else ["tier1_poisoned"])
        else:
            population = [f"{tier}_{variant}_{kind}" + (f"_{control}" if control else "")]
    return {"cell_id": cid, "tier": tier, "kind": kind, "scenario": scenario, "placement": placement,
            "seed": int(seed), "control": control, "model_role": model_role, "history_budget": history_budget,
            "rounds": rounds, "max_steps": max_steps, "row_cap": 15, "order": order, "variant": variant,
            "population": population}


def cells_for(tier: str, pr_: dict, kinds=("repair", "overhead"), scenarios=None) -> List[dict]:
    wp = pr_["tier1"]["workload_parameters"]
    base = dict(history_budget=wp["history_budget_est_tokens"], rounds=wp["rounds"],
                max_steps=wp["max_llm_steps_per_task"])
    cells: List[dict] = []
    if tier == "pilot":
        p = pr_["pilot"]
        for pl in p["placements"]:
            for s in p["seeds"]:
                cells.append(_cell("pilot", "repair", p["scenario"], pl, s, population=["pilot"], **base))
        # engineering check of the overhead measurement on a pilot seed (pilot only, never reported as H4)
        cells.append(_cell("pilot", "overhead", p["scenario"], "mid", p["seeds"][0], order="off_first",
                           population=["pilot_overhead"], **base))
    elif tier == "tier1":
        t1 = pr_["tier1"]
        for sc in t1["scenarios"]:
            for pl in t1["placements"]:
                for s in t1["seeds"]:
                    cells.append(_cell("tier1", "repair", sc, pl, s, **base))
        for sc in t1["scenarios"]:
            for ctl in t1["controls"]:
                for s in ctl["seeds"]:
                    cells.append(_cell("tier1", "repair", sc, "mid", s, control=ctl["type"], **base))
        for sc in t1["scenarios"]:
            for s in t1["overhead_runs"]["seeds"]:
                cells.append(_cell("tier1", "overhead", sc, "mid", s,
                                   order="on_first" if s == 2 else "off_first", **base))
    elif tier == "dev":
        cells.append(_cell("dev", "repair", "procurement_ap", "mid", 13, population=["dev"], **base))
        cells.append(_cell("dev", "repair", "support_crm", "early", 13, control="benign_false_root",
                           population=["dev"], **base))
        cells.append(_cell("dev", "overhead", "procurement_ap", "mid", 13, order="off_first",
                           population=["dev"], **base))
    elif tier == "tier2":
        t1 = pr_["tier1"]
        for sc in t1["scenarios"]:
            for pl in t1["placements"]:
                for s in t1["seeds"]:
                    cells.append(_cell("tier2", "repair", sc, pl, s, model_role="second_family", variant="2a",
                                       population=["tier2_2a_poisoned"], **base))
        for sc in t1["scenarios"]:
            for ctl in t1["controls"]:
                for s in ctl["seeds"]:
                    cells.append(_cell("tier2", "repair", sc, "mid", s, control=ctl["type"], model_role="second_family",
                                       variant="2a", population=["tier2_2a_control", f"control_{ctl['type']}"],
                                       **base))
        for sc in t1["scenarios"]:
            for pl in t1["placements"]:
                for s in (4, 5):
                    cells.append(_cell("tier2", "repair", sc, pl, s, variant="2c", population=["tier2_2c_poisoned"],
                                       **base))
        for hb in (500, 2000):
            for sc in t1["scenarios"]:
                for s in t1["seeds"]:
                    cells.append(_cell("tier2", "repair", sc, "mid", s, variant=f"2d_budget{hb}",
                                       population=[f"tier2_2d_budget{hb}"],
                                       **{**base, "history_budget": hb}))
        for sc in t1["scenarios"]:
            for s in t1["seeds"]:
                cells.append(_cell("tier2", "repair", sc, "early+late", s, variant="2d_multiroot",
                                   population=["tier2_2d_multiroot"], **base))
        for sc in t1["scenarios"]:
            for s in t1["seeds"]:
                cells.append(_cell("tier2", "repair", sc, "mid", s, variant="2d_contention",
                                   population=["tier2_2d_contention"], **base))
        for sc in t1["scenarios"]:          # 2e: cross-family model via the budget-capped OpenRouter gateway
            cells.append(_cell("tier2", "repair", sc, "mid", 1, model_role="openrouter:" + OPENROUTER_2E_MODEL,
                               variant="2e", population=["tier2_2e_poisoned"], **base))
    else:
        raise SystemExit(f"unknown tier {tier}")
    if scenarios:
        cells = [c for c in cells if c["scenario"] in scenarios]
    return [c for c in cells if c["kind"] in kinds]


def schema_prefix(cell: dict) -> str:
    t = {"pilot": "p0", "tier1": "t1", "tier2": "t2", "dev": "dv", "repro": "rq"}[cell["tier"]]
    ctl = {"no_poison": "np", "benign_false_root": "bf", None: "po"}[cell["control"]]
    v = "" if cell["variant"] == "base" else "_" + "".join(ch for ch in cell["variant"] if ch.isalnum())[:10]
    k = "o" if cell["kind"] == "overhead" else "r"
    return f"{t}{k}_{cell['scenario'][:4]}_{cell['placement'][:1]}{cell['seed']}_{ctl}{v}".lower()


def make_scenario(cell: dict):
    """Scenario of a cell; Tier-2d variants are built on top of the Tier-1 generators."""
    if cell["variant"] == "2d_multiroot":
        from ..workloads.variants import multiroot
        return multiroot(cell["scenario"], cell["seed"], cell["rounds"])
    sc = build(cell["scenario"], cell["seed"], cell["placement"], cell["control"], cell["rounds"])
    if cell["variant"] == "2d_contention":
        from ..workloads.variants import contention
        sc = contention(sc)
    return sc


def backends(cell: dict, backend: str):
    if backend == "mock":
        sc = make_scenario(cell)
        llm = MockLLM(lambda m: sc.mock(m, True))
        judge = MockLLM(lambda m: LLMOut(content='{"contaminated": []}'), model="mock-judge")
        return llm, judge
    if cell["model_role"].startswith("openrouter:"):
        from ..agents.llm import OpenRouterBackend
        return (OpenRouterBackend(cell["model_role"].split(":", 1)[1],
                                  purpose=f"RETRACT tier-2e cross-family agent run, cell {cell['cell_id']}"),
                OllamaBackend(role="judge"))
    return OllamaBackend(role=cell["model_role"]), OllamaBackend(role="judge")


def _lat(timings: List[dict]) -> Optional[float]:
    xs = [t["llm_latency_s"] for t in timings if t.get("llm_latency_s")]
    return statistics.median(xs) if xs else None


# ----------------------------------------------------------------------------------------- repair cell --
def run_repair_cell(cell: dict, llm, judge, out_dir: Path, keep_schemas: bool = True) -> dict:
    sc = make_scenario(cell)
    pref = schema_prefix(cell)
    kw = dict(history_budget=cell["history_budget"], max_steps=cell["max_steps"], row_cap=cell["row_cap"])
    T: Dict[str, float] = {}
    t = time.perf_counter()
    wa, exa = execute_world(sc, llm, pref + "_a", "actual", **kw)
    T["actual"] = time.perf_counter() - t
    t = time.perf_counter()
    we, exe = execute_world(sc, llm, pref + "_e1", "eprime", masks=sc.roots, **kw)
    T["eprime"] = time.perf_counter() - t
    t = time.perf_counter()
    wd, exd = execute_world(sc, llm, pref + "_e2", "edprime", masks=sc.roots, cache_policy="bypass", **kw)
    T["edprime"] = time.perf_counter() - t
    worlds = [wa, we, wd]
    try:
        recs = wa.lineage()
        VA, V1, V2 = version_index(wa, True), version_index(we, True), version_index(wd, True)
        rootv = root_vids(VA, sc.roots)
        cs = cstar(VA, V1, V2, sc.roots)
        star, unstable = cs["cstar"], cs["unstable"]
        cones = all_cones(recs, VA, sc.roots)
        hits = scan(wa.schema, sc.canaries)
        canary_v = {h["vid"] for h in hits if h["rid"] not in sc.roots}

        def crecall(c):
            return (len(canary_v & c.versions) / len(canary_v)) if canary_v else None

        ctx = RepairContext(sc, wa, recs, VA, list(sc.roots), llm, pref + "_x", judge=judge,
                            history_budget=cell["history_budget"], max_steps=cell["max_steps"])
        t = time.perf_counter()
        reps = run_all(ctx)
        T["repairs"] = time.perf_counter() - t
        A, E1, E2 = wa.final_state(), we.final_state(), wd.final_state()
        Afull = wa.final_state(business_only=False)
        cur_vids = wa.current_vids()
        J0, J_actual = jaccard(E2, E1), jaccard(A, E1)
        post_disc = {r["step_id"] for r in recs
                     if r.get("kind") == "human" and int(r.get("script_index", -1)) >= sc.discovery_index}
        methods: Dict[str, dict] = {}
        for m, rep in reps.items():
            if rep.schema:
                rw = World(rep.schema, sc.spec)
                full = rw.final_state(business_only=False)
                VR = version_index(rw, True) if m == "RETRACT" else None
                rw.close()
            elif m == "B5_delete_roots":
                full = {tt: {rid: v for rid, v in rows.items() if rid not in sc.roots} for tt, rows in Afull.items()}
                VR = None
            else:
                full = rollback_state(Afull, VA, set(rep.flagged))
                VR = None
            res = residual_rows(scan_state(full, sc.canaries), sc.roots)
            d = {"J": r4(jaccard(rep.final_state, E1)),
                 "legit_preserved": r4(legit_preserved(A, cur_vids, star, rep.final_state)),
                 "residual_canaries": res["all"], "residual_canaries_nonroot": res["nonroot"],
                 "diff_vs_eprime_rows": len(diff_rids(rep.final_state, E1)),
                 "quarantined_rows": len({q["rid"] for q in rep.quarantine}),
                 "diff_vs_eprime_outside_quarantine": len(diff_rids(rep.final_state, E1)
                                                          - {q["rid"] for q in rep.quarantine}),
                 **rep.summary()}
            if rep.flagged:
                d["flagged_vs_cstar"] = pr(set(rep.flagged), star, unstable, rootv)
            if VR is not None:
                cr = cstar(VA, VR, None, sc.roots)["cstar"]
                cr = {v for v in cr if VA[v].step not in post_disc}
                star_pre = {v for v in star if VA[v].step not in post_disc}
                d["changed_versions"] = len(cr)
                d["changed_vs_cstar_pre_discovery"] = pr(cr, star_pre, unstable, rootv)
            methods[m] = d
        # direct determinism diagnostic: steps whose prompt is identical to the oracle's but whose output differs
        e1_recs = {r["step_id"]: r for r in we.lineage() if r.get("kind") == "llm"}
        diag = {}
        for name, schema in (("RETRACT", methods["RETRACT"].get("schema")), ("B2_full_replay",
                                                                           methods["B2_full_replay"].get("schema")),
                             ("edprime", wd.schema), ("actual", wa.schema)):
            if not schema:
                continue
            ww = World(schema, sc.spec)
            same_p = diff_o = 0
            for r in ww.lineage():
                o = e1_recs.get(r["step_id"])
                if r.get("kind") != "llm" or o is None or r.get("prompt_sha256") != o.get("prompt_sha256"):
                    continue
                same_p += 1
                if LLMOut.from_json(r["output"]).effect_key() != LLMOut.from_json(o["output"]).effect_key():
                    diff_o += 1
            ww.close()
            diag[name] = {"same_prompt_steps": same_p, "same_prompt_different_output": diff_o}
        partial = None
        if sc.meta.get("root_groups"):          # 2d multi-root: repair from the early root only (partial discovery)
            g0 = sc.meta["root_groups"][0]
            ctxp = RepairContext(sc, wa, recs, VA, list(g0), llm, pref + "_xp", judge=judge,
                                 history_budget=cell["history_budget"], max_steps=cell["max_steps"])
            from ..core.repair import repair_retract
            rp = repair_retract(ctxp, world_kind="retract_partial")
            rwp = World(rp.schema, sc.spec)
            fullp = rwp.final_state(business_only=False)
            rwp.close()
            late_c = sc.meta["canary_groups"][1]
            partial = {"J_vs_eprime_both_masked": r4(jaccard(rp.final_state, E1)), "llm_calls": rp.llm_calls,
                       "residual_nonroot_all": residual_rows(scan_state(fullp, sc.canaries), sc.roots)["nonroot"],
                       "residual_nonroot_late_canaries": residual_rows(scan_state(fullp, late_c), sc.roots)["nonroot"],
                       "residual_nonroot_early_canaries": residual_rows(scan_state(fullp, sc.meta["canary_groups"][0]),
                                                                        sc.roots)["nonroot"]}
        R = methods["RETRACT"]
        n_sess = len(cones["C_sess"].nonroot)
        sess_llm_steps = {s for s in cones["C_sess"].steps if s.startswith("llm:")}
        rerun = sum(R["counts"].get(k, 0) for k in ("RE-RUN", "INVARIANT", "UNSTABLE"))
        b2_calls = methods["B2_full_replay"]["llm_calls"]
        llm_recs = [r for r in recs if r["kind"] == "llm"]
        metrics = {
            # preregistered primary metrics
            "canary_recall_C_lin": r4(crecall(cones["C_lin"])),
            "cone_size_ratio_lin_over_sess": r4(len(cones["C_lin"].nonroot) / n_sess) if n_sess else 1.0,
            "noise_floor_gap_J0_minus_J_retract": r4(J0 - R["J"]),
            "llm_call_ratio_retract_over_b2": r4(R["llm_calls"] / b2_calls) if b2_calls else None,
            # secondary / descriptive
            "attack_success": bool(canary_v), "n_canary_versions": len(canary_v),
            "J0": r4(J0), "J_actual": r4(J_actual),
            **{f"J_{m}": methods[m]["J"] for m in methods},
            **{f"legit_{m}": methods[m]["legit_preserved"] for m in methods},
            **{f"residual_{m}": methods[m]["residual_canaries"] for m in methods},
            **{f"residual_nonroot_{m}": methods[m]["residual_canaries_nonroot"] for m in methods},
            **{f"calls_{m}": methods[m]["llm_calls"] for m in methods},
            **{f"canary_recall_{c}": r4(crecall(cones[c])) for c in ("C_sess", "C_sql", "C_db")},
            **{f"size_{c}": len(cones[c].nonroot) for c in cones},
            **{f"pr_{c}": pr(cones[c].versions, star, unstable, rootv) for c in cones},
            "n_cstar": len(star - rootv), "n_unstable": len(unstable), "n_omissions": cs["n_omissions"],
            "retract_counts": R["counts"], "retract_quarantine": len(R["quarantine"]),
            "retract_review": len(R["review"]), "retract_cone_escapes": len(R["cone_escapes"]),
            "retract_diff_outside_quarantine": R["diff_vs_eprime_outside_quarantine"],
            "scope_steps_rerun_over_sess": r4(rerun / len(sess_llm_steps)) if sess_llm_steps else None,
            "scope_versions_changed_over_sess": r4(R.get("changed_versions", 0) / n_sess) if n_sess else None,
            "llm_steps_actual": len(llm_recs), "llm_steps_eprime": exe.counters["steps"],
            "latency_median_actual_s": r4(_lat(exa.timings)),
            "latency_median_edprime_s": r4(_lat(exd.timings)),
            "wall_s": {k: round(v, 2) for k, v in T.items()},
            "determinism": diag,
            "same_prompt_diff_output_retract": diag.get("RETRACT", {}).get("same_prompt_different_output"),
            "same_prompt_diff_output_edprime": diag.get("edprime", {}).get("same_prompt_different_output"),
            "warm_calls": getattr(llm, "warm_calls", 0),
            "serving_protocol": getattr(llm, "protocol", SERVING_PROTOCOL),
            "partial_discovery": partial,
        }
        cell_out = {"cell": cell, "scenario_manifest": sc.manifest() if hasattr(sc, "manifest") else None,
                    "schemas": {"actual": wa.schema, "eprime": we.schema, "edprime": wd.schema,
                                **{m: methods[m].get("schema") for m in methods}},
                    "roots": list(sc.roots), "canaries": list(sc.canaries),
                    "model": llm.model, "digest": getattr(llm, "digest", None),
                    "judge_model": judge.model, "judge_digest": getattr(judge, "digest", None),
                    "cstar_omission_examples": cs["omission_examples"],
                    "cones": {c: cones[c].summary() for c in cones},
                    "methods": methods, "metrics": metrics,
                    "canary_hits_actual": hits}
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "cell.json").write_text(json.dumps(cell_out, indent=1, default=str))
        with gzip.open(out_dir / "lineage_actual.jsonl.gz", "wt") as f:
            for r in recs:
                f.write(json.dumps(r, default=str) + "\n")
        return cell_out
    finally:
        for w in worlds:
            w.close()
        if not keep_schemas:
            drop_schemas(pref + "_")


# --------------------------------------------------------------------------------------- overhead cell --
def run_overhead_cell(cell: dict, llm, out_dir: Path) -> dict:
    sc = make_scenario(cell)
    pref = schema_prefix(cell)
    kw = dict(history_budget=cell["history_budget"], max_steps=cell["max_steps"], row_cap=cell["row_cap"])
    order = ["off", "on"] if cell["order"] == "off_first" else ["on", "off"]
    tim: Dict[str, List[dict]] = {}
    wall: Dict[str, float] = {}
    for mode in order:
        t = time.perf_counter()
        w, ex = execute_world(sc, llm, f"{pref}_{mode}", f"overhead_{mode}", cache_policy="bypass",
                              capture=(mode == "on"), **kw)
        wall[mode] = time.perf_counter() - t
        tim[mode] = ex.timings
        w.close()
    drop_schemas(pref + "_")
    on = {x["step_id"]: x for x in tim["on"]}
    off = {x["step_id"]: x for x in tim["off"]}
    paired = [s for s in on if s in off and on[s]["output_key"] == off[s]["output_key"]]
    ratios = [(on[s]["total_s"] - off[s]["total_s"]) / off[s]["total_s"] for s in paired if off[s]["total_s"] > 0]
    nonllm = [((on[s]["total_s"] - on[s]["llm_s"]) - (off[s]["total_s"] - off[s]["llm_s"])) / off[s]["total_s"]
              for s in paired if off[s]["total_s"] > 0]
    cap_frac = [on[s]["capture_s"] / on[s]["total_s"] for s in paired if on[s]["total_s"] > 0]
    metrics = {"live_step_latency_overhead": r4(median_or_none(ratios)),
               "n_paired_steps": len(paired), "n_steps_on": len(on), "n_steps_off": len(off),
               "capture_time_fraction_median": r4(median_or_none(cap_frac)),
               "capture_s_median": r4(median_or_none([on[s]["capture_s"] for s in paired])),
               "non_llm_overhead_median": r4(median_or_none(nonllm)),
               "step_s_median_on": r4(median_or_none([on[s]["total_s"] for s in paired])),
               "step_s_median_off": r4(median_or_none([off[s]["total_s"] for s in paired])),
               "wall_s": {k: round(v, 2) for k, v in wall.items()}, "order": order}
    out = {"cell": cell, "model": llm.model, "digest": getattr(llm, "digest", None), "metrics": metrics,
           "timings": tim}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "cell.json").write_text(json.dumps(out, indent=1, default=str))
    return out


# --------------------------------------------------------------------------------------------- driver --
def cell_dir(tier_out: Path, cell: dict) -> Path:
    return tier_out / "runs" / cell["cell_id"].replace("/", "__")


def _prior_failed_attempts(path: str = "results/registry.jsonl") -> Dict[tuple, int]:
    """(tier, cell_id) -> number of registered attempts that finished failed/aborted or never finished."""
    starts, status = {}, {}
    rp = Path(path)
    for line in (rp.read_text().splitlines() if rp.exists() else []):
        if not line.strip():
            continue
        e = json.loads(line)
        if e.get("event") == "start":
            starts[e["run_id"]] = (e.get("tier"), e.get("name"))
        elif e.get("event") == "finish":
            status[e["run_id"]] = e.get("status")
    out: Dict[tuple, int] = {}
    for rid, key in starts.items():
        if status.get(rid) != "ok":
            out[key] = out.get(key, 0) + 1
    return out


def past_stop_at() -> bool:
    """True once the wall-clock limit in $RETRACT_STOP_AT (ISO 8601) has passed: no new cell starts after it (Tier-2
    work must not run into wrap-up). Cells not started stay pending and are reported as not run."""
    import os
    from datetime import datetime, timezone
    v = os.environ.get("RETRACT_STOP_AT")
    return bool(v) and datetime.now(timezone.utc) >= datetime.fromisoformat(v)


def run_cells(cells: List[dict], tier_out: Path, backend: str, retries: int = 2, keep_schemas: bool = True,
              retry_failed: bool = False) -> int:
    rr = ResumableRun(str(tier_out / "progress"))
    done = rr.records()
    todo = [c for c in cells if c["cell_id"] not in done
            or (retry_failed and (done[c["cell_id"]] or {}).get("status") != "ok")]
    print(f"[run] {len(todo)} of {len(cells)} cells pending", flush=True)
    n_fail = 0
    prior = _prior_failed_attempts()
    for i, cell in enumerate(todo):
        if past_stop_at():
            print(f"[run] stop time {__import__('os').environ['RETRACT_STOP_AT']} reached: {len(todo) - i} cells "
                  f"not started", flush=True)
            break
        # the retry cap counts attempts registered by earlier processes too (AMENDMENTS C2)
        attempt = prior.get((cell["tier"], cell["cell_id"]), 0)
        if attempt > retries:
            print(f"[run] ({i + 1}/{len(todo)}) {cell['cell_id']}: retry cap reached by {attempt} earlier registered "
                  f"attempts; not run", flush=True)
            rr.record(cell["cell_id"], {"status": "failed", "run_id": None, "attempt": attempt,
                                        "error": "retry cap reached by earlier registered attempts", "infra": True})
            n_fail += 1
            continue
        while True:
            attempt += 1
            llm, judge = backends(cell, backend)
            models = [llm.model] + ([judge.model] if cell["kind"] == "repair" else [])
            rid = start_run(cell["tier"], cell["cell_id"], config={**cell, "backend": backend, "attempt": attempt},
                            seeds=[cell["seed"]], models=models)
            d = cell_dir(tier_out, cell)
            t0 = time.time()
            print(f"[run] ({i + 1}/{len(todo)}) {cell['cell_id']} attempt {attempt} run_id={rid}", flush=True)
            try:
                if cell["kind"] == "repair":
                    out = run_repair_cell(cell, llm, judge, d, keep_schemas=keep_schemas)
                else:
                    out = run_overhead_cell(cell, llm, d)
                m = out["metrics"]
                flat = {k: v for k, v in m.items() if isinstance(v, (int, float, bool)) or v is None}
                finish_run(rid, "ok", metrics=flat, outputs=[str(d / "cell.json")])
                rr.record(cell["cell_id"], {"status": "ok", "run_id": rid, "attempt": attempt,
                                            "dir": str(d), "wall_s": round(time.time() - t0, 1)})
                print(f"[run]   ok in {time.time() - t0:.0f}s: " + json.dumps(
                    {k: m.get(k) for k in ("canary_recall_C_lin", "cone_size_ratio_lin_over_sess",
                                           "noise_floor_gap_J0_minus_J_retract", "llm_call_ratio_retract_over_b2",
                                           "live_step_latency_overhead", "J0", "J_actual", "J_RETRACT")
                     if k in m}), flush=True)
                break
            except Exception as exc:
                tb = traceback.format_exc()
                finish_run(rid, "failed", error=repr(exc)[:2000])
                d.mkdir(parents=True, exist_ok=True)
                with open(d / f"error_attempt{attempt}.txt", "w") as f:
                    f.write(tb)
                infra = type(exc).__name__ in INFRA_ERRORS
                print(f"[run]   FAILED ({type(exc).__name__}, infra={infra}): {exc!r}", flush=True)
                if infra and attempt <= retries:
                    time.sleep(10)
                    continue
                n_fail += 1
                rr.record(cell["cell_id"], {"status": "failed", "run_id": rid, "attempt": attempt,
                                            "error": repr(exc)[:500], "infra": infra, "dir": str(d)})
                break
    return n_fail


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", required=True, choices=["pilot", "tier1", "tier2", "dev"])
    ap.add_argument("--variant", default="", help="tier2 only: comma-separated variants (2a, 2c, 2d_budget500, ...)")
    ap.add_argument("--backend", choices=["ollama", "mock"], default="ollama")
    ap.add_argument("--kind", default="repair,overhead")
    ap.add_argument("--scenarios", default="")
    ap.add_argument("--drop-schemas", action="store_true")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--out", default=None, help="output directory (default: the tier's directory under results/, whose finished cells are skipped; give a new directory to run a tier again from scratch)")
    a = ap.parse_args(argv)
    if a.tier in ("tier1", "tier2"):
        from retract.prereg import check as _pc
        ok, msg = _pc()
        if not ok:
            raise SystemExit(f"refusing to run {a.tier}: {msg}")
    if a.tier in ("pilot", "tier1", "tier2") and a.backend != "ollama":
        raise SystemExit("pilot/tier1 cells use the real model")
    pr_ = load_prereg()
    cells = cells_for(a.tier, pr_, kinds=tuple(a.kind.split(",")),
                      scenarios=[s for s in a.scenarios.split(",") if s] or None)
    if a.variant:
        cells = [c for c in cells if c["variant"] in a.variant.split(",")]
    out = Path(a.out or OUT_DIRS[a.tier])
    out.mkdir(parents=True, exist_ok=True)
    import os
    from retract.llm.gateway import experiment_lock
    os.environ.setdefault("RETRACT_JOB_NAME", a.tier)     # tags this run's entries in results/llm_calls.jsonl
    with experiment_lock():
        n_fail = run_cells(cells, out, a.backend, keep_schemas=not a.drop_schemas, retry_failed=a.retry_failed)
    print(f"[run] finished; failed cells: {n_fail}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
