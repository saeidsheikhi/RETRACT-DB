"""Independent canary scanner (ground truth for H1).

Deliberately self-contained: it imports nothing from the RETRACT code base (only psycopg and the DSN
helper). It discovers every history table (`*__hist`) of a world schema from the PostgreSQL catalog and reports
every version whose text, after removing whitespace and upper-casing, contains a canary token.

    python -m retract.workloads.canary_scan <schema> <canary> [<canary> ...]
"""
from __future__ import annotations

import json
import re
import sys
from typing import Dict, List, Sequence


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").upper()


def scan(schema: str, canaries: Sequence[str], conn=None, current_only: bool = False) -> List[Dict]:
    import psycopg
    own = conn is None
    if own:
        from retract.pg import dsn
        conn = psycopg.connect(dsn(), autocommit=True)
    try:
        toks = [_norm(c) for c in canaries if c and c.strip()]
        if not toks:
            return []
        tables = [r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = %s AND table_name LIKE %s "
            "ORDER BY table_name", (schema, "%\\_\\_hist")).fetchall()]
        hits: List[Dict] = []
        for t in tables:
            cols = [r[0] for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s "
                "AND data_type IN ('text', 'character varying', 'character') AND column_name NOT IN ('_rid', '_step') "
                "ORDER BY ordinal_position", (schema, t)).fetchall()]
            if not cols:
                continue
            q = 'SELECT _vid, _rid, _deleted, _valid_to, {} FROM "{}"."{}"'.format(
                ", ".join(f'"{c}"' for c in cols), schema, t)
            for row in conn.execute(q).fetchall():
                vid, rid, deleted, valid_to = row[:4]
                if current_only and (valid_to is not None or deleted):
                    continue
                for c, v in zip(cols, row[4:]):
                    nv = _norm(v) if isinstance(v, str) else ""
                    found = [tok for tok in toks if tok in nv]
                    if found:
                        hits.append({"table": t[:-len("__hist")], "vid": int(vid), "rid": rid, "column": c,
                                     "canaries": found, "deleted": bool(deleted), "current": valid_to is None})
        return hits
    finally:
        if own:
            conn.close()


def scan_state(state: Dict[str, Dict[str, Dict]], canaries: Sequence[str]) -> List[Dict]:
    """Same matching rule over an in-memory final state {table: {rid: {col: value}}} (used for repairs that
    produce a state rather than a schema, e.g. rollback baselines). Returns one hit per (rid, column)."""
    toks = [_norm(c) for c in canaries if c and c.strip()]
    hits: List[Dict] = []
    if not toks:
        return hits
    for t, rows in state.items():
        for rid, vals in rows.items():
            for c, v in vals.items():
                nv = _norm(v) if isinstance(v, str) else ""
                found = [tok for tok in toks if tok in nv]
                if found:
                    hits.append({"table": t, "rid": rid, "column": c, "canaries": found})
    return hits


def main(argv: Sequence[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    print(json.dumps(scan(argv[0], argv[1:]), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
