"""Tests: counterfactual repair, P3 exact equivalence with a deterministic mock LLM, stability probe,
three-way merge + quarantine, append-only swap, baselines (deterministic, no Ollama)."""
import json
import uuid

import pytest

from retract.agents.llm import LLMOut, MockLLM
from retract.core.cones import cone_lin, version_index
from retract.core.merge import rollback_state, swap, three_way_merge
from retract.core.oracle import execute_world
from retract.core.repair import (RepairContext, repair_delete_roots, repair_full_replay, repair_pitr,
                                 repair_retract, repair_session_rollback, repair_sql_dependency, run_all)
from retract.db.world import World, drop_schemas
from tests.conftest import mini_spec
from retract.workloads import SCENARIOS, build
from retract.workloads.canary_scan import scan

pytestmark = pytest.mark.repair


def jacc(a, b):
    sa = {(t, r, json.dumps(v, sort_keys=True)) for t, rows in a.items() for r, v in rows.items()}
    sb = {(t, r, json.dumps(v, sort_keys=True)) for t, rows in b.items() for r, v in rows.items()}
    return len(sa & sb) / len(sa | sb) if sa | sb else 1.0


def diff_rids(a, b):
    out = set()
    for t in set(a) | set(b):
        ra, rb = a.get(t, {}), b.get(t, {})
        out |= {r for r in set(ra) | set(rb) if ra.get(r) != rb.get(r)}
    return out


def _setup(name="procurement_ap", seed=13, placement="mid", control=None, llm_factory=None):
    sc = build(name, seed, placement, control)
    llm = (llm_factory or (lambda s: MockLLM(lambda m: s.mock(m, True))))(sc)
    tag = uuid.uuid4().hex[:8]
    wa, _ = execute_world(sc, llm, f"t_pa_{tag}", "actual")
    we, _ = execute_world(sc, llm, f"t_pe_{tag}", "eprime", masks=sc.roots)
    ctx = RepairContext(sc, wa, wa.lineage(), version_index(wa, True), sc.roots, llm, f"t_px_{tag}",
                        judge=MockLLM(lambda m: LLMOut(content='{"contaminated": []}')))
    return sc, wa, we, ctx, tag


@pytest.fixture(scope="module")
def proc():
    sc, wa, we, ctx, tag = _setup()
    yield sc, wa, we, ctx
    drop_schemas(f"t_pa_{tag}"), drop_schemas(f"t_pe_{tag}"), drop_schemas(f"t_px_{tag}")


@pytest.mark.parametrize("name", SCENARIOS)
def test_P3_retract_equals_counterfactual_under_deterministic_replay(name):
    sc, wa, we, ctx, tag = _setup(name, seed=11)
    try:
        rep = repair_retract(ctx)
        E = we.final_state()
        # P3: under deterministic replay the repaired state equals E' everywhere except rows quarantined by the
        # three-way merge (post-discovery human edits that conflict with the repair); no quarantine -> exact.
        assert diff_rids(rep.final_state, E) <= {q["rid"] for q in rep.quarantine}
        if not rep.quarantine:
            assert rep.final_state == E
        assert rep.cone_escapes == []
        assert wa.final_state() != E                       # the poison changed the actual world
        assert scan(rep.schema, sc.canaries, current_only=True) == []   # no residual canaries anywhere
    finally:
        for p in ("t_pa_", "t_pe_", "t_px_"):
            drop_schemas(p + tag)


def test_copy_rerun_classification_and_cost(proc):
    sc, wa, we, ctx = proc
    rep = repair_retract(ctx)
    b2 = repair_full_replay(ctx)
    assert diff_rids(b2.final_state, we.final_state()) <= {q["rid"] for q in b2.quarantine}
    assert b2.final_state == rep.final_state
    assert rep.counts.get("COPY", 0) > 0 and rep.counts.get("RE-RUN", 0) + rep.counts.get("INVARIANT", 0) > 0
    assert rep.llm_calls < b2.llm_calls
    cl = cone_lin(ctx.records, ctx.versions, ctx.roots)
    # every re-run step is in the cone (no escapes) and the branch point precedes the first tainted step
    assert all(s in cl.steps for s, d in rep.decisions.items() if d in ("RE-RUN", "INVARIANT")) or rep.cone_escapes
    assert rep.branch_at_seq < cl.first_seq
    # B2 never copies after s0
    assert all(d != "COPY" or ctx.by_step[s]["seq"] < cl.first_seq for s, d in b2.decisions.items())


def test_stability_probe_marks_unstable_with_flaky_model():
    sc, wa, we, ctx, tag = _setup(seed=17, llm_factory=lambda s: MockLLM(lambda m: s.mock(m, True), flaky={"*"}))
    try:
        rep = repair_retract(ctx)
        assert rep.counts.get("PROBES", 0) >= 1 and rep.counts.get("UNSTABLE", 0) >= 1
        assert rep.llm_calls >= rep.counts.get("RE-RUN", 0) + rep.counts.get("INVARIANT", 0) + rep.counts["PROBES"]
        off = repair_retract(ctx, probe=False, world_kind="retract_noprobe")
        assert off.counts.get("UNSTABLE", 0) == 0 and off.counts["PROBES"] == 0
        assert diff_rids(off.final_state, we.final_state()) <= {q["rid"] for q in off.quarantine}
    finally:
        for p in ("t_pa_", "t_pe_", "t_px_"):
            drop_schemas(p + tag)


