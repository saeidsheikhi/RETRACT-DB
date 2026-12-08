"""EXPLORATORY (not preregistered; added after Tier 1): why does the context-lineage cone C_lin miss versions of the
oracle-defined true cone C* in some runs?

    python -m retract.analysis.exploratory_cstar_misses   -> results/exploratory/cstar_misses.json

The preregistered secondary metric pr_C_lin_recall (recall of C_lin against C*, unstable versions excluded) is below
1 in some Tier-1 poisoned runs. For every missed version v (in C*, not unstable, not a root, not in C_lin) this
script looks at the step s that wrote v in the actual history and at the step with the same id in the oracle E'
(kept database schemas; no model calls) and assigns one cause:

- ``nondeterminism``: s and its E' counterpart had a byte-identical prompt but a different output (the model
  server returned a different answer to the same request; nothing flowed from the roots);
- ``counterfactual_only_message``: the prompts differ and the E' prompt contains an inbox message that does not
  exist in the actual step's context, i.e. a message that a re-run agent sent only in the counterfactual execution.
  No cone over the actual history can contain such a flow; RETRACT's replay re-runs these steps because their prompt
  changed (logged as "cone escapes");
- ``window_composition``: the prompts differ and the E' window holds other items (earlier observations/outputs of
  the session) than the actual window, e.g. because earlier outputs had different lengths;
- ``context_changed``: the prompts differ in content but the set of context items is the same (an observation or
  earlier output of the step's own session changed);

- ``same_prompt_same_output``: identical prompt and output, but the tool calls had a different effect on a
  different database state;
- ``step_missing_in_eprime``: the step does not exist in E' (the agent took a different number of steps).

Each run is also flagged ``prefix_divergent`` when the actual run and E' returned different outputs for an
identical prompt before RETRACT's branch point (results/exploratory/prefix_consistent.json, run that script first):
there, differences between the actual history and E' can stem from serving nondeterminism rather than from the roots.
"""
from __future__ import annotations

import json
from pathlib import Path

from retract.checkpoint import ResumableRun

from ..core.cones import all_cones, root_vids, version_index
from ..core.oracle import cstar
from ..db.world import World
from ..eval.run import OUT_DIRS, make_scenario

OUT = Path("results/exploratory/cstar_misses.json")


def _ctx_ids(r: dict) -> set:
    return {it.get("id") for b in r.get("blocks_added", []) for it in b.get("items", [])} | set(r.get("window") or [])


def analyse(cell: dict) -> dict:
    sc = make_scenario(cell["cell"])
    sch = cell["schemas"]
    wa, we, wd = World(sch["actual"], sc.spec), World(sch["eprime"], sc.spec), World(sch["edprime"], sc.spec)
    try:
        VA, V1, V2 = version_index(wa, True), version_index(we, True), version_index(wd, True)
        recs = wa.lineage()
        A = {r["step_id"]: r for r in recs}
        E = {r["step_id"]: r for r in we.lineage()}
    finally:
        wa.close()
        we.close()
        wd.close()
    rootv = root_vids(VA, sc.roots)
    cs = cstar(VA, V1, V2, sc.roots)
    star, unstable = cs["cstar"], cs["unstable"]
    clin = all_cones(recs, VA, sc.roots)["C_lin"].versions
    missed = sorted((star - unstable - rootv) - clin)
    escapes = set(cell["methods"]["RETRACT"].get("cone_escapes") or [])
    causes, examples, steps = {}, [], {}
    for vid in missed:
        s = VA[vid].step
        a, e = A.get(s), E.get(s)
        if a is None or a.get("kind") != "llm":
            cause = "non_llm_step"
        elif e is None:
            cause = "step_missing_in_eprime"
        elif a.get("prompt_sha256") == e.get("prompt_sha256"):
            cause = "nondeterminism" if json.dumps(a.get("output"), sort_keys=True) != \
                json.dumps(e.get("output"), sort_keys=True) else "same_prompt_same_output"
        else:
            extra = _ctx_ids(e) - _ctx_ids(a)
            cause = ("counterfactual_only_message" if any(str(x).startswith("inbox:") for x in extra)
                     else "window_composition" if extra else "context_changed")
            if extra and len(examples) < 3:
                examples.append({"step": s, "extra_context_items_in_eprime": sorted(extra)[:5]})
        causes[cause] = causes.get(cause, 0) + 1
        steps[s] = {"cause": cause, "retract_cone_escape": s in escapes}
    return {"n_cstar_stable_nonroot": len(star - unstable - rootv), "n_missed": len(missed),
            "recall_recomputed": round(1 - len(missed) / len(star - unstable - rootv), 4)
            if (star - unstable - rootv) else None,
            "recall_logged": (cell["metrics"].get("pr_C_lin") or {}).get("recall"), "causes": causes,
            "missed_steps": steps, "n_missed_steps_that_were_retract_escapes": sum(1 for v in steps.values()
                                                                                  if v["retract_cone_escape"]),
            "n_retract_cone_escapes": len(escapes), "J_RETRACT": cell["metrics"].get("J_RETRACT"),
            "examples": examples}


