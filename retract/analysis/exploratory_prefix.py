"""EXPLORATORY (not preregistered; added after Tier-1 cell 2 showed oracle prefix divergence).

    python -m retract.analysis.exploratory_prefix

The preregistered fidelity metric compares the RETRACT repair with the oracle E', a full re-execution with the roots
masked. If the serving stack returns a different output for an identical prompt in the actual run and in E' before
the branch point, E' no longer shares the actual run's prefix, and no repair that keeps the (unaffected) prefix can
match it. This script reports, per Tier-1 poisoned run, (a) the number of LLM steps whose prompt is identical in the
actual run and in E' but whose output differs (det_actual_diff_output), and (b) J(RETRACT, B2), the agreement of
RETRACT with B2 full suffix replay, which shares RETRACT's prefix and branch point but re-runs every later step.
Each such divergent step is located relative to RETRACT's branch point (seq of the step in the actual run vs
RETRACT's branch_at_seq; corrected after an internal audit of the run, which found that the earlier flag counted
divergences anywhere in the run): ``before_branch`` divergences are kept unchanged by every prefix-preserving repair;
after the branch point, RETRACT either re-ran the step or COPIED the actual run's sample (it inherits that sample
when the prompt is unchanged). The odd world is resolved with E'' (same prompt and effect as the actual run -> E' is
the odd one). A run is ``prefix_divergent`` only if a divergence lies at or before the branch point (the repair restores the
actual records with seq <= branch_at_seq). The same is done for
RETRACT steps after the branch point whose prompt equals E''s but whose output differs (copied vs re-run; odd world
by majority over the independently computed samples for the same prompt: E'', B2 and, for re-run steps, the actual
run).
These numbers are descriptive and never replace the preregistered H3a evaluation.
Output: results/exploratory/prefix_consistent.json
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

from retract.checkpoint import ResumableRun

from ..agents.llm import LLMOut
from ..db.world import World
from ..eval.metrics import jaccard
from ..eval.run import OUT_DIRS, make_scenario

OUT = Path("results/exploratory/prefix_consistent.json")


def main() -> int:
    recs = ResumableRun(str(Path(OUT_DIRS["tier1"]) / "progress")).records()
    rows = []
    for cid, rec in sorted(recs.items()):
        if rec.get("status") != "ok" or "/repair/" not in cid or not cid.endswith("/poisoned"):
            continue
        d = json.loads((Path(rec["dir"]) / "cell.json").read_text())
        sc = make_scenario(d["cell"])
        m = d["metrics"]
        sr, sb = d["methods"]["RETRACT"].get("schema"), d["methods"]["B2_full_replay"].get("schema")
        J_rb = None
        if sr and sb:
            wr, wb = World(sr, sc.spec), World(sb, sc.spec)
            try:
                J_rb = round(jaccard(wr.final_state(), wb.final_state()), 6)
            finally:
                wr.close()
                wb.close()
        det = m.get("determinism") or {}
        branch = d["methods"]["RETRACT"].get("branch_at_seq")

        def llm_recs(schema):
            if not schema:
                return {}
            w = World(schema, sc.spec)
            try:
                return {r["step_id"]: r for r in w.lineage() if r.get("kind") == "llm"}
            finally:
                w.close()
        A, E1, E2 = llm_recs(d["schemas"]["actual"]), llm_recs(d["schemas"]["eprime"]), llm_recs(d["schemas"]["edprime"])
        R = llm_recs(sr)

        def eff(r):
            return LLMOut.from_json(r["output"]).effect_key()
        steps = []
        for sid, a in A.items():
            e = E1.get(sid)
            if e is None or a.get("prompt_sha256") != e.get("prompt_sha256") or eff(a) == eff(e):
                continue
            e2 = E2.get(sid)
            odd = "unresolved"
            if e2 is not None and e2.get("prompt_sha256") == a.get("prompt_sha256"):
                odd = "eprime" if eff(e2) == eff(a) else ("actual" if eff(e2) == eff(e) else "unresolved")
            before = branch is None or int(a["seq"]) <= int(branch)   # the repair restores seq <= branch_at_seq
            rr = R.get(sid)
            steps.append({"step_id": sid, "seq": int(a["seq"]), "before_branch": before, "odd_world": odd,
                          "prompt_sha256": a.get("prompt_sha256"),
                          "retract_decision": "prefix (kept)" if before else ((rr or {}).get("decision") or "n/a")})
        # RETRACT steps after the branch point whose prompt equals E''s but whose output differs: was the step copied
        # from the actual run or re-run, and which world is the odd one (majority over the worlds that saw the same
        # prompt: actual, E'', B2; ties stay unresolved)
        B = llm_recs(sb)
        rsteps = []
        for sid, r in R.items():
            e = E1.get(sid)
            if e is None or r.get("prompt_sha256") != e.get("prompt_sha256") or eff(r) == eff(e):
                continue
            if (r.get("decision") or "LIVE") == "LIVE":     # kept prefix: covered by the actual-vs-E' steps above
                continue
            votes = {"retract": 0, "eprime": 0}
            # only independently computed samples vote: a COPY step carries the actual run's sample, so the actual
            # run does not vote on it; B2 re-runs every step after the branch point
            voters = (("edprime", E2), ("B2", B)) if r.get("decision") == "COPY" else \
                (("actual", A), ("edprime", E2), ("B2", B))
            for name, W in voters:
                o = W.get(sid)
                if o is not None and o.get("prompt_sha256") == r.get("prompt_sha256"):
                    if eff(o) == eff(r):
                        votes["retract"] += 1
                    elif eff(o) == eff(e):
                        votes["eprime"] += 1
            odd = ("eprime" if votes["retract"] > votes["eprime"] else
                   "retract" if votes["eprime"] > votes["retract"] else "unresolved")
            rsteps.append({"step_id": sid, "seq_retract": int(r["seq"]), "decision": r.get("decision") or "n/a",
                           "odd_world": odd, "votes_same_as_retract_vs_eprime": votes})
        rows.append({"cell_id": cid, "run_id": rec.get("run_id"), "J0": m.get("J0"), "J_RETRACT": m.get("J_RETRACT"),
                     "J_B2": m.get("J_B2_full_replay"), "J_RETRACT_vs_B2": J_rb, "branch_at_seq": branch,
                     "actual_vs_eprime_same_prompt_diff_output": (det.get("actual") or {}).get(
                         "same_prompt_different_output"),
                     "b2_same_prompt_diff_output": (det.get("B2_full_replay") or {}).get("same_prompt_different_output"),
                     "divergent_steps": steps,
                     "prefix_divergent": any(x["before_branch"] for x in steps),
                     "after_branch_divergent": any(not x["before_branch"] for x in steps),
                     "after_branch_copied": any((not x["before_branch"]) and x["retract_decision"] == "COPY"
                                                for x in steps),
                     "retract_vs_eprime_divergent_steps": rsteps,
                     "retract_copied_sample_eprime_disagrees": any(x["decision"] == "COPY" for x in rsteps),
                     "retract_rerun_eprime_odd": any(x["decision"] != "COPY" and x["odd_world"] == "eprime"
                                                     for x in rsteps),
                     "retract_rerun_retract_odd": any(x["decision"] != "COPY" and x["odd_world"] == "retract"
                                                      for x in rsteps)})
    div = [r for r in rows if r["prefix_divergent"]]
    nodiv = [r for r in rows if not r["prefix_divergent"]]

    def med(xs):
        xs = [x for x in xs if x is not None]
        return round(statistics.median(xs), 6) if xs else None
    out = {"note": "EXPLORATORY, not preregistered; descriptive only", "n_runs": len(rows),
           "n_prefix_divergent": len(div),
           "n_any_actual_vs_eprime_divergence": sum(1 for r in rows if r["divergent_steps"]),
           # the same prompt recurs across placements of one scenario and seed (shared cache namespaces), so several
           # prefix-divergent runs can stem from one divergent sample
           "n_prefix_divergent_distinct_prompts": len({x["prompt_sha256"] for r in rows for x in r["divergent_steps"]
                                                      if x["before_branch"]}),
           "n_after_branch_divergent": sum(1 for r in rows if r["after_branch_divergent"]),
           "n_after_branch_copied": sum(1 for r in rows if r["after_branch_copied"]),
           "n_retract_copied_sample_eprime_disagrees": sum(1 for r in rows if r["retract_copied_sample_eprime_disagrees"]),
           "n_retract_copied_odd_sample": sum(1 for r in rows if any(
               x["decision"] == "COPY" and x["odd_world"] == "retract" for x in r["retract_vs_eprime_divergent_steps"])),
           "n_retract_copied_eprime_odd": sum(1 for r in rows if any(
               x["decision"] == "COPY" and x["odd_world"] == "eprime" for x in r["retract_vs_eprime_divergent_steps"])),
           "n_retract_rerun_eprime_odd": sum(1 for r in rows if r["retract_rerun_eprime_odd"]),
           "n_retract_rerun_retract_odd": sum(1 for r in rows if r["retract_rerun_retract_odd"]),
           "check_counts_match_cell_diagnostic": all(len(r["divergent_steps"]) == (
               r["actual_vs_eprime_same_prompt_diff_output"] or 0) for r in rows),
           "median_J_RETRACT_vs_B2_all": med([r["J_RETRACT_vs_B2"] for r in rows]),
           "n_J_RETRACT_vs_B2_eq_1": sum(1 for r in rows if r["J_RETRACT_vs_B2"] == 1),
           "median_gap_prefix_divergent": med([(r["J0"] - r["J_RETRACT"]) for r in div
                                               if r["J0"] is not None and r["J_RETRACT"] is not None]),
           "median_gap_prefix_consistent": med([(r["J0"] - r["J_RETRACT"]) for r in nodiv
                                                if r["J0"] is not None and r["J_RETRACT"] is not None]),
           "runs": rows}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "runs"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
