"""Pure metric helpers used by the evaluation runner (definitions follow prereg.json metric_definitions)."""
from __future__ import annotations

import json
import statistics
from typing import Dict, Iterable, List, Optional, Set

State = Dict[str, Dict[str, Dict]]


def state_items(state: State, tables: Optional[Iterable[str]] = None) -> Set[tuple]:
    keep = set(tables) if tables is not None else None
    return {(t, rid, json.dumps(v, sort_keys=True, default=str)) for t, rows in state.items()
            if keep is None or t in keep for rid, v in rows.items()}


def jaccard(a: State, b: State) -> float:
    """Row-level Jaccard over final states, rows keyed by (table, _rid, business column values)."""
    sa, sb = state_items(a), state_items(b)
    u = sa | sb
    return len(sa & sb) / len(u) if u else 1.0


def diff_rids(a: State, b: State) -> Set[str]:
    out: Set[str] = set()
    for t in set(a) | set(b):
        ra, rb = a.get(t, {}), b.get(t, {})
        out |= {r for r in set(ra) | set(rb) if ra.get(r) != rb.get(r)}
    return out


def legit_preserved(actual: State, current_vids: Dict[str, int], cstar: Set[int], repaired: State) -> Optional[float]:
    """Fraction of actual final-state rows whose current version is outside C* that are identical in `repaired`."""
    legit = [(t, rid) for t, rows in actual.items() for rid in rows if current_vids.get(rid) not in cstar]
    if not legit:
        return None
    same = sum(1 for t, rid in legit if repaired.get(t, {}).get(rid) == actual[t][rid])
    return same / len(legit)


def residual_rows(hits: List[dict], roots: Iterable[str]) -> Dict[str, int]:
    rids = {h["rid"] for h in hits}
    rs = set(roots)
    return {"all": len(rids), "nonroot": len(rids - rs)}


def pr(flagged: Set[int], star: Set[int], unstable: Set[int], roots: Set[int]) -> dict:
    c = set(flagged) - set(roots) - set(unstable)
    s = set(star) - set(roots) - set(unstable)
    tp = len(c & s)
    return {"precision": (tp / len(c)) if c else None, "recall": (tp / len(s)) if s else None,
            "tp": tp, "n_flagged": len(c), "n_cstar": len(s)}


def median_or_none(xs: List[float]) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def r4(x):
    return None if x is None else round(float(x), 6)
