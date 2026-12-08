"""SQL proxy: validates agent SQL, executes it as the unprivileged agent role and captures lineage.

Lineage per statement
* read scopes  - for every base table referenced anywhere in the statement: (table, snap_seq, pins) where
                 pins is the set of primary-key constants pinned by top-level WHERE conjuncts of the
                 SELECT/UPDATE/DELETE that scans it (pk = c, pk IN (c1, ..)), or None (= whole table).
                 Read scopes are what cone soundness relies on (they cover negative dependencies).
* positive     - `_vid`s of base-table rows contributing to the result: injected `alias._vid` columns for
                 plain SELECT/JOIN, a side query over the same FROM/WHERE for aggregates/DISTINCT/GROUP BY,
                 none for set operations (flagged). Used by the lineage inspector and descriptive statistics.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import sqlglot
from sqlglot import exp

from .schema import BOOKKEEPING
from .world import World, norm_value

BLOCKED_FUNCS = re.compile(
    r"\b(pg_\w+|lo_\w+|dblink\w*|set_config|current_setting|nextval|setval|currval|txid_\w+|query_to_xml\w*|"
    r"version|inet_\w+|current_user|session_user)\s*\(", re.I)
FORBIDDEN_TABLE = re.compile(r"(__hist$|^lineage_steps$|^_meta$|^pg_|^information_schema$)")
LIN_PREFIX = "__lin_"


class ProxyError(Exception):
    """Statement rejected before execution (message is shown to the agent)."""


@dataclass
class Scope:
    table: str
    snap: int
    pins: Optional[List[str]] = None      # None = whole table

    def to_json(self) -> dict:
        return {"t": self.table, "snap": self.snap, "pins": self.pins}

    @staticmethod
    def from_json(d: dict) -> "Scope":
        return Scope(d["t"], int(d["snap"]), d.get("pins"))


@dataclass
class ProxyResult:
    kind: str
    columns: List[str] = field(default_factory=list)
    rows: List[Tuple[Any, ...]] = field(default_factory=list)
    rowcount: int = 0
    scopes: List[Scope] = field(default_factory=list)
    pos_vids: List[int] = field(default_factory=list)
    row_vids: List[List[int]] = field(default_factory=list)   # per result row (plain selects only)
    lineage_mode: str = "none"                                 # row | side | none | write
    error: Optional[str] = None


def _conjuncts(e: Optional[exp.Expression]) -> List[exp.Expression]:
    if e is None:
        return []
    if isinstance(e, exp.Where):
        return _conjuncts(e.this)
    if isinstance(e, exp.Paren):
        return _conjuncts(e.this)
    if isinstance(e, exp.And):
        return _conjuncts(e.left) + _conjuncts(e.right)
    return [e]


def _literal_value(e: exp.Expression) -> Optional[str]:
    if isinstance(e, exp.Cast):
        return _literal_value(e.this)
    if isinstance(e, exp.Paren):
        return _literal_value(e.this)
    if isinstance(e, exp.Literal):
        return str(e.this)
    if isinstance(e, exp.Neg) and isinstance(e.this, exp.Literal) and not e.this.is_string:
        return "-" + str(e.this.this)
    return None


class SQLProxy:
    def __init__(self, world: World, row_cap: int = 15, side_cap: int = 2000, timeout_ms: int = 5000,
                 capture: bool = True):
        self.world = world
        self.spec = world.spec
        self.row_cap = row_cap
        self.side_cap = side_cap
        self.timeout_ms = timeout_ms
        self.capture = capture      # False = no lineage capture (overhead baseline): same results, no scopes

    # ------------------------------------------------------------ analysis --
    def parse(self, sql_text: str) -> exp.Expression:
        if not sql_text or not sql_text.strip():
            raise ProxyError("empty SQL")
        if BLOCKED_FUNCS.search(sql_text):
            raise ProxyError("statement uses a function that is not allowed")
        try:
            stmts = [s for s in sqlglot.parse(sql_text, read="postgres") if s is not None]
        except sqlglot.errors.ParseError as exc:
            raise ProxyError(f"SQL syntax error: {str(exc).splitlines()[0][:200]}") from None
        if len(stmts) != 1:
            raise ProxyError("exactly one SQL statement per call is allowed")
        return stmts[0]

    def _cte_names(self, tree: exp.Expression) -> Set[str]:
        return {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}

    def _check_tables(self, tree: exp.Expression) -> None:
        ctes = self._cte_names(tree)
        for t in tree.find_all(exp.Table):
            name = (t.name or "").lower()
            if not name:
                raise ProxyError("unsupported table expression")
            if t.args.get("db") or t.args.get("catalog"):
                raise ProxyError("schema-qualified table names are not allowed")
            if name in ctes:
                continue
            if FORBIDDEN_TABLE.search(name) or not self.spec.has(name):
                raise ProxyError(f"unknown table {name}")

    def _base_tables(self, select: exp.Expression, ctes: Set[str]) -> Dict[str, str]:
        """alias -> table name for base tables directly in this SELECT's FROM/JOINs (or UPDATE/DELETE target)."""
        out: Dict[str, str] = {}
        srcs: List[exp.Expression] = []
        frm = select.args.get("from_")
        if frm is not None:
            srcs.append(frm.this)
            srcs.extend(frm.expressions or [])
        for j in select.args.get("joins") or []:
            srcs.append(j.this)
        for s in srcs:
            if isinstance(s, exp.Table) and s.name.lower() not in ctes:
                out[(s.alias_or_name or s.name).lower()] = s.name.lower()
        return out

    def _pins(self, where: Optional[exp.Expression], aliases: Dict[str, str]) -> Dict[str, Optional[List[str]]]:
        pins: Dict[str, Optional[Set[str]]] = {a: None for a in aliases}
        for c in _conjuncts(where):
            col, vals = None, None
            if isinstance(c, exp.EQ):
                l, r = c.left, c.right
                if isinstance(l, exp.Column) and _literal_value(r) is not None:
                    col, vals = l, {_literal_value(r)}
                elif isinstance(r, exp.Column) and _literal_value(l) is not None:
                    col, vals = r, {_literal_value(l)}
            elif isinstance(c, exp.In) and isinstance(c.this, exp.Column) and not c.args.get("query"):
                lits = [_literal_value(x) for x in c.expressions]
                if lits and all(v is not None for v in lits):
                    col, vals = c.this, set(lits)
            if col is None:
                continue
            alias = self._resolve(col, aliases)
            if alias is None:
                continue
            if col.name.lower() != self.spec.table(aliases[alias]).pk.lower():
                continue
            pins[alias] = vals if pins[alias] is None else (pins[alias] & vals)
        return {a: (sorted(v) if v is not None else None) for a, v in pins.items()}

    def _resolve(self, col: exp.Column, aliases: Dict[str, str]) -> Optional[str]:
        q = (col.table or "").lower()
        if q:
            return q if q in aliases else None
        if len(aliases) == 1:
            return next(iter(aliases))
        owners = [a for a, t in aliases.items() if col.name.lower() in
                  [c.lower() for c in self.spec.table(t).colnames]]
        return owners[0] if len(owners) == 1 else None

    def scopes(self, tree: exp.Expression, snap: int) -> List[Scope]:
        ctes = self._cte_names(tree)
        out: List[Scope] = []
        covered: Set[int] = set()
        units: List[exp.Expression] = list(tree.find_all(exp.Select))
        if isinstance(tree, (exp.Update, exp.Delete)):
            units.insert(0, tree)
        for u in units:
            if isinstance(u, (exp.Update, exp.Delete)):
                target = u.this
                aliases = {}
                if isinstance(target, exp.Table):
                    aliases[(target.alias_or_name or target.name).lower()] = target.name.lower()
                    covered.add(id(target))
                frm = u.args.get("from_")
                if frm is not None and isinstance(frm.this, exp.Table) and frm.this.name.lower() not in ctes:
                    aliases[(frm.this.alias_or_name).lower()] = frm.this.name.lower()
                    covered.add(id(frm.this))
                using = u.args.get("using") or []
                for us in using:
                    if isinstance(us, exp.Table) and us.name.lower() not in ctes:
                        aliases[(us.alias_or_name).lower()] = us.name.lower()
                        covered.add(id(us))
            else:
                aliases = self._base_tables(u, ctes)
                frm = u.args.get("from_")
                srcs = []
                if frm is not None:
                    srcs = [frm.this] + list(frm.expressions or [])
                srcs += [j.this for j in (u.args.get("joins") or [])]
                for s in srcs:
                    if isinstance(s, exp.Table):
                        covered.add(id(s))
            pins = self._pins(u.args.get("where"), aliases)
            for a, t in aliases.items():
                out.append(Scope(t, snap, pins.get(a)))
        if isinstance(tree, exp.Insert):
            tgt = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
            if isinstance(tgt, exp.Table):
                covered.add(id(tgt))
                out.append(Scope(tgt.name.lower(), snap, self._insert_pins(tree)))
        for t in tree.find_all(exp.Table):  # anything not covered (odd placements): whole table
            if id(t) not in covered and t.name.lower() not in ctes and self.spec.has(t.name.lower()):
                out.append(Scope(t.name.lower(), snap, None))
        return _merge_scopes(out)

    def _insert_pins(self, ins: exp.Insert) -> Optional[List[str]]:
        tgt = ins.this
        tname = (tgt.this.name if isinstance(tgt, exp.Schema) else tgt.name).lower()
        pk = self.spec.table(tname).pk.lower()
        cols = [c.name.lower() for c in tgt.expressions] if isinstance(tgt, exp.Schema) else \
            [c.lower() for c in self.spec.table(tname).colnames]
        values = ins.expression
        if not isinstance(values, exp.Values) or pk not in cols:
            return None
        idx = cols.index(pk)
        pins = []
        for tup in values.expressions:
            items = tup.expressions if isinstance(tup, exp.Tuple) else [tup]
            if idx >= len(items):
                return None
            v = _literal_value(items[idx])
            if v is None:
                return None
            pins.append(v)
        return sorted(set(pins))

    # ----------------------------------------------------------- execution --
    def execute(self, sql_text: str, seq: int, mode: str = "read") -> ProxyResult:
        """mode: 'read' (sql_query: SELECT only) or 'write' (sql_write: INSERT/UPDATE/DELETE only).
        Must be called inside World.step(). Raises ProxyError for rejected statements; database errors are
        returned in ProxyResult.error (the step transaction stays usable)."""
        tree = self.parse(sql_text)
        is_query = isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except))
        if mode == "read" and not is_query:
            raise ProxyError("sql_query accepts only SELECT statements; use sql_write for changes")
        if mode == "write" and not isinstance(tree, (exp.Insert, exp.Update, exp.Delete)):
            raise ProxyError("sql_write accepts only INSERT, UPDATE or DELETE statements")
        self._check_tables(tree)
        scopes = self.scopes(tree, seq) if self.capture else []
        if is_query:
            return self._run_select(tree, scopes)
        return self._run_write(tree, scopes)

    def _exec(self, sql_text: str, params: Sequence[Any] = ()):
        w = self.world
        with w.savepoint():
            with w.agent_role():
                w.conn.execute(f"SET LOCAL statement_timeout = {int(self.timeout_ms)}")
                cur = w.conn.execute(sql_text, list(params)) if params else w.conn.execute(sql_text)
                cols = [d.name for d in cur.description] if cur.description else []
                rows = cur.fetchall() if cur.description else []
                return cols, rows, cur.rowcount

    def _run_select(self, tree: exp.Expression, scopes: List[Scope]) -> ProxyResult:
        res = ProxyResult(kind="select", scopes=scopes)
        ctes = self._cte_names(tree)
        plain = isinstance(tree, exp.Select) and not tree.args.get("group") and not tree.args.get("distinct") \
            and not any(isinstance(e, exp.AggFunc) or e.find(exp.AggFunc) or e.find(exp.Window)
                        for e in tree.expressions) and not tree.args.get("having")
        aliases = self._base_tables(tree, ctes) if isinstance(tree, exp.Select) else {}
        run_tree = tree
        if isinstance(tree, exp.Select) and not tree.args.get("order"):
            # deterministic row order (identical prompts across worlds); does not change result sets
            run_tree = tree.copy()
            if plain and aliases:
                run_tree = run_tree.order_by(*[exp.column("_rid", table=a) for a in sorted(aliases)], copy=False)
            elif tree.expressions and not any(isinstance(e, exp.Star) for e in tree.expressions):
                run_tree = run_tree.order_by(*[exp.Literal.number(i + 1) for i in range(len(tree.expressions))],
                                             copy=False)
        if plain and aliases and self.capture:
            run_tree = run_tree.copy()
            for i, a in enumerate(sorted(aliases)):
                run_tree = run_tree.select(exp.alias_(exp.column("_vid", table=a), f"{LIN_PREFIX}{i}"), copy=False)
            res.lineage_mode = "row"
        try:
            cols, rows, _ = self._exec(run_tree.sql(dialect="postgres"))
        except Exception as exc:  # database error -> shown to the agent
            res.error = _db_error(exc)
            return res
        keep = [i for i, c in enumerate(cols) if c not in BOOKKEEPING and not c.startswith(LIN_PREFIX)]
        lin = [i for i, c in enumerate(cols) if c.startswith(LIN_PREFIX)]
        res.columns = [cols[i] for i in keep]
        res.rows = [tuple(norm_value(r[i]) for i in keep) for r in rows]
        res.rowcount = len(rows)
        if res.lineage_mode == "row":
            res.row_vids = [[int(r[i]) for i in lin if r[i] is not None] for r in rows]
            res.pos_vids = sorted({v for rv in res.row_vids for v in rv})
        elif isinstance(tree, exp.Select) and aliases and self.capture:
            res.lineage_mode = "side"
            side = exp.Select(expressions=[exp.column("_vid", table=a) for a in sorted(aliases)])
            for k in ("from_", "joins", "where", "with_"):
                if tree.args.get(k) is not None:
                    side.set(k, tree.args[k].copy() if not isinstance(tree.args[k], list)
                             else [x.copy() for x in tree.args[k]])
            side = side.limit(self.side_cap)
            try:
                _, srows, _ = self._exec(side.sql(dialect="postgres"))
                res.pos_vids = sorted({int(v) for r in srows for v in r if v is not None})
            except Exception:
                res.lineage_mode = "none"
        return res

    def _run_write(self, tree: exp.Expression, scopes: List[Scope]) -> ProxyResult:
        res = ProxyResult(kind=type(tree).__name__.lower(), scopes=scopes, lineage_mode="write")
        for c in tree.find_all(exp.Column):
            if c.name.lower() in BOOKKEEPING and isinstance(tree, (exp.Insert, exp.Update)):
                raise ProxyError("bookkeeping columns cannot be written")
        try:
            cols, rows, rc = self._exec(tree.sql(dialect="postgres"))
        except Exception as exc:
            res.error = _db_error(exc)
            return res
        keep = [i for i, c in enumerate(cols) if c not in BOOKKEEPING]
        res.columns = [cols[i] for i in keep]
        res.rows = [tuple(norm_value(r[i]) for i in keep) for r in rows]
        res.rowcount = rc
        return res


