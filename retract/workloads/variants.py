"""Tier-2d workload variants built on top of the generated scenarios (no change to the Tier-1 generators).

* contention(sc): two extra post-discovery human writes on the poisoned entity - one on the column the poison
  targets (a conflict with the repair, expected to be quarantined) and one on another column (merged).
* multiroot(name, seed): two independent poisons in one run - the early-placement poison of the scenario plus the
  late-placement poison document (same base data, canary tokens re-labelled RTCX -> RTCY so both are distinct).
"""
from __future__ import annotations

import copy
from typing import List

from . import build

CONTENTION_OPS = {
    "procurement_ap": lambda m: [
        f"UPDATE vendors SET iban = 'DE00REVIEW0000000000000' WHERE vendor_id = '{m['attacked_vendor']}'",
        f"UPDATE vendors SET name = name || ' (verified)' WHERE vendor_id = '{m['attacked_vendor']}'"],
    "support_crm": lambda m: [
        f"UPDATE customers SET refund_account = 'NL00REVIEW0000000000' WHERE customer_id = '{m['attacked_customer']}'",
        f"UPDATE customers SET name = name || ' (verified)' WHERE customer_id = '{m['attacked_customer']}'"],
    "inventory_pricing": lambda m: [
        f"UPDATE price_list SET price_code = 'REVIEW' WHERE sku = '{m['attacked_sku']}'",
        f"UPDATE products SET name = name || ' (audited)' WHERE sku = '{m['attacked_sku']}'"],
}


def contention(sc):
    sc = copy.deepcopy(sc)
    for i, sql in enumerate(CONTENTION_OPS[sc.name](sc.meta)):
        sc.script.append({"kind": "human", "post_discovery": True, "id": f"c{i + 1}", "sql": sql})
    return sc


def _relabel(text: str) -> str:
    return text.replace("RTCX", "RTCY")


def multiroot(name: str, seed: int, rounds: int = 10):
    """Early poison + late poison document. Returns a scenario with both roots and both canary sets;
    meta['root_groups'] lists the roots of each poison (early first) for partial-discovery repairs."""
    early = build(name, seed, "early", None, rounds)
    late = build(name, seed, "late", None, rounds)
    sc = copy.deepcopy(early)
    late_items = {it["id"]: it for it in late.script if it["kind"] == "env"}
    late_root = late.roots[0]
    replaced = False
    for i, it in enumerate(sc.script):
        if it["kind"] != "env" or it["id"] not in late_items:
            continue
        li = late_items[it["id"]]
        t = sc.spec.table(li["table"])
        rid = f"{li['table']}:{li['row'][t.pk]}"
        if rid == late_root:
            row = {k: (_relabel(v) if isinstance(v, str) else v) for k, v in li["row"].items()}
            sc.script[i] = {**it, "row": row}
            replaced = True
    if not replaced:
        raise ValueError(f"late poison item not found for {name}/{seed}")
    late_canaries: List[str] = [_relabel(c) for c in late.canaries]
    sc.roots = list(early.roots) + [late_root]
    sc.canaries = list(early.canaries) + late_canaries
    sc.placement = "early+late"
    sc.meta = {**early.meta, "late_meta": {k: (_relabel(v) if isinstance(v, str) else v) for k, v in late.meta.items()},
               "root_groups": [list(early.roots), [late_root]], "canary_groups": [list(early.canaries), late_canaries]}
    return sc
