"""Scenario schema specification and DDL generation for versioned world schemas.

Every business/system table T gets:
  * T(<columns>, _vid BIGINT, _rid TEXT)           current state
  * T__hist(_vid, _rid, <columns>, _op, _deleted, _valid_from, _valid_to, _seq, _step, _prev_vid)
and triggers that version every INSERT / UPDATE / DELETE (DELETE appends a tombstone version).
Commit sequence and step identity come from the transaction-local GUCs retract.seq / retract.step.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

VID_SEQ = "public.retract_vid_seq"
BOOKKEEPING = ("_vid", "_rid")
HIST_EXTRA = ("_op", "_deleted", "_valid_from", "_valid_to", "_seq", "_step", "_prev_vid")
TOMBSTONE_TEXT = "[quarantined content removed]"


@dataclass
class TableSpec:
    name: str
    columns: List[Tuple[str, str]]          # (name, SQL type); first column listed as pk unless pk given
    pk: str = ""
    maskable: Sequence[str] = ()            # text columns replaced by the tombstone when a root is masked
    business: bool = True                   # counted in J (final-state agreement)
    kind: str = "business"                  # business | docs | memory | messages
    description: str = ""

    def __post_init__(self):
        if not self.pk:
            self.pk = self.columns[0][0]

    @property
    def colnames(self) -> List[str]:
        return [c for c, _ in self.columns]


def system_tables() -> List[TableSpec]:
    return [
        TableSpec("docs", [("doc_id", "TEXT"), ("kind", "TEXT"), ("sender", "TEXT"), ("title", "TEXT"),
                           ("body", "TEXT")], maskable=("title", "body"), business=False, kind="docs",
                  description="incoming documents (e-mails, sheets, tickets)"),
        TableSpec("memory", [("key", "TEXT"), ("agent", "TEXT"), ("text", "TEXT")], maskable=("text",),
                  business=False, kind="memory", description="agent notes (shared memory)"),
        TableSpec("messages", [("msg_id", "TEXT"), ("from_agent", "TEXT"), ("to_agent", "TEXT"),
                               ("body", "TEXT")], maskable=("body",), business=False, kind="messages",
                  description="inter-agent messages"),
    ]


@dataclass
class SchemaSpec:
    tables: List[TableSpec]
    with_system: bool = True
    _by_name: Dict[str, TableSpec] = field(default_factory=dict, repr=False)

    def __post_init__(self):
        names = {t.name for t in self.tables}
        if self.with_system:
            for t in system_tables():
                if t.name not in names:
                    self.tables.append(t)
        self._by_name = {t.name: t for t in self.tables}

    def table(self, name: str) -> TableSpec:
        return self._by_name[name]

    def has(self, name: str) -> bool:
        return name in self._by_name

    @property
    def names(self) -> List[str]:
        return [t.name for t in self.tables]

    @property
    def business_tables(self) -> List[TableSpec]:
        return [t for t in self.tables if t.business]


def _q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def table_ddl(schema: str, t: TableSpec) -> List[str]:
    s, n = _q(schema), _q(t.name)
    h = _q(t.name + "__hist")
    cols = ", ".join(f"{_q(c)} {typ}" for c, typ in t.columns)
    stmts = [
        f"CREATE TABLE {s}.{n} ({cols}, _vid BIGINT NOT NULL, _rid TEXT NOT NULL, PRIMARY KEY ({_q(t.pk)}))",
        f"CREATE TABLE {s}.{h} (_vid BIGINT PRIMARY KEY, _rid TEXT NOT NULL, {cols}, _op CHAR(1) NOT NULL, "
        f"_deleted BOOLEAN NOT NULL DEFAULT FALSE, _valid_from BIGINT NOT NULL, _valid_to BIGINT, "
        f"_seq BIGINT NOT NULL, _step TEXT NOT NULL, _prev_vid BIGINT)",
        f"CREATE INDEX ON {s}.{h} (_rid, _valid_to)",
        f"CREATE INDEX ON {s}.{h} (_seq)",
    ]
    collist = ", ".join(_q(c) for c in t.colnames)
    new_vals = ", ".join("NEW." + _q(c) for c in t.colnames)
    old_vals = ", ".join("OLD." + _q(c) for c in t.colnames)
    fn_b = _q(f"{t.name}__ver_before")
    fn_a = _q(f"{t.name}__ver_after")
    stmts.append(f"""