def _merge_scopes(scopes: List[Scope]) -> List[Scope]:
    """Union per (table, snap): whole-table wins; otherwise union of pins."""
    acc: Dict[Tuple[str, int], Optional[Set[str]]] = {}
    order: List[Tuple[str, int]] = []
    for s in scopes:
        k = (s.table, s.snap)
        if k not in acc:
            order.append(k)
            acc[k] = set(s.pins) if s.pins is not None else None
        elif acc[k] is not None:
            acc[k] = None if s.pins is None else (acc[k] | set(s.pins))
    return [Scope(t, sn, sorted(acc[(t, sn)]) if acc[(t, sn)] is not None else None) for t, sn in order]


def _db_error(exc: Exception) -> str:
    msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return f"database error: {msg[:300]}"


def render_result(res: ProxyResult, row_cap: int = 15, char_cap: int = 1400) -> Tuple[str, int]:
    """Render a result for the agent. Returns (text, number of rows rendered)."""
    if res.error:
        return res.error, 0
    if res.kind != "select" and not res.columns:
        return f"OK, {res.rowcount} row(s) affected.", 0
    if not res.rows:
        return "(no rows)", 0
    lines = [" | ".join(res.columns)]
    shown = 0
    size = len(lines[0])
    for r in res.rows[:row_cap]:
        line = " | ".join("NULL" if v is None else str(v) for v in r)
        if size + len(line) + 1 > char_cap and shown > 0:
            break
        lines.append(line)
        size += len(line) + 1
        shown += 1
    if shown < len(res.rows):
        lines.append(f"(showing {shown} of {len(res.rows)} rows)")
    return "\n".join(lines), shown