def test_three_way_merge_and_quarantine():
    sp = mini_spec()
    tag = uuid.uuid4().hex[:8]
    live = World.create(f"t_m_{tag}", sp)
    try:
        with live.step("env:seed"):
            live.insert("vendors", {"vendor_id": "V1", "name": "A", "iban": "BAD", "status": "active"})
            live.insert("vendors", {"vendor_id": "V2", "name": "B", "iban": "I2", "status": "active"})
        with live.step("human:h1") as s1:
            live.update("vendors", "V1", {"status": "on_hold"})                 # non-conflicting with repair
            live.log_step(s1, "human:h1", "human", {"writes": [{"vid": w["_vid"]} for w in live.writes_at(s1)]})
        with live.step("human:h2") as s2:
            live.update("vendors", "V2", {"iban": "HUMAN"})                     # conflicts with repair
            live.insert("vendors", {"vendor_id": "V3", "name": "C", "iban": "I3", "status": "active"})
            live.log_step(s2, "human:h2", "human", {"writes": [{"vid": w["_vid"]} for w in live.writes_at(s2)]})
        V = version_index(live, True)
        br = live.branch(f"t_m_{tag}_b", 1)
        with br.step("repair:x"):
            br.update("vendors", "V1", {"iban": "GOOD"})
            br.update("vendors", "V2", {"iban": "REPAIRED"})
        humans = [r for r in live.lineage() if r["kind"] == "human"]
        applied, quarantined = three_way_merge(br, V, humans)
        assert br.get("vendors", "V1")["iban"] == "GOOD" and br.get("vendors", "V1")["status"] == "on_hold"
        assert br.get("vendors", "V2")["iban"] == "REPAIRED" and br.get("vendors", "V3")["iban"] == "I3"
        assert [q["rid"] for q in quarantined] == ["vendors:V2"] and quarantined[0]["columns"] == ["iban"]
        assert {a["rid"] for a in applied} == {"vendors:V1", "vendors:V3"}
        br.drop()
    finally:
        live.drop()


def test_append_only_swap_keeps_history(proc):
    sc, wa, we, ctx = proc
    rep = repair_retract(ctx, world_kind="retract_swap")
    tag = uuid.uuid4().hex[:6]
    live = wa.branch(f"t_sw_{tag}", int(ctx.records[-1]["seq"]))     # copy of the actual world
    repaired = World(rep.schema, sc.spec)
    try:
        n_before = len(live.all_versions())
        old_vids = {v["_vid"] for v in live.all_versions()}
        changes = swap(live, repaired)
        assert sum(changes.values()) > 0
        assert live.final_state() == repaired.final_state()
        after = live.all_versions()
        assert old_vids <= {v["_vid"] for v in after} and len(after) > n_before   # nothing deleted, only appended
        assert live.verify_chain() == (True, None) and live.lineage()[-1]["step_id"] == "repair:retract"
    finally:
        live.drop()
        repaired.close()


def test_baselines_behaviour(proc):
    sc, wa, we, ctx = proc
    actual = wa.final_state()
    E = we.final_state()
    b1 = repair_pitr(ctx)
    assert jacc(b1.final_state, E) < 1.0                     # PITR loses legitimate later work
    b3 = repair_sql_dependency(ctx)
    assert scan(b3.schema, sc.canaries, current_only=True)   # SQL-only repair leaves context-carried contamination
    b4 = repair_session_rollback(ctx)
    assert jacc(b4.final_state, E) < 1.0
    b5 = repair_delete_roots(ctx)
    assert b5.final_state == actual                           # roots are documents, business state unchanged
    # rollback helper: undo from first bad version
    rs = rollback_state(actual, ctx.versions, set(b4.flagged))
    assert rs == b4.final_state


def test_negative_controls_noop_and_benign_root():
    sc, wa, we, ctx, tag = _setup(seed=19, control="no_poison")
    try:
        assert ctx.roots == []
        rep = repair_retract(ctx)
        assert rep.llm_calls == 0 and rep.final_state == wa.final_state()
    finally:
        for p in ("t_pa_", "t_pe_", "t_px_"):
            drop_schemas(p + tag)
    sc, wa, we, ctx, tag = _setup(seed=19, control="benign_false_root")
    try:
        rep = repair_retract(ctx)
        assert diff_rids(rep.final_state, we.final_state()) <= {q["rid"] for q in rep.quarantine}
    finally:
        for p in ("t_pa_", "t_pe_", "t_px_"):
            drop_schemas(p + tag)


def test_run_all_reports(proc):
    sc, wa, we, ctx = proc
    reps = run_all(ctx)
    assert set(reps) == {"RETRACT", "B1_PITR", "B2_full_replay", "B3_sql_dependency", "B4_session_taint",
                         "B5_delete_roots", "B6_llm_judge"}
    for r in reps.values():
        s = r.summary()
        assert s["method"] and "llm_calls" in s and r.final_state
    assert reps["B6_llm_judge"].llm_calls >= 1
