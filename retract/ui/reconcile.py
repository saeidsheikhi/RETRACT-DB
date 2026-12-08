"""Reconciliation list for rows that record effects outside the database (demo view; added after an internal review).

A repair rewrites the database to its counterfactual state, but some rows record effects that already happened in the
world: a payment that was sent, a refund that was issued, a customer order that was charged. Rewriting such a row does
not undo the effect; it makes the database disagree with reality. This module compares the current (actual) state with
a repaired state and lists, per effect row, what an operator would have to do outside the database:

- ``reverse``: the effect happened but does not exist in the repaired state (e.g. recall a payment);
- ``owed``:    the repaired state contains an effect that never happened (e.g. a payment still to be made);
- ``correct``: the effect happened with different values than in the repaired state (e.g. paid to the attacker's
  account instead of the vendor's): reverse what was done, then perform the counterfactual effect.

This is a derived view only. It does not change the repair, the repaired state or any evaluation metric; the repaired
rows still overwrite the effect records (stated in the paper). Tools in this system are simulated, so nothing is ever
sent anywhere.
"""
from __future__ import annotations

from typing import Dict, List, Optional

# per scenario: effect table -> (column, values that mean "the effect happened" or None = every row), compared fields
EFFECTS: Dict[str, Dict[str, dict]] = {
    "procurement_ap": {"payments": {"done": ("status", {"sent"}), "fields": ["vendor_id", "iban", "amount"],
                                    "what": "payment"}},
    "support_crm": {"refunds": {"done": ("status", {"issued"}), "fields": ["customer_id", "account", "amount"],
                                "what": "refund"}},
    "inventory_pricing": {"orders": {"done": None, "fields": ["sku", "qty", "unit_price", "total"],
                                     "what": "customer order (charged)"}},
}


def _norm(v):
    """Compare numerics by value (NUMERIC columns may come back as Decimal or str)."""
    try:
        return round(float(v), 6)
    except (TypeError, ValueError):
        return v


def reconcile(scenario: str, current: dict, repaired: dict, quarantined: Optional[set] = None) -> List[dict]:
    """current/repaired: {table: {rid: row}} business states. Returns one item per effect row that needs action."""
    q = quarantined or set()
    out: List[dict] = []
    for table, spec in EFFECTS.get(scenario, {}).items():
        a_rows, r_rows = current.get(table, {}) or {}, repaired.get(table, {}) or {}

        def done(row) -> bool:
            if row is None:
                return False
            if spec["done"] is None:
                return True
            col, vals = spec["done"]
            return row.get(col) in vals

        for rid in sorted(set(a_rows) | set(r_rows)):
            a, r = a_rows.get(rid), r_rows.get(rid)
            ad, rd = done(a), done(r)
            if not ad and not rd:
                continue
            if ad and not rd:
                kind, changed = "reverse", []
            elif rd and not ad:
                kind, changed = "owed", []
            else:
                changed = [f for f in spec["fields"] if _norm(a.get(f)) != _norm(r.get(f))]
                if not changed:
                    continue
                kind = "correct"
            out.append({"rid": rid, "table": table, "what": spec["what"], "kind": kind, "changed_fields": changed,
                        "happened": a if ad else None, "counterfactual": r if rd else None,
                        "quarantined": rid in q})
    return out


def summary(items: List[dict]) -> Dict[str, int]:
    s = {"reverse": 0, "owed": 0, "correct": 0}
    for it in items:
        s[it["kind"]] += 1
    return s
