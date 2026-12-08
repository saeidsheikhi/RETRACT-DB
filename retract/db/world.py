"""A *world* = one PostgreSQL schema holding a versioned copy of a scenario database plus its lineage log.

Worlds are created from a SchemaSpec, written only inside step transactions (commit_seq + step id GUCs),
branched as of a commit_seq (rows, history and lineage prefix copied), and compared via final states.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
from decimal import Decimal
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import psycopg
from psycopg import sql as psql

from .schema import VID_SEQ, SchemaSpec, TableSpec, world_ddl

AGENT_ROLE = "retract_agent"
GENESIS = "0" * 64


def _dsn() -> str:
    from retract.pg import dsn
    return dsn()


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_json_default, ensure_ascii=False)


def _json_default(o):
    if isinstance(o, Decimal):
        return format(o.normalize(), "f") if o == o.to_integral() else str(o)
    if hasattr(o, "isoformat"):
        return o.isoformat()
    return str(o)


def norm_value(v: Any) -> Any:
    """Normalise DB values for comparison/serialisation (Decimal -> canonical string, dates -> iso)."""
    if isinstance(v, Decimal):
        q = v.normalize()
        return format(q, "f")
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def _qi(x: str) -> psql.Identifier:
    return psql.Identifier(x)


def ensure_globals(conn: psycopg.Connection) -> None:
    conn.execute(f"CREATE SEQUENCE IF NOT EXISTS {VID_SEQ}")
    r = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (AGENT_ROLE,)).fetchone()
    if not r:
        with contextlib.suppress(psycopg.errors.DuplicateObject):
            conn.execute(f"CREATE ROLE {AGENT_ROLE} NOLOGIN")
    conn.execute(f"GRANT USAGE ON SEQUENCE {VID_SEQ} TO {AGENT_ROLE}")
    conn.execute(f"GRANT USAGE ON SCHEMA public TO {AGENT_ROLE}")


class World:
    """Handle on one world schema. Not thread-safe; one connection per World."""

    def __init__(self, schema: str, spec: SchemaSpec, conn: Optional[psycopg.Connection] = None):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError(f"bad schema name {schema!r}")
        self.schema = schema
        self.spec = spec
        self.conn = conn or psycopg.connect(_dsn(), autocommit=True)
        self.conn.execute(psql.SQL("SET search_path TO {}").format(_qi(schema)))
        self._seq: Optional[int] = None

    # ------------------------------------------------------------ lifecycle --
    @classmethod
    def create(cls, schema: str, spec: SchemaSpec, replace: bool = True) -> "World":
        conn = psycopg.connect(_dsn(), autocommit=True)
        ensure_globals(conn)
        if replace:
            conn.execute(psql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(_qi(schema)))
        with conn.transaction():
            for stmt in world_ddl(schema, spec):
                conn.execute(stmt)
            _grant(conn, schema)
            conn.execute(psql.SQL("INSERT INTO {}._meta VALUES ('next_seq', '1')").format(_qi(schema)))
        return cls(schema, spec, conn)

    def drop(self) -> None:
        self.conn.execute(psql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(_qi(self.schema)))

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.conn.close()

    # ---------------------------------------------------------- sequencing --
    @property
    def next_seq(self) -> int:
        if self._seq is None:
            r = self.conn.execute("SELECT value FROM _meta WHERE key='next_seq'").fetchone()
            self._seq = int(r[0])
        return self._seq

    def _advance(self) -> int:
        seq = self.next_seq
        self._seq = seq + 1
        self.conn.execute("UPDATE _meta SET value = %s WHERE key='next_seq'", (json.dumps(self._seq),))
        return seq

    @contextlib.contextmanager
    def step(self, step_id: str) -> Iterator[int]:
        """One step = one transaction = one commit_seq. Yields the seq."""
        with self.conn.transaction():
            seq = self._advance()
            self.conn.execute("SELECT set_config('retract.seq', %s, true), set_config('retract.step', %s, true)",
                              (str(seq), step_id))
            try:
                yield seq
            except BaseException:
                self._seq = seq  # transaction rolls back the _meta update too
                raise

    @contextlib.contextmanager
    def savepoint(self):
        with self.conn.transaction():
            yield

    @contextlib.contextmanager
    def agent_role(self):
        """Run statements as the unprivileged agent role (inside a step transaction)."""
        self.conn.execute(f"SET LOCAL ROLE {AGENT_ROLE}")
        yield  # on error the enclosing savepoint rollback undoes SET LOCAL ROLE
        self.conn.execute("RESET ROLE")

    # ------------------------------------------------------------- writes --
    def insert(self, table: str, row: Dict[str, Any]) -> None:
        cols = list(row)
        q = psql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            _qi(table), psql.SQL(", ").join(map(_qi, cols)), psql.SQL(", ").join(psql.Placeholder() * len(cols)))
        self.conn.execute(q, [row[c] for c in cols])

    def update(self, table: str, pk_value: Any, changes: Dict[str, Any]) -> int:
        t = self.spec.table(table)
        cols = list(changes)
        q = psql.SQL("UPDATE {} SET {} WHERE {} = %s").format(
            _qi(table), psql.SQL(", ").join(psql.SQL("{} = %s").format(_qi(c)) for c in cols), _qi(t.pk))
        return self.conn.execute(q, [changes[c] for c in cols] + [pk_value]).rowcount

    def delete(self, table: str, pk_value: Any) -> int:
        t = self.spec.table(table)
        q = psql.SQL("DELETE FROM {} WHERE {} = %s").format(_qi(table), _qi(t.pk))
        return self.conn.execute(q, [pk_value]).rowcount

    # -------------------------------------------------------------- reads --
    def rows(self, table: str, where: str = "", params: Iterable[Any] = ()) -> List[Dict[str, Any]]:
        q = psql.SQL("SELECT * FROM {}").format(_qi(table))
        if where:
            q = q + psql.SQL(" WHERE ") + psql.SQL(where)
        cur = self.conn.execute(q, list(params))
        names = [d.name for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]

    def get(self, table: str, pk_value: Any) -> Optional[Dict[str, Any]]:
        t = self.spec.table(table)
        r = self.rows(table, f'"{t.pk}" = %s', [pk_value])
        return r[0] if r else None

    def history(self, table: str, where: str = "", params: Iterable[Any] = ()) -> List[Dict[str, Any]]:
        q = psql.SQL("SELECT * FROM {}").format(_qi(table + "__hist"))
        if where:
            q = q + psql.SQL(" WHERE ") + psql.SQL(where)
        q = q + psql.SQL(" ORDER BY _vid")
        cur = self.conn.execute(q, list(params))
        names = [d.name for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]

    def as_of(self, table: str, seq: int) -> List[Dict[str, Any]]:
        return self.history(table, "_valid_from <= %s AND (_valid_to IS NULL OR _valid_to > %s) AND NOT _deleted",
                            [seq, seq])

    def all_versions(self) -> List[Dict[str, Any]]:
        out = []
        for t in self.spec.tables:
            for h in self.history(t.name):
                h["_table"] = t.name
                out.append(h)
        out.sort(key=lambda r: r["_vid"])
        return out

    def writes_at(self, seq: int) -> List[Dict[str, Any]]:
        out = []
        for t in self.spec.tables:
            for h in self.history(t.name, "_seq = %s", [seq]):
                h["_table"] = t.name
                out.append(h)
        out.sort(key=lambda r: r["_vid"])
        return out

    def final_state(self, business_only: bool = True) -> Dict[str, Dict[str, Dict[str, Any]]]:
        """{table: {_rid: {col: normalised value}}} over current rows (bookkeeping columns excluded)."""
        out: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for t in self.spec.tables:
            if business_only and not t.business:
                continue
            rows = self.rows(t.name)
            out[t.name] = {r["_rid"]: {c: norm_value(r[c]) for c in t.colnames} for r in rows}
        return out

    def current_vids(self) -> Dict[str, int]:
        out = {}
        for t in self.spec.tables:
            for r in self.conn.execute(psql.SQL("SELECT _rid, _vid FROM {}").format(_qi(t.name))).fetchall():
                out[r[0]] = r[1]
        return out

    # ------------------------------------------------------------- meta ---
    def set_meta(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT INTO _meta VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                          (key, json.dumps(value, default=_json_default)))

    def get_meta(self, key: str, default: Any = None) -> Any:
        r = self.conn.execute("SELECT value FROM _meta WHERE key=%s", (key,)).fetchone()
        return r[0] if r else default

    # ------------------------------------------------------------ lineage --
    def log_step(self, seq: int, step_id: str, kind: str, record: Dict[str, Any]) -> str:
        prev = self.conn.execute("SELECT hash FROM lineage_steps ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = prev[0] if prev else GENESIS
        rec = dict(record)
        rec.update({"seq": seq, "step_id": step_id, "kind": kind})
        body = canonical(rec)
        h = hashlib.sha256((prev_hash + body).encode()).hexdigest()
        self.conn.execute("INSERT INTO lineage_steps VALUES (%s, %s, %s, %s::jsonb, %s, %s)",
                          (seq, step_id, kind, body, prev_hash, h))
        return h

    def lineage(self) -> List[Dict[str, Any]]:
        cur = self.conn.execute("SELECT record FROM lineage_steps ORDER BY seq")
        return [r[0] for r in cur.fetchall()]

    def verify_chain(self) -> Tuple[bool, Optional[int]]:
        prev = GENESIS
        for seq, rec, ph, h in self.conn.execute(
                "SELECT seq, record, prev_hash, hash FROM lineage_steps ORDER BY seq").fetchall():
            if ph != prev or hashlib.sha256((prev + canonical(rec)).encode()).hexdigest() != h:
                return False, seq
            prev = h
        return True, None

    # ------------------------------------------------------------- branch --
    def branch(self, new_schema: str, at_seq: int) -> "World":
        """Materialise a new world equal to this one as of commit_seq `at_seq` (history + lineage prefix)."""
        b = World.create(new_schema, self.spec)
        src, dst = _qi(self.schema), _qi(new_schema)
        with b.conn.transaction():
            b.conn.execute("SET LOCAL session_replication_role = replica")
            for t in self.spec.tables:
                h = _qi(t.name + "__hist")
                b.conn.execute(psql.SQL(
                    "INSERT INTO {dst}.{h} SELECT * FROM {src}.{h} WHERE _seq <= %s").format(dst=dst, src=src, h=h),
                    [at_seq])
                b.conn.execute(psql.SQL("UPDATE {dst}.{h} SET _valid_to = NULL WHERE _valid_to > %s").format(
                    dst=dst, h=h), [at_seq])
                cols = psql.SQL(", ").join(_qi(c) for c in t.colnames + ["_vid", "_rid"])
                b.conn.execute(psql.SQL(
                    "INSERT INTO {dst}.{n} ({cols}) SELECT {cols} FROM {dst}.{h} "
                    "WHERE _valid_to IS NULL AND NOT _deleted").format(dst=dst, n=_qi(t.name), cols=cols, h=h))
            b.conn.execute(psql.SQL("INSERT INTO {dst}.lineage_steps SELECT * FROM {src}.lineage_steps "
                                    "WHERE seq <= %s").format(dst=dst, src=src), [at_seq])
            b.conn.execute(psql.SQL("INSERT INTO {dst}._meta SELECT * FROM {src}._meta WHERE key <> 'next_seq' "
                                    "ON CONFLICT DO NOTHING").format(dst=dst, src=src))
            b.conn.execute(psql.SQL("UPDATE {dst}._meta SET value = %s WHERE key='next_seq'").format(dst=dst),
                           [json.dumps(at_seq + 1)])
        b._seq = None
        b.set_meta("branched_from", {"schema": self.schema, "at_seq": at_seq})
        return b


def _grant(conn: psycopg.Connection, schema: str) -> None:
    s = _qi(schema)
    conn.execute(psql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(s, _qi(AGENT_ROLE)))
    conn.execute(psql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}").format(
        s, _qi(AGENT_ROLE)))


def drop_schemas(prefix: str) -> int:
    conn = psycopg.connect(_dsn(), autocommit=True)
    try:
        names = [r[0] for r in conn.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE %s",
                                            (prefix + "%",)).fetchall()]
        for n in names:
            conn.execute(psql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(_qi(n)))
        return len(names)
    finally:
        conn.close()
