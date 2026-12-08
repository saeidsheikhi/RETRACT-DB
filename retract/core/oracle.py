"""Counterfactual oracle: execute the masked world (E') and its cache-bypass repetition (E''), and compute the
true cone C* with unstable-version exclusion.

C* = versions of the actual history whose counterpart in E' - same (table, _rid, producing step identity,
ordinal of the version among that step's versions of the row) - is missing or differs in column values.
A version is *unstable* if its counterparts in E' and E'' differ (or exist in only one of them).
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Set, Tuple

from ..agents.harness import Executor, LivePolicy
from ..db.world import World
from .cones import VersionInfo, version_index

Key = Tuple[str, str, str, int]


def keyed(V: Dict[int, VersionInfo]) -> Dict[Key, VersionInfo]:
    out: Dict[Key, VersionInfo] = {}
    count: Dict[Tuple[str, str, str], int] = {}
    for vid in sorted(V):
        v = V[vid]
        k3 = (v.table, v.rid, v.step)
        n = count.get(k3, 0)
        count[k3] = n + 1
        out[(v.table, v.rid, v.step, n)] = v
    return out


def _same(a: Optional[VersionInfo], b: Optional[VersionInfo]) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return a.deleted == b.deleted and a.values == b.values


def cstar(actual: Dict[int, VersionInfo], eprime: Dict[int, VersionInfo],
          edprime: Optional[Dict[int, VersionInfo]] = None, root_rids: Iterable[str] = ()) -> dict:
    ka, k1 = keyed(actual), keyed(eprime)
    k2 = keyed(edprime) if edprime is not None else None
    roots = set(root_rids)
    star: Set[int] = set()
    unstable: Set[int] = set()
    for key, v in ka.items():
        if v.rid in roots:
            continue
        c1 = k1.get(key)
        if not _same(v, c1):
            star.add(v.vid)
        if k2 is not None and not _same(c1, k2.get(key)):
            unstable.add(v.vid)
    # omissions: versions in E' with no counterpart in the actual history (cone cannot contain them)
    omissions = [key for key in k1 if key not in ka and key[1] not in roots]
    return {"cstar": star, "unstable": unstable, "n_omissions": len(omissions),
            "omission_examples": [list(k) for k in omissions[:10]]}


def execute_world(scenario, llm, schema: str, world_kind: str, masks: Iterable[str] = (),
                  cache_policy: str = "use", seed: Optional[int] = None, **kw) -> Tuple[World, Executor]:
    w = World.create(schema, scenario.spec)
    ex = Executor(w, scenario, llm, world_kind, seed=scenario.seed if seed is None else seed, masks=set(masks),
                  policy=LivePolicy(cache_policy), **kw)
    ex.run()
    return w, ex


def precision_recall(cone: Set[int], star: Set[int], unstable: Set[int], roots: Set[int]) -> dict:
    c = set(cone) - set(roots) - set(unstable)
    s = set(star) - set(roots) - set(unstable)
    tp = len(c & s)
    return {"precision": (tp / len(c)) if c else None, "recall": (tp / len(s)) if s else None,
            "tp": tp, "cone": len(c), "cstar": len(s), "missed": sorted(s - c)[:50]}
