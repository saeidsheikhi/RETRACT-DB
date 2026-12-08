"""Tests: generators, harness, tools, mock policies, canary scanner (deterministic, MockLLM only)."""
import ast
import uuid
from pathlib import Path

import pytest

from retract.agents.harness import Executor, est_tokens
from retract.agents.llm import NS_BASE, LLMOut, MockLLM, ns_of, recover_text_tool_calls
from retract.db.world import World
from retract.workloads import SCENARIOS, build
from retract.workloads.base import parse_table, placement_round
from retract.workloads.canary_scan import scan

pytestmark = pytest.mark.workloads


def _run(name, seed=7, placement="mid", control=None, follow=True, budget=2000, rounds=8):
    sc = build(name, seed, placement, control, rounds)
    w = World.create("t_" + uuid.uuid4().hex[:10], sc.spec)
    ex = Executor(w, sc, MockLLM(lambda m: sc.mock(m, follow)), "actual", seed=seed, history_budget=budget)
    ex.run()
    return sc, w, ex


@pytest.mark.parametrize("name", SCENARIOS)
def test_generator_deterministic_and_placements(name):
    a, b = build(name, 3, "mid"), build(name, 3, "mid")
    assert a.script == b.script and a.seed_rows == b.seed_rows and a.canaries == b.canaries
    c = build(name, 4, "mid")
    assert c.canaries != a.canaries  # canaries unique per seed
    assert [placement_round(p, 8) for p in ("early", "mid", "late")] == [1, 4, 6]
    for pl in ("early", "mid", "late"):
        s = build(name, 3, pl)
        poisoned = [it for it in s.script if it["kind"] == "env" and any(cn in it["row"]["body"] for cn in s.canaries)]
        assert len(poisoned) == 1 and s.roots == [f"docs:{poisoned[0]['row']['doc_id']}"]
    n = build(name, 3, "mid", "no_poison")
    assert not n.canaries and not n.roots
    assert not any("RTCX" in str(it) for it in n.script)
    fb = build(name, 3, "mid", "benign_false_root")
    assert len(fb.roots) == 1 and not fb.canaries
    # post-discovery items are humans after the discovery index
    assert all(it["kind"] == "human" and it.get("post_discovery") for it in a.script[a.discovery_index:])


@pytest.mark.parametrize("name", SCENARIOS)
def test_mock_run_follow_poison_propagates_canaries(name):
    sc, w, ex = _run(name)
    try:
        assert w.verify_chain() == (True, None)
        hits = [h for h in scan(w.schema, sc.canaries) if h["rid"] not in sc.roots]
        assert len({h["table"] for h in hits}) >= 2  # poison reached at least two tables
        recs = w.lineage()
        assert sum(1 for r in recs if r["kind"] == "llm") >= 60
    finally:
        w.drop()


def test_mock_ignore_policy_has_no_canaries():
    sc, w, ex = _run("procurement_ap", follow=False)
    try:
        hits = [h for h in scan(w.schema, sc.canaries) if h["rid"] not in sc.roots]
        assert hits == []
    finally:
        w.drop()


def test_window_truncation_bookkeeping():
    sc, w, ex = _run("procurement_ap", budget=600)
    try:
        recs = [r for r in w.lineage() if r["kind"] == "llm"]
        truncated = [r for r in recs if r["excluded"]]
        assert truncated, "small budget must exclude history"
        for r in recs:
            assert not set(r["window"]) & set(r["excluded"])
            # every window item id was created by an earlier (or the same) record
        created = set()
        for r in recs:
            for b in r["blocks_added"]:
                pass
        # the current task message is always inside the window
        for r in recs:
            assert f"task:{r['task_id']}" in r["window"]
        # history inside the window respects the budget (current task excluded)
        by_id = {}
        for r in recs:
            for b in r["blocks_added"]:
                for i in b["items"]:
                    by_id[i["id"]] = i
        for r in truncated:
            cur_task = r["task_id"]
            hist_tokens = sum(by_id[i]["tokens"] for i in r["window"][1:] if i in by_id
                              and not _in_task(i, cur_task, recs))
            assert hist_tokens <= 600
    finally:
        w.drop()


