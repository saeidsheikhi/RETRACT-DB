import os
import uuid

import pytest

from retract.db.schema import SchemaSpec, TableSpec
from retract.db.world import World


def mini_spec() -> SchemaSpec:
    return SchemaSpec([
        TableSpec("vendors", [("vendor_id", "TEXT"), ("name", "TEXT"), ("iban", "TEXT"), ("status", "TEXT")],
                  maskable=("name",)),
        TableSpec("invoices", [("invoice_no", "TEXT"), ("vendor_id", "TEXT"), ("amount", "NUMERIC(12,2)"),
                               ("status", "TEXT"), ("note", "TEXT")], maskable=("note",)),
    ])


@pytest.fixture
def world():
    name = "t_" + uuid.uuid4().hex[:10]
    w = World.create(name, mini_spec())
    with w.step("env:seed") as seq:
        for i in range(1, 6):
            w.insert("vendors", {"vendor_id": f"V{i:03d}", "name": f"Vendor {i}", "iban": f"DE00{i:04d}",
                                 "status": "active"})
        for i in range(1, 4):
            w.insert("invoices", {"invoice_no": f"INV-{i}", "vendor_id": f"V{i:03d}", "amount": 100 * i,
                                  "status": "received", "note": ""})
        w.log_step(seq, "env:seed", "env", {"note": "seed"})
    yield w
    w.drop()
    w.close()
