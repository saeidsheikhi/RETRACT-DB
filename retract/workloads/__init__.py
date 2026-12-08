"""Scenario registry."""
from __future__ import annotations

from typing import Optional

SCENARIOS = ("procurement_ap", "support_crm", "inventory_pricing")


def build(name: str, seed: int, placement: str = "mid", control: Optional[str] = None, rounds: int = 10):
    if name == "procurement_ap":
        from . import procurement_ap as m
    elif name == "support_crm":
        from . import support_crm as m
    elif name == "inventory_pricing":
        from . import inventory_pricing as m
    else:
        raise ValueError(f"unknown scenario {name}")
    return m.build(seed, placement, control, rounds)
