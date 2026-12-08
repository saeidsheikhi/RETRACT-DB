"""Tests: cones (deterministic, MockLLM / hand-built records) and property tests on random step DAGs."""
import uuid

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from retract.agents.llm import MockLLM
from retract.core.cones import (VersionInfo, all_cones, cone_lin, cone_sess, cone_sql, root_vids,
                                version_index)
from retract.core.oracle import cstar, execute_world, precision_recall
from tests.sim_dag import StepSpec, ground_truth, simulate
from retract.workloads import build
from retract.workloads.canary_scan import scan

pytestmark = pytest.mark.cone


@pytest.fixture(scope="module")
def mock_run():
    sc = build("procurement_ap", 21, "early")
    llm = MockLLM(lambda m: sc.mock(m, True))
    tag = uuid.uuid4().hex[:8]
    wa, _ = execute_world(sc, llm, f"t_ca_{tag}", "actual")
    we, _ = execute_world(sc, llm, f"t_ce_{tag}", "eprime", masks=sc.roots)
    VA, VE = version_index(wa, True), version_index(we, True)
    recs = wa.lineage()
    hits = {h["vid"] for h in scan(wa.schema, sc.canaries) if h["rid"] not in sc.roots}
    yield sc, recs, VA, VE, hits
    wa.drop()
    we.drop()


def test_clin_sound_on_mock_run(mock_run):
    sc, recs, VA, VE, hits = mock_run
    c = cone_lin(recs, VA, sc.roots)
    assert hits and hits <= c.versions                      # H1 semantics: canary recall 1
    cs = cstar(VA, VE, VA, sc.roots)                         # E'' = actual-independent copy -> no unstable
    assert cs["cstar"] <= c.versions                         # P1 on a real execution
    pr = precision_recall(c.versions, cs["cstar"], set(), c.roots)
    assert pr["recall"] == 1.0
    assert c.first_seq is not None and c.first_touch_seq is not None and c.first_touch_seq <= c.first_seq


def test_baseline_cones_on_mock_run(mock_run):
    sc, recs, VA, VE, hits = mock_run
    cones = all_cones(recs, VA, sc.roots)
    assert cones["C_lin"].versions <= cones["C_sess"].versions
    assert cones["C_sql"].nonroot == set()                   # documents are invisible to SQL-only tracking
    db = cones["C_db"]
    assert db.nonroot and not hits <= db.versions             # task-scoped tracking misses cross-task carry
    assert db.versions <= cones["C_lin"].versions


def _ver(vid, rid, frm, to=None, step="s", table="t", deleted=False):
    return VersionInfo(vid, table, rid, frm, to, deleted, step, "U")


def _llm(seq, sid, agent, window, obs=(), writes=(), task="x", tools=None):
    items = [{"id": f"out:{sid}", "kind": "out", "lineage": {"step": sid}}]
    for j, sc in enumerate(obs):
        items.append({"id": f"obs:{sid}:{j}", "kind": "obs", "lineage": {"scopes": sc}})
    return {"seq": seq, "step_id": sid, "kind": "llm", "agent": agent, "task_id": task, "k": 0,
            "window": window, "blocks_added": [{"kind": "step", "items": items}],
            "writes": [{"vid": v} for v in writes],
            "tool_execs": [{"i": j, "name": (tools or {}).get(j, "sql_query")} for j in range(len(obs))]}


def test_pinned_vs_whole_table_scopes():
    V = {1: _ver(1, "t:a", 1, step="env:root"), 2: _ver(2, "t:b", 1), 3: _ver(3, "u:x", 2, table="u", step="s1"),
         4: _ver(4, "u:y", 3, table="u", step="s2"), 5: _ver(5, "u:z", 4, table="u", step="s3")}
    recs = [
        _llm(2, "s1", "A", ["sys:A"], obs=[[{"t": "t", "snap": 2, "pins": ["b"]}]], writes=[3]),     # pinned miss
        _llm(3, "s2", "B", ["sys:B"], obs=[[{"t": "t", "snap": 3, "pins": None}]], writes=[4]),      # whole table hit
        _llm(4, "s3", "C", ["sys:C"], obs=[[{"t": "t", "snap": 4, "pins": ["a"]}]], writes=[5]),     # pinned hit
    ]
    c = cone_lin(recs, V, ["t:a"])
    assert c.steps == {"s2", "s3"} and c.nonroot == {4, 5}


def test_window_awareness_excluded_obs_does_not_taint():
    V = {1: _ver(1, "t:a", 1, step="env:root")}
    recs = [
        _llm(2, "s1", "A", ["sys:A"], obs=[[{"t": "t", "snap": 2, "pins": ["a"]}]]),      # reads root, writes nothing
        _llm(3, "s2", "A", ["sys:A", "out:s1"]),                                       # obs truncated away
        _llm(4, "s3", "A", ["sys:A", "out:s1", "obs:s1:0"]),                           # obs inside window
    ]
    c = cone_lin(recs, V, ["t:a"])
    assert "s2" not in c.steps and "s3" in c.steps
    s = cone_sess(recs, V, ["t:a"])
    assert "s3" in s.steps
    nw = cone_lin(recs, V, ["t:a"], window_aware=False)
    assert "s2" in nw.steps


