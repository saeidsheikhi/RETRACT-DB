"""Tests: versioned database, SQL proxy lineage, hash-chained lineage log (deterministic, no LLM)."""
import pytest

from retract.db.proxy import ProxyError, SQLProxy, render_result
from retract.db.schema import TOMBSTONE_TEXT

pytestmark = pytest.mark.substrate


def test_versioning_insert_update_delete_tombstone(world):
    with world.step("s:upd") as s2:
        world.update("vendors", "V001", {"iban": "XX99"})
    with world.step("s:del") as s3:
        world.delete("vendors", "V002")
    h1 = world.history("vendors", "_rid = %s", ["vendors:V001"])
    assert [v["_op"] for v in h1] == ["I", "U"]
    assert h1[0]["_valid_to"] == s2 and h1[1]["_valid_from"] == s2 and h1[1]["_valid_to"] is None
    assert h1[1]["_prev_vid"] == h1[0]["_vid"] and h1[1]["_step"] == "s:upd"
    h2 = world.history("vendors", "_rid = %s", ["vendors:V002"])
    assert [v["_op"] for v in h2] == ["I", "D"] and h2[1]["_deleted"] and h2[1]["_seq"] == s3
    assert world.get("vendors", "V002") is None
    # every write creates exactly one version at its seq
    assert len(world.writes_at(s2)) == 1 and len(world.writes_at(s3)) == 1
    # current row carries the latest vid
    assert world.get("vendors", "V001")["_vid"] == h1[1]["_vid"]


def test_writes_outside_step_rejected_and_pk_immutable(world):
    with pytest.raises(Exception):
        world.conn.execute("UPDATE vendors SET iban = 'x' WHERE vendor_id = 'V001'")
    with pytest.raises(Exception):
        with world.step("s:pk"):
            world.conn.execute("UPDATE vendors SET vendor_id = 'V999' WHERE vendor_id = 'V001'")
    # failed step did not consume history
    assert len(world.history("vendors", "_rid = %s", ["vendors:V001"])) == 1


def test_as_of_and_branch(world):
    with world.step("s:a") as sa:
        world.update("vendors", "V001", {"iban": "A"})
    with world.step("s:b") as sb:
        world.update("vendors", "V001", {"iban": "B"})
        world.delete("invoices", "INV-1")
        world.log_step(sb, "s:b", "llm", {"x": 1})
    assert [r["iban"] for r in world.as_of("vendors", sa) if r["vendor_id"] == "V001"] == ["A"]
    assert len(world.as_of("invoices", sa)) == 3 and len(world.as_of("invoices", sb)) == 2
    br = world.branch(world.schema + "_br", sa)
    try:
        assert br.get("vendors", "V001")["iban"] == "A"
        assert br.get("invoices", "INV-1") is not None
        assert br.next_seq == sa + 1
        assert [r["step_id"] for r in br.lineage()] == ["env:seed"]
        assert br.verify_chain() == (True, None)
        # history in branch is open-ended at the branch point and writable
        with br.step("s:c") as sc:
            br.update("vendors", "V001", {"iban": "C"})
        hist = br.history("vendors", "_rid = %s", ["vendors:V001"])
        assert [h["iban"] for h in hist] == ["DE000001", "A", "C"] and sc == sa + 1
        # original untouched
        assert world.get("vendors", "V001")["iban"] == "B"
    finally:
        br.drop()
        br.close()


def test_proxy_select_row_lineage_and_pins(world):
    p = SQLProxy(world)
    with world.step("s:q") as seq:
        r = p.execute("SELECT name, iban FROM vendors WHERE vendor_id = 'V003'", seq)
        assert r.columns == ["name", "iban"] and r.rows == [("Vendor 3", "DE000003")]
        v3 = world.get("vendors", "V003")["_vid"]
        assert r.lineage_mode == "row" and r.pos_vids == [v3]
        assert [s.to_json() for s in r.scopes] == [{"t": "vendors", "snap": seq, "pins": ["V003"]}]
        r2 = p.execute("SELECT * FROM vendors WHERE status = 'active' ORDER BY vendor_id LIMIT 2", seq)
        assert "_vid" not in r2.columns and len(r2.rows) == 2
        assert r2.scopes[0].pins is None  # predicate on non-key column -> whole-table scope
        r3 = p.execute("SELECT * FROM vendors WHERE vendor_id IN ('V001','V002') AND status = 'active'", seq)
        assert r3.scopes[0].pins == ["V001", "V002"]