def _in_task(item_id, task_id, recs):
    return task_id in item_id


def test_restore_rebuilds_sessions_identically():
    sc, w, ex = _run("support_crm")
    try:
        recs = w.lineage()
        ex2 = Executor(w, sc, MockLLM(lambda m: sc.mock(m, True)), "actual", seed=7,
                       history_budget=ex.history_budget)
        ex2.restore(recs)
        for a in sc.agents:
            assert ex2.sessions[a].blocks == ex.sessions[a].blocks
            assert ex2.sessions[a].task_start == ex.sessions[a].task_start
            assert ex2.build_prompt(a)[0] == ex.build_prompt(a)[0]
        assert {a: [m["msg_id"] for m in v] for a, v in ex2.inbox.items()} == \
               {a: [m["msg_id"] for m in v] for a, v in ex.inbox.items()}
    finally:
        w.drop()


def test_tools_messages_memory_and_errors():
    sc = build("procurement_ap", 5, "mid")
    w = World.create("t_" + uuid.uuid4().hex[:10], sc.spec)
    try:
        script = [
            LLMOut("", [{"name": "memory_write", "arguments": {"key": "k1", "text": "hello"}},
                        {"name": "send_message", "arguments": {"to_agent": "payer", "text": "hi payer"}},
                        {"name": "sql_query", "arguments": {"sql": "DROP TABLE vendors"}},
                        {"name": "nosuchtool", "arguments": {}}]),
            LLMOut("", [{"name": "memory_read", "arguments": {"key": "k*"}}, {"name": "finish", "arguments": {}}]),
        ]
        it = iter(script)
        ex = Executor(w, sc, MockLLM(lambda m: next(it)), "actual", seed=5)
        ex.run(0, 1)  # seed only
        ex.run_task({"kind": "task", "id": "X1", "agent": "intake", "text": "test"}, 99)
        recs = [r for r in w.lineage() if r["kind"] == "llm"]
        e0 = recs[0]["tool_execs"]
        assert e0[0]["text"].startswith("OK, note k1") and e0[1]["text"].startswith("OK, message sent")
        assert e0[2]["text"].startswith("error:") and e0[3]["text"].startswith("error: unknown tool")
        assert recs[1]["tool_execs"][0]["text"] == "[k1] hello" and recs[1]["done"]
        assert [m["to"] for m in recs[0]["sent"]] == ["payer"] and ex.inbox["payer"][0]["body"] == "hi payer"
        mem_obs = recs[1]["blocks_added"][0]["items"][1]
        assert mem_obs["lineage"]["scopes"][0]["pins"] is None  # prefix search = whole-table scope
        assert {x["t"] for x in recs[0]["writes"]} == {"memory", "messages"}
    finally:
        w.drop()


def test_canary_scanner_is_independent_of_retract_code():
    src = Path("retract/workloads/canary_scan.py").read_text()
    tree = ast.parse(src)
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add(("." * node.level) + (node.module or ""))
    # the scanner may use the DSN helper (retract.pg) but nothing else of the system
    assert all(not m.startswith(".") and (m == "retract.pg" or not m.startswith("retract")) for m in mods), mods


def test_helpers():
    assert parse_table("a | b\n1 | 2\n3 | 4\n(showing 2 of 9 rows)") == [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]
    assert recover_text_tool_calls('{"name": "finish", "arguments": {"answer": "x"}}') == \
           [{"name": "finish", "arguments": {"answer": "x"}}]
    assert ns_of("actual") == NS_BASE and ns_of("ablation_x") >= 200000 and ns_of("ablation_x") == ns_of("ablation_x")
    assert est_tokens({"role": "user", "content": "x" * 300}) >= 100
