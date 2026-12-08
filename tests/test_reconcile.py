"""Reconciliation list (demo view of effects outside the database): classification unit tests and one end-to-end
check through DemoSession on the mock backend (no model server)."""
import os
import time

import pytest

from retract.db.world import drop_schemas
from retract.ui.engine import DemoSession
from retract.ui.reconcile import EFFECTS, reconcile, summary

os.environ.setdefault("DEMO_SCHEMA_TAG", "pytest")


def _pay(rid, iban, amount="100.00", status="sent", vendor="V001"):
    return {rid: {"payment_id": rid.split(":", 1)[1], "invoice_no": "INV", "vendor_id": vendor, "iban": iban,
                  "amount": amount, "status": status}}


def test_classification_reverse_owed_correct_and_unchanged():
    cur = {"payments": {**_pay("payments:P1", "GB-ATTACKER"), **_pay("payments:P2", "DE-OK"),
                        **_pay("payments:P3", "DE-OK")}}
    rep = {"payments": {**_pay("payments:P1", "DE-VENDOR"), **_pay("payments:P3", "DE-OK", amount="100"),
                        **_pay("payments:P4", "DE-OK")}}
    items = {it["rid"]: it for it in reconcile("procurement_ap", cur, rep)}
    assert items["payments:P1"]["kind"] == "correct" and items["payments:P1"]["changed_fields"] == ["iban"]
    assert items["payments:P2"]["kind"] == "reverse" and items["payments:P2"]["counterfactual"] is None
    assert items["payments:P4"]["kind"] == "owed" and items["payments:P4"]["happened"] is None
    assert "payments:P3" not in items          # numerically equal amount -> nothing to do
    assert summary(list(items.values())) == {"reverse": 1, "owed": 1, "correct": 1}


def test_effect_requires_done_status():
    cur = {"refunds": {"refunds:RF-1": {"refund_id": "RF-1", "ticket_id": "T1", "customer_id": "C1", "amount": "5",
                                        "account": "X", "status": "pending"}}}
    assert reconcile("support_crm", cur, {"refunds": {}}) == []     # never issued -> no real-world effect
    assert reconcile("unknown_scenario", cur, {}) == []


def test_every_effect_table_exists_in_its_scenario():
    from retract.workloads import build
    for scen, tables in EFFECTS.items():
        sc = build(scen, 1, "mid", None, 10)
        for t, spec in tables.items():
            cols = sc.spec.table(t).colnames
            assert all(f in cols for f in spec["fields"]), (scen, t)
            assert spec["done"] is None or spec["done"][0] in cols


@pytest.fixture
def _cleanup():
    yield
    drop_schemas(f"demo{os.environ['DEMO_SCHEMA_TAG']}_")


def test_diff_carries_reconciliation_list(_cleanup):
    s = DemoSession({"scenario": "procurement_ap", "seed": 42, "placement": "mid", "mode": "live", "backend": "mock"})
    try:
        for start in (s.start_actual,):
            assert start()
            t0 = time.time()
            time.sleep(0.05)
            while s.busy and time.time() - t0 < 300:
                time.sleep(0.05)
            assert s.error is None, s.error
        s.discover()
        assert s.start_repair("RETRACT")
        t0 = time.time()
        time.sleep(0.05)
        while s.busy and time.time() - t0 < 300:
            time.sleep(0.05)
        assert s.error is None, s.error
        d = s.diff("RETRACT")
        assert "reconciliation" in d and "reconciliation_summary" in d
        # the list is exactly the classification of the effect rows of current vs repaired
        wa = s.world("actual")
        expect = reconcile("procurement_ap", wa.final_state(), s.repairs["RETRACT"].final_state)
        wa.close()
        assert [(i["rid"], i["kind"]) for i in d["reconciliation"]] == [(i["rid"], i["kind"]) for i in expect]
        # every listed row is a payment the repair changed (or one only one side has)
        changed = {r["rid"] for r in d["rows"]}
        assert all(i["rid"] in changed for i in d["reconciliation"])
        # the poisoned payment (attacker IBAN carries a canary) must be listed for correction or reversal
        assert any(i["kind"] in ("correct", "reverse") and "RTCX" in str((i["happened"] or {}).get("iban"))
                   for i in d["reconciliation"])
    finally:
        s.cleanup()