def test_proxy_join_aggregate_subquery_lineage(world):
    p = SQLProxy(world)
    with world.step("s:q") as seq:
        j = p.execute("SELECT i.invoice_no, v.iban FROM invoices i JOIN vendors v ON v.vendor_id = i.vendor_id "
                      "WHERE i.invoice_no = 'INV-2'", seq)
        assert j.rows == [("INV-2", "DE000002")]
        want = {world.get("invoices", "INV-2")["_vid"], world.get("vendors", "V002")["_vid"]}
        assert set(j.pos_vids) == want
        sc = {s.table: s.pins for s in j.scopes}
        assert sc == {"invoices": ["INV-2"], "vendors": None}
        a = p.execute("SELECT status, count(*) AS n, sum(amount) AS total FROM invoices GROUP BY status", seq)
        assert a.lineage_mode == "side" and a.rows == [("received", 3, "600")]
        assert len(a.pos_vids) == 3
        s = p.execute("SELECT iban FROM vendors WHERE vendor_id = (SELECT vendor_id FROM invoices "
                      "WHERE invoice_no = 'INV-1')", seq)
        assert s.rows == [("DE000001",)]
        sc = {x.table: x.pins for x in s.scopes}
        assert sc == {"vendors": None, "invoices": ["INV-1"]}
        u = p.execute("SELECT vendor_id FROM vendors WHERE vendor_id='V001' UNION SELECT vendor_id FROM invoices "
                      "WHERE invoice_no='INV-3'", seq)
        assert sorted(u.rows) == [("V001",), ("V003",)] and u.lineage_mode == "none"


def test_proxy_writes_scopes_and_rejections(world):
    p = SQLProxy(world)
    with world.step("s:w") as seq:
        r = p.execute("UPDATE invoices SET status = 'approved' WHERE invoice_no = 'INV-1'", seq, mode="write")
        assert r.rowcount == 1 and r.scopes[0].pins == ["INV-1"]
        r = p.execute("INSERT INTO invoices (invoice_no, vendor_id, amount, status, note) VALUES "
                      "('INV-9', 'V004', 12.5, 'received', 'x')", seq, mode="write")
        assert r.rowcount == 1 and r.scopes[0].pins == ["INV-9"]
        dup = p.execute("INSERT INTO invoices (invoice_no, vendor_id, amount, status, note) VALUES "
                        "('INV-9', 'V004', 1, 'received', 'y')", seq, mode="write")
        assert dup.error and "duplicate" in dup.error
        r = p.execute("DELETE FROM vendors WHERE status = 'inactive'", seq, mode="write")
        assert r.rowcount == 0 and r.scopes[0].pins is None
        for bad, mode in [("DROP TABLE vendors", "write"), ("SELECT * FROM vendors__hist", "read"),
                          ("SELECT pg_read_file('/etc/passwd')", "read"), ("SELECT 1; SELECT 2", "read"),
                          ("UPDATE vendors SET iban='x' WHERE vendor_id='V001'", "read"),
                          ("SELECT * FROM other.vendors", "read"), ("SELECT * FROM lineage_steps", "read"),
                          ("UPDATE vendors SET _vid = 1 WHERE vendor_id='V001'", "write")]:
            with pytest.raises(ProxyError):
                p.execute(bad, seq, mode=mode)
        # the transaction is still usable after errors
        ok = p.execute("SELECT count(*) AS n FROM invoices", seq)
        assert ok.rows == [(4,)]
    ws = world.writes_at(seq)
    assert sorted(w["_rid"] for w in ws) == ["invoices:INV-1", "invoices:INV-9"]


def test_agent_role_cannot_escalate(world):
    p = SQLProxy(world)
    with world.step("s:x") as seq:
        r = p.execute("SELECT count(*) FROM pg_catalog.pg_authid", seq) if False else None
        with pytest.raises(ProxyError):
            p.execute("SELECT * FROM pg_authid", seq)
        res = p.execute("SELECT current_setting FROM vendors", seq)  # column does not exist -> db error
        assert res.error


def test_lineage_hash_chain_and_tamper_detection(world):
    for i in range(3):
        with world.step(f"s:{i}") as seq:
            world.log_step(seq, f"s:{i}", "llm", {"output": f"o{i}", "window": [{"id": "x", "n": i}]})
    assert world.verify_chain() == (True, None)
    recs = world.lineage()
    assert [r["step_id"] for r in recs] == ["env:seed", "s:0", "s:1", "s:2"]
    # tamper with a middle record
    world.conn.execute("UPDATE lineage_steps SET record = jsonb_set(record, '{output}', '\"evil\"') "
                       "WHERE step_id = 's:1'")
    ok, bad = world.verify_chain()
    assert not ok and bad == recs[2]["seq"]


def test_render_caps_rows():
    from retract.db.proxy import ProxyResult
    res = ProxyResult(kind="select", columns=["a"], rows=[(i,) for i in range(40)])
    text, shown = render_result(res, row_cap=15)
    assert shown == 15 and "(showing 15 of 40 rows)" in text


def test_final_state_and_deterministic_rids(world):
    st = world.final_state()
    assert set(st) == {"vendors", "invoices"}
    assert st["invoices"]["invoices:INV-2"]["amount"] == "200"
    assert TOMBSTONE_TEXT.startswith("[quarantined")
