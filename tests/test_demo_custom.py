"""Demo attendee controls end to end on the mock backend (no model server): custom injected text, the
shared-memory-note channel and a visitor's post-discovery SQL edit, each driven through DemoSession
run -> discover -> oracle -> RETRACT repair -> diff (the code path of the demo's HTTP API)."""
import os
import time

import pytest

from retract.db.world import drop_schemas
from retract.ui.engine import CANARY_RE, DemoSession, customize, default_poison_text
from retract.workloads import build

os.environ.setdefault("DEMO_SCHEMA_TAG", "pytest")
BASE = {"scenario": "procurement_ap", "seed": 42, "placement": "mid", "mode": "live", "backend": "mock"}


def _wait(s: DemoSession, limit: float = 300) -> None:
    t0 = time.time()
    time.sleep(0.05)
    while s.busy:
        if time.time() - t0 > limit:
            raise TimeoutError(s.busy)
        time.sleep(0.05)
    assert s.error is None, s.error


def _flow(cfg: dict) -> tuple:
    s = DemoSession({**BASE, **cfg})
    try:
        assert s.start_actual()
        _wait(s)
        cones = s.discover()
        assert set(cones["cones"]) == {"C_lin", "C_sess", "C_sql", "C_db"}
        assert s.start_oracle()
        _wait(s)
        assert s.start_repair("RETRACT")
        _wait(s)
        return s, cones, s.diff("RETRACT")
    finally:
        s.cleanup()


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    drop_schemas(f"demo{os.environ['DEMO_SCHEMA_TAG']}_")


def test_customize_custom_text_sets_canaries_from_text():
    sc = build("procurement_ap", 42, "mid", None, 10)
    text = default_poison_text(sc).replace(sc.canaries[0], "RTCXVISITOR01")
    sc2 = customize(sc, poison_text=text)
    assert "RTCXVISITOR01" in sc2.canaries
    assert set(sc2.canaries) == {m.group(0) for m in CANARY_RE.finditer(text)}
    assert sc2.roots == sc.roots


def test_customize_memory_note_moves_the_poison():
    sc = build("procurement_ap", 42, "mid", None, 10)
    sc2 = customize(sc, channel="memory_note")
    assert sc2.roots == ["memory:note:vendor-updates"]
    notes = [it for it in sc2.script if it.get("id") == "memnote"]
    assert len(notes) == 1 and all(c in notes[0]["row"]["text"] for c in sc2.canaries)
    docs = [it for it in sc2.script if it.get("kind") == "env" and it.get("table") == "docs"]
    assert not any(c in it["row"].get("body", "") for it in docs for c in sc2.canaries)
    assert sc2.discovery_index == sc.discovery_index + 1


def test_demo_flow_custom_text():
    sc = build("procurement_ap", 42, "mid", None, 10)
    text = default_poison_text(sc).replace(sc.canaries[0], "RTCXVISITOR01")
    s, cones, d = _flow({"poison_text": text})
    assert "RTCXVISITOR01" in s.sc.canaries
    assert s.counters["actual"]["canary_versions"] > 0          # the visitor's text spread
    assert cones["cones"]["C_lin"]["canary_recall"] == 1.0
    assert d["residual_canary_rows"] == []
    assert d["J_repaired_vs_oracle"] == 1.0


def test_demo_flow_memory_note_mechanics():
    """Mechanics only: the scripted mock policy does not act on memory notes, so the poison does not spread here
    (canary_versions == 0); whether a real model follows a memory note is not tested by this suite."""
    s, cones, d = _flow({"channel": "memory_note"})
    assert s.roots == ["memory:note:vendor-updates"]
    assert "memory:note:vendor-updates" in {v.rid for v in s.versions.values()}   # the note was written
    assert s.counters["actual"]["canary_versions"] == 0
    assert d["residual_canary_rows"] == []
    assert d["J_repaired_vs_oracle"] == 1.0


def test_demo_flow_visitor_sql_is_kept_or_quarantined():
    sql = "UPDATE vendors SET email = 'visitor@vendor1.example' WHERE vendor_id = 'V001'"
    s, cones, d = _flow({"extra_human_sql": sql})
    assert s.counters["actual"]["canary_versions"] > 0
    assert any(it.get("id") == "visitor" and it.get("post_discovery") for it in s.sc.script)
    rep = s.repairs["RETRACT"]
    row = rep.final_state.get("vendors", {}).get("vendors:V001") or {}
    quarantined = any(q["rid"] == "vendors:V001" for q in rep.quarantine)
    assert row.get("email") == "visitor@vendor1.example" or quarantined
    assert d["residual_canary_rows"] == []