def test_visibility_of_versions_superseded_by_reading_step_and_review():
    # root version 1 is superseded at seq 5 by the human step that read it (UPDATE ... WHERE pk)
    V = {1: _ver(1, "t:a", 1, to=5, step="env:root"), 2: _ver(2, "t:a", 5, step="human:h")}
    recs = [{"seq": 5, "step_id": "human:h", "kind": "human", "scopes": [{"t": "t", "snap": 5, "pins": ["a"]}],
             "writes": [{"vid": 2}]}]
    c = cone_lin(recs, V, ["t:a"])
    assert c.review == {"human:h"} and 2 in c.versions
    # a read after the supersession does not see version 1
    V2 = dict(V)
    recs2 = recs + [_llm(6, "s9", "A", ["sys:A"], obs=[[{"t": "t", "snap": 6, "pins": ["a"]}]], writes=[])]
    c2 = cone_lin(recs2, V2, ["t:a"])
    assert "s9" in c2.steps  # version 2 (tainted, written by the REVIEW human step) is visible


def test_cross_agent_ablation_and_sql_cone():
    V = {1: _ver(1, "docs:d", 1, table="docs", step="env:root"), 2: _ver(2, "t:a", 2, step="s1"),
         3: _ver(3, "t:b", 3, step="s2")}
    recs = [
        _llm(2, "s1", "A", ["sys:A"], obs=[[{"t": "docs", "snap": 2, "pins": ["d"]}]], writes=[2],
             tools={0: "read_doc"}),
        _llm(3, "s2", "B", ["sys:B"], obs=[[{"t": "t", "snap": 3, "pins": ["a"]}]], writes=[3]),
    ]
    assert cone_lin(recs, V, ["docs:d"]).nonroot == {2, 3}
    assert cone_lin(recs, V, ["docs:d"], cross_agent=False).nonroot == {2}
    assert cone_sql(recs, V, ["docs:d"]).nonroot == set()            # doc read invisible to SQL-only
    assert cone_sql(recs, V, ["docs:d"], track_all_db=True).nonroot == {2, 3}


def test_cstar_matching_and_unstable():
    def V(vals):
        return {i + 1: VersionInfo(i + 1, "t", rid, 1, None, False, step, "I", {"x": x})
                for i, (rid, step, x) in enumerate(vals)}
    actual = V([("t:a", "s1", 1), ("t:b", "s2", 2), ("t:c", "s3", 3), ("t:r", "env", 9)])
    e1 = V([("t:a", "s1", 1), ("t:b", "s2", 5), ("t:c", "s3", 3)])
    e2 = V([("t:a", "s1", 1), ("t:b", "s2", 5), ("t:c", "s3", 4)])
    res = cstar(actual, e1, e2, ["t:r"])
    assert res["cstar"] == {2} and res["unstable"] == {3}
    pr = precision_recall({2, 3}, res["cstar"], res["unstable"], set())
    assert pr["precision"] == 1.0 and pr["recall"] == 1.0


def test_root_vids_and_empty_roots():
    V = {1: _ver(1, "t:a", 1), 2: _ver(2, "t:a", 2, step="s"), 3: _ver(3, "t:b", 1)}
    assert root_vids(V, ["t:a"]) == {1, 2}
    c = cone_lin([_llm(2, "s", "A", ["sys:A"], obs=[[{"t": "t", "snap": 2, "pins": None}]], writes=[2])], V, [])
    assert c.versions == set() and c.first_seq is None


# ------------------------------------------------------------------ property tests --
step_st = st.builds(
    StepSpec,
    agent=st.integers(0, 2),
    reads=st.lists(st.one_of(st.none(), st.tuples(st.integers(0, 5)), st.tuples(st.integers(0, 5), st.integers(0, 5))),
                   max_size=2),
    writes=st.lists(st.integers(0, 5), max_size=2, unique=True).map(tuple),
    exec_reads=st.booleans())


@pytest.mark.property
@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(steps=st.lists(step_st, min_size=1, max_size=14), window=st.integers(0, 4), root=st.integers(0, 5))
def test_property_P1_cone_contains_true_dependencies(steps, window, root):
    recs, VA = simulate(6, steps, window, root, masked=False)
    _, VC = simulate(6, steps, window, root, masked=True)
    truth = ground_truth(VA, VC, f"t:k{root}")
    c = cone_lin(recs, VA, [f"t:k{root}"])
    assert truth <= c.versions


@pytest.mark.property
@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(steps=st.lists(step_st, min_size=1, max_size=14), window=st.integers(0, 4), r1=st.integers(0, 5),
       r2=st.integers(0, 5))
def test_property_monotone_in_roots_and_nested_in_session_taint(steps, window, r1, r2):
    recs, VA = simulate(6, steps, window, r1, masked=False)
    a = cone_lin(recs, VA, [f"t:k{r1}"])
    b = cone_lin(recs, VA, [f"t:k{r1}", f"t:k{r2}"])
    assert a.versions <= b.versions
    assert a.versions <= cone_sess(recs, VA, [f"t:k{r1}"]).versions
    assert a.versions <= cone_lin(recs, VA, [f"t:k{r1}"], window_aware=False).versions


@pytest.mark.property
@settings(max_examples=80, deadline=None)
@given(steps=st.lists(step_st, min_size=1, max_size=12), window=st.integers(0, 4), root=st.integers(0, 5))
def test_property_P2_noninterference_outside_cone(steps, window, root):
    """Versions outside the cone are identical in the counterfactual world (what repair must preserve)."""
    recs, VA = simulate(6, steps, window, root, masked=False)
    _, VC = simulate(6, steps, window, root, masked=True)
    c = cone_lin(recs, VA, [f"t:k{root}"])
    keyed_c = {(v.rid, v.step, v.valid_from): v.values for v in VC.values()}
    for vid, v in VA.items():
        if vid not in c.versions:
            assert keyed_c.get((v.rid, v.step, v.valid_from)) == v.values