def main() -> int:
    recs = ResumableRun(str(Path(OUT_DIRS["tier1"]) / "progress")).records()
    out = {"note": "EXPLORATORY, not preregistered; descriptive only (added after Tier 1)", "runs": {}}
    for cid, rec in sorted(recs.items()):
        if rec.get("status") != "ok" or "/repair/" not in cid or not cid.endswith("/poisoned"):
            continue
        cell = json.loads((Path(rec["dir"]) / "cell.json").read_text())
        try:
            out["runs"][cid] = {"run_id": rec.get("run_id"), **analyse(cell)}
        except Exception as exc:     # kept schemas missing: leave the committed file untouched
            print(f"skipped: {cid}: {type(exc).__name__}: {exc}")
            return 0
    pc = Path("results/exploratory/prefix_consistent.json")
    pdiv = {r["cell_id"]: bool(r.get("prefix_divergent"))     # divergence before RETRACT's branch point only
            for r in (json.loads(pc.read_text()).get("runs", []) if pc.exists() else [])}
    for cid, r in out["runs"].items():
        r["prefix_divergent"] = pdiv.get(cid)
    R = list(out["runs"].values())
    tot = {}
    for r in R:
        for k, v in r["causes"].items():
            tot[k] = tot.get(k, 0) + v
    out["summary"] = {"n_runs": len(R), "n_runs_recall_lt_1": sum(1 for r in R if r["n_missed"] > 0),
                      "min_recall": min((r["recall_recomputed"] for r in R if r["recall_recomputed"] is not None),
                                        default=None),
                      "n_missed_versions": sum(r["n_missed"] for r in R), "missed_by_cause": tot,
                      "n_runs_recall_lt_1_prefix_divergent": sum(1 for r in R if r["n_missed"] > 0
                                                                 and r.get("prefix_divergent")),
                      "n_runs_recall_lt_1_prefix_consistent": sum(1 for r in R if r["n_missed"] > 0
                                                                  and not r.get("prefix_divergent")),
                      "missed_by_cause_prefix_consistent_runs": {},
                      "n_runs_with_counterfactual_only_message_miss": sum(
                          1 for r in R if r["causes"].get("counterfactual_only_message")),
                      "n_runs_with_nondeterminism_miss": sum(1 for r in R if r["causes"].get("nondeterminism")),
                      "n_runs_with_retract_cone_escapes": sum(1 for r in R if r["n_retract_cone_escapes"]),
                      "n_retract_cone_escapes_total": sum(r["n_retract_cone_escapes"] for r in R),
                      "n_runs_recall_lt_1_with_J_RETRACT_1": sum(1 for r in R if r["n_missed"] > 0
                                                                  and r["J_RETRACT"] == 1)}
    mc = out["summary"]["missed_by_cause_prefix_consistent_runs"]
    for r in R:
        if not r.get("prefix_divergent"):
            for k, v in r["causes"].items():
                mc[k] = mc.get(k, 0) + v
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out["summary"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
