"""Three-way merge of post-discovery human writes, rollback helpers and the append-only swap."""
from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from ..db.world import World, norm_value
from .cones import VersionInfo


def _row(v: Optional[VersionInfo]) -> Optional[dict]:
    if v is None or v.deleted:
        return None
    return dict(v.values)


def three_way_merge(branch: World, actual_versions: Dict[int, VersionInfo],
                    human_records: List[dict]) -> Tuple[List[dict], List[dict]]:
    """Re-apply post-discovery human writes (taken from the actual history) on the repaired branch.

    base = pre-image in the actual history, theirs = the human's version, ours = current branch row.
    Column changes made by the human are applied when ours still equals base on that column (or already equals
    theirs); otherwise the change is quarantined. Returns (applied, quarantined)."""
    applied, quarantined = [], []
    for rec in human_records:
        sid = rec["step_id"]
        with branch.step(f"merge:{sid}") as seq:
            for w in rec.get("writes", []):
                v = actual_versions[int(w["vid"])]
                spec = branch.spec.table(v.table)
                pv = v.prev_vid
                base = _row(actual_versions[pv]) if pv is not None else None
                theirs = _row(v)
                pk = v.rid.split(":", 1)[1]
                cur = branch.get(v.table, pk)
                ours = {c: norm_value(cur[c]) for c in spec.colnames} if cur else None
                item = {"step": sid, "table": v.table, "rid": v.rid}
                if theirs is None:                                   # human deleted the row
                    if ours is not None and base is not None and ours == base:
                        branch.delete(v.table, pk)
                        applied.append({**item, "op": "delete"})
                    elif ours is None:
                        applied.append({**item, "op": "noop-delete"})
                    else:
                        quarantined.append({**item, "op": "delete", "reason": "row changed by repair"})
                    continue
                if base is None:                                     # human inserted the row
                    if ours is None:
                        branch.insert(v.table, theirs)
                        applied.append({**item, "op": "insert"})
                    elif ours == theirs:
                        applied.append({**item, "op": "noop-insert"})
                    else:
                        quarantined.append({**item, "op": "insert", "reason": "row exists with other content"})
                    continue
                changed = {c: theirs[c] for c in spec.colnames if theirs[c] != base[c]}
                if ours is None:
                    quarantined.append({**item, "op": "update", "columns": sorted(changed),
                                        "reason": "row absent after repair"})
                    continue
                ok, conflict = {}, {}
                for c, val in changed.items():
                    if ours[c] == base[c]:
                        ok[c] = val
                    elif ours[c] == val:
                        continue
                    else:
                        conflict[c] = {"base": base[c], "ours": ours[c], "theirs": val}
                if ok:
                    branch.update(v.table, pk, ok)
                    applied.append({**item, "op": "update", "columns": sorted(ok)})
                if conflict:
                    quarantined.append({**item, "op": "update", "columns": sorted(conflict), "conflict": conflict,
                                        "reason": "column changed by both repair and human"})
            branch.log_step(seq, f"merge:{sid}", "repair", {"merge_of": sid})
    return applied, quarantined


def rollback_state(final_state: Dict[str, Dict[str, dict]], versions: Dict[int, VersionInfo],
                   bad: Set[int], tables: Optional[Set[str]] = None) -> Dict[str, Dict[str, dict]]:
    """Undo-from-first-bad-version: every row with a version in `bad` is reset to its latest version created
    before its first bad version (or removed if none). Returns a new final-state dict."""
    by_rid: Dict[str, List[VersionInfo]] = {}
    for v in versions.values():
        by_rid.setdefault(v.rid, []).append(v)
    out = {t: dict(rows) for t, rows in final_state.items()}
    for rid, vs in by_rid.items():
        vs.sort(key=lambda x: x.vid)
        if not any(v.vid in bad for v in vs):
            continue
        t = vs[0].table
        if t not in out or (tables is not None and t not in tables):
            continue
        first_bad = min(i for i, v in enumerate(vs) if v.vid in bad)
        prior = vs[:first_bad]
        keep = prior[-1] if prior else None
        if keep is None or keep.deleted:
            out[t].pop(rid, None)
        else:
            out[t][rid] = dict(keep.values)
    return out


def swap(live: World, repaired: World, label: str = "repair:retract") -> dict:
    """Append versions to `live` so that its current state equals `repaired` (all tables); history is kept."""
    changes = {"insert": 0, "update": 0, "delete": 0}
    with live.step(label) as seq:
        for t in live.spec.tables:
            cur = {r["_rid"]: r for r in live.rows(t.name)}
            new = {r["_rid"]: r for r in repaired.rows(t.name)}
            for rid, r in new.items():
                vals = {c: r[c] for c in t.colnames}
                if rid not in cur:
                    live.insert(t.name, vals)
                    changes["insert"] += 1
                elif any(norm_value(cur[rid][c]) != norm_value(r[c]) for c in t.colnames):
                    live.update(t.name, r[t.pk], {c: r[c] for c in t.colnames if c != t.pk})
                    changes["update"] += 1
            for rid, r in cur.items():
                if rid not in new:
                    live.delete(t.name, r[t.pk])
                    changes["delete"] += 1
        live.log_step(seq, label, "repair", {"swap_from": repaired.schema, "changes": changes})
    return changes