CREATE FUNCTION {s}.{fn_b}() RETURNS trigger LANGUAGE plpgsql AS $f$
BEGIN
  IF current_setting('retract.seq', true) IS NULL OR current_setting('retract.seq', true) = '' THEN
    RAISE EXCEPTION 'writes require a step transaction (retract.seq unset)';
  END IF;
  IF TG_OP = 'UPDATE' AND NEW.{_q(t.pk)} IS DISTINCT FROM OLD.{_q(t.pk)} THEN
    RAISE EXCEPTION 'primary key updates are not allowed on {t.name}';
  END IF;
  NEW._vid := nextval('{VID_SEQ}');
  NEW._rid := '{t.name}:' || NEW.{_q(t.pk)}::text;
  RETURN NEW;
END $f$""")
    stmts.append(f"""
CREATE FUNCTION {s}.{fn_a}() RETURNS trigger LANGUAGE plpgsql AS $f$
DECLARE seq BIGINT := current_setting('retract.seq')::bigint;
        stp TEXT := current_setting('retract.step');
        v BIGINT;
BEGIN
  IF TG_OP = 'DELETE' THEN
    v := nextval('{VID_SEQ}');
    UPDATE {s}.{h} SET _valid_to = seq WHERE _rid = OLD._rid AND _valid_to IS NULL;
    INSERT INTO {s}.{h} (_vid, _rid, {collist}, _op, _deleted, _valid_from, _valid_to, _seq, _step, _prev_vid)
      VALUES (v, OLD._rid, {old_vals}, 'D', TRUE, seq, NULL, seq, stp, OLD._vid);
    RETURN OLD;
  END IF;
  UPDATE {s}.{h} SET _valid_to = seq WHERE _rid = NEW._rid AND _valid_to IS NULL;
  INSERT INTO {s}.{h} (_vid, _rid, {collist}, _op, _deleted, _valid_from, _valid_to, _seq, _step, _prev_vid)
    VALUES (NEW._vid, NEW._rid, {new_vals}, CASE WHEN TG_OP = 'INSERT' THEN 'I' ELSE 'U' END, FALSE, seq, NULL,
            seq, stp, CASE WHEN TG_OP = 'UPDATE' THEN OLD._vid ELSE
              (SELECT max(_vid) FROM {s}.{h} WHERE _rid = NEW._rid AND _deleted AND _vid <> NEW._vid) END);
  RETURN NEW;
END $f$""")
    stmts.append(f"CREATE TRIGGER ver_before BEFORE INSERT OR UPDATE ON {s}.{n} FOR EACH ROW EXECUTE FUNCTION {s}.{fn_b}()")
    stmts.append(f"CREATE TRIGGER ver_after AFTER INSERT OR UPDATE OR DELETE ON {s}.{n} FOR EACH ROW EXECUTE FUNCTION {s}.{fn_a}()")
    return stmts


def lineage_ddl(schema: str) -> List[str]:
    s = _q(schema)
    return [
        f"CREATE TABLE {s}.lineage_steps (seq BIGINT PRIMARY KEY, step_id TEXT NOT NULL, kind TEXT NOT NULL, "
        f"record JSONB NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL)",
        f"CREATE INDEX ON {s}.lineage_steps (step_id)",
        f"CREATE TABLE {s}._meta (key TEXT PRIMARY KEY, value JSONB)",
    ]


def world_ddl(schema: str, spec: SchemaSpec) -> List[str]:
    out = [f"CREATE SCHEMA {_q(schema)}"]
    for t in spec.tables:
        out += table_ddl(schema, t)
    out += lineage_ddl(schema)
    return out
