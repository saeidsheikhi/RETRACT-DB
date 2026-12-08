"""Taint cones over tuple versions, computed from the lineage log and the version index of the actual history.

Inputs
  records   - lineage records in commit order (World.lineage())
  versions  - {vid: VersionInfo} for every version in the history (World.all_versions())
  roots     - rids designated as roots (every version of a root rid is a root version)

Cones (all return a ConeResult with tainted versions, tainted steps and REVIEW steps)
  C_lin  (RETRACT)  window-aware: a step is tainted iff an item inside its prompt window is tainted, or one of
                    its own tool executions read a tainted version (read scopes); tainted steps taint all
                    versions they create.
  C_sess (B4)       a session (agent) stays tainted after its first tainted step.
  C_sql  (B3)       Warp-style, task = request: a task's writes are tainted once one of its SQL reads (sql_query /
                    sql_write scopes) hits a tainted version; documents, memory, messages and cross-task context
                    are not tracked.
  C_db              descriptive variant of C_sql that also tracks reads of docs/memory/messages (still task-scoped).
Ablation switches: window_aware=False (= every item ever seen stays in the window), cross_agent=False (reads of
versions written by other agents/humans never taint).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

SQL_TOOLS = ("sql_query", "sql_write")


@dataclass
class VersionInfo:
    vid: int
    table: str
    rid: str
    valid_from: int
    valid_to: Optional[int]
    deleted: bool
    step: str
    op: str
    values: dict = field(default_factory=dict)
    prev_vid: Optional[int] = None


def version_index(world, with_values: bool = False) -> Dict[int, VersionInfo]:
    out: Dict[int, VersionInfo] = {}
    for h in world.all_versions():
        vals = {}
        if with_values:
            t = world.spec.table(h["_table"])
            from ..db.world import norm_value
            vals = {c: norm_value(h[c]) for c in t.colnames}
        out[int(h["_vid"])] = VersionInfo(int(h["_vid"]), h["_table"], h["_rid"], int(h["_valid_from"]),
                                          None if h["_valid_to"] is None else int(h["_valid_to"]), bool(h["_deleted"]),
                                          h["_step"], h["_op"], vals,
                                          None if h.get("_prev_vid") is None else int(h["_prev_vid"]))
    return out


@dataclass
class ConeResult:
    name: str
    versions: Set[int] = field(default_factory=set)       # tainted versions incl. roots
    roots: Set[int] = field(default_factory=set)
    steps: Set[str] = field(default_factory=set)           # tainted step ids (llm + human)
    review: Set[str] = field(default_factory=set)          # tainted human steps (REVIEW)
    first_seq: Optional[int] = None                        # earliest tainted step seq
    first_touch_seq: Optional[int] = None                  # earliest step that executed a read hitting taint
    steps_by_seq: Dict[str, int] = field(default_factory=dict)
    explain: Dict[str, List[str]] = field(default_factory=dict)   # step -> tainted window items (demo/inspector)

    @property
    def nonroot(self) -> Set[int]:
        return self.versions - self.roots

    def summary(self) -> dict:
        return {"name": self.name, "n_versions": len(self.nonroot), "n_roots": len(self.roots),
                "n_steps": len(self.steps), "n_review": len(self.review), "first_seq": self.first_seq,
                "first_touch_seq": self.first_touch_seq}


class _TaintSet:
    def __init__(self, versions: Dict[int, VersionInfo]):
        self.V = versions
        self.vids: Set[int] = set()
        self.by_table: Dict[str, List[VersionInfo]] = {}

    def add(self, vid: int) -> bool:
        if vid in self.vids:
            return False
        self.vids.add(vid)
        if vid not in self.V:
            return True
        v = self.V[vid]
        self.by_table.setdefault(v.table, []).append(v)
        return True

    def scope_hit(self, scope: dict, exclude_writers: Optional[Set[str]] = None) -> bool:
        T, snap, pins = scope["t"], int(scope["snap"]), scope.get("pins")
        pinset = None if pins is None else {f"{T}:{p}" for p in pins}
        for v in self.by_table.get(T, ()):
            # visible to a read executed during step `snap`: created at or before it and not superseded
            # before it (a version superseded *by* step snap was visible to that step's earlier reads)
            if v.valid_from > snap or (v.valid_to is not None and v.valid_to < snap):
                continue
            if pinset is not None and v.rid not in pinset:
                continue
            if exclude_writers is not None and v.step in exclude_writers:
                continue
            return True
        return False


def _item_index(records: List[dict]) -> Dict[str, dict]:
    items: Dict[str, dict] = {}
    for r in records:
        if r.get("kind") != "llm":
            continue
        for b in r.get("blocks_added", []):
            for it in b["items"]:
                items[it["id"]] = it
    return items


def root_vids(versions: Dict[int, VersionInfo], roots: Iterable[str]) -> Set[int]:
    rs = set(roots)
    return {vid for vid, v in versions.items() if v.rid in rs}


def cone_lin(records: List[dict], versions: Dict[int, VersionInfo], roots: Iterable[str], *,
             window_aware: bool = True, cross_agent: bool = True, session_sticky: bool = False,
             name: str = "C_lin") -> ConeResult:
    """C_lin (default), C_sess (session_sticky=True) and ablations."""
    items = _item_index(records)
    ts = _TaintSet(versions)
    res = ConeResult(name)
    for vid in root_vids(versions, roots):
        ts.add(vid)
        res.roots.add(vid)
    res.versions = ts.vids
    item_taint: Dict[str, bool] = {}
    out_tainted: Set[str] = set()      # steps whose *output* was influenced (window taint)
    sticky: Set[str] = set()           # sessions (agents) that are permanently tainted
    seen_items: Dict[str, List[str]] = {}
    step_agent: Dict[str, str] = {}

    def own_writers(agent: Optional[str]) -> Optional[Set[str]]:
        if cross_agent or agent is None:
            return None
        return {s for s, a in step_agent.items() if a != agent}

    def obs_tainted(it: dict, agent: Optional[str]) -> bool:
        lin = it.get("lineage") or {}
        for sc in lin.get("scopes") or []:
            if ts.scope_hit(sc, own_writers(agent)):
                return True
        for v in lin.get("pos") or []:
            if v in ts.vids and (cross_agent or versions.get(v) is None or step_agent.get(versions[v].step) == agent):
                return True
        return False

    def is_tainted(iid: str, agent: str) -> bool:
        if iid in item_taint:
            return item_taint[iid]
        it = items.get(iid)
        t = False
        if it is not None:
            k = it["kind"]
            if k == "out":
                t = it["lineage"].get("step") in out_tainted
            elif k == "obs":
                t = obs_tainted(it, agent)
            elif k == "inbox":
                t = any(v in ts.vids for v in (it["lineage"].get("vids") or [])) and cross_agent
        # out items are final once their step was processed; obs/inbox depend only on versions <= their snap
        item_taint[iid] = t
        return t

    for r in records:
        kind = r.get("kind")
        sid = r["step_id"]
        seq = int(r["seq"])
        res.steps_by_seq[sid] = seq
        if kind == "llm":
            agent = r["agent"]
            step_agent[sid] = agent
            if window_aware:
                window = r["window"]
            else:
                hist = seen_items.setdefault(agent, [])
                window = hist + [i for i in r["window"] if i not in set(hist)]
            tainted = (session_sticky and agent in sticky) or any(is_tainted(i, agent) for i in window)
            # own tool executions (implicit reads of writes, INSERT ... SELECT, etc.)
            own_obs = [it for b in r.get("blocks_added", []) if b["kind"] == "step" for it in b["items"]
                       if it["kind"] == "obs"]
            touched = any(obs_tainted(it, agent) for it in own_obs)
            if touched and res.first_touch_seq is None:
                res.first_touch_seq = seq
            if tainted or touched:
                # touched only (own tool execution read taint): the writes may depend on it, the output
                # text (produced before the read) does not
                res.steps.add(sid)
                if res.first_seq is None:
                    res.first_seq = seq
                if session_sticky:
                    sticky.add(agent)
                for w in r.get("writes", []):
                    ts.add(int(w["vid"]))
                if tainted:
                    out_tainted.add(sid)
                    item_taint[f"out:{sid}"] = True
                res.explain[sid] = [i for i in window if item_taint.get(i)]
                if session_sticky and not res.explain[sid]:
                    res.explain[sid].append("(session already tainted)")
                if touched:
                    res.explain[sid].append("(own tool read hit taint)")
            if not window_aware:
                hist = seen_items.setdefault(agent, [])
                for b in r.get("blocks_added", []):
                    hist.extend(i["id"] for i in b["items"])
        elif kind == "human":
            step_agent[sid] = "__human__"
            hit = any(ts.scope_hit(sc, None if cross_agent else set()) for sc in r.get("scopes") or [])
            if hit:
                res.steps.add(sid)
                res.review.add(sid)
                if res.first_seq is None:
                    res.first_seq = seq
                if res.first_touch_seq is None:
                    res.first_touch_seq = seq
                for w in r.get("writes", []):
                    ts.add(int(w["vid"]))
        # env / seed: only root versions are tainted (already added)
    res.versions = ts.vids
    return res


def cone_sess(records, versions, roots, **kw) -> ConeResult:
    return cone_lin(records, versions, roots, session_sticky=True, window_aware=True, name="C_sess", **kw)


def cone_sql(records: List[dict], versions: Dict[int, VersionInfo], roots: Iterable[str], *,
             track_all_db: bool = False, name: Optional[str] = None) -> ConeResult:
    """Warp-style task-scoped dependency cone (C_sql); track_all_db=True gives the C_db variant."""
    tools = None if track_all_db else SQL_TOOLS
    ts = _TaintSet(versions)
    res = ConeResult(name or ("C_db" if track_all_db else "C_sql"))
    for vid in root_vids(versions, roots):
        ts.add(vid)
        res.roots.add(vid)
    task_tainted: Set[str] = set()
    for r in records:
        sid, seq, kind = r["step_id"], int(r["seq"]), r.get("kind")
        res.steps_by_seq[sid] = seq
        if kind == "llm":
            key = f"{r['agent']}:{r['task_id']}"
            hit = False
            for b in r.get("blocks_added", []):
                if b["kind"] != "step":
                    continue
                execs = {f"obs:{sid}:{e['i']}": e["name"] for e in r.get("tool_execs", [])}
                for it in b["items"]:
                    if it["kind"] != "obs":
                        continue
                    if tools is not None and execs.get(it["id"]) not in tools:
                        continue
                    if any(ts.scope_hit(sc) for sc in (it.get("lineage") or {}).get("scopes") or []):
                        hit = True
            if hit:
                task_tainted.add(key)
                if res.first_touch_seq is None:
                    res.first_touch_seq = seq
            if key in task_tainted:
                res.steps.add(sid)
                if res.first_seq is None:
                    res.first_seq = seq
                for w in r.get("writes", []):
                    ts.add(int(w["vid"]))
        elif kind == "human":
            if any(ts.scope_hit(sc) for sc in r.get("scopes") or []):
                res.steps.add(sid)
                res.review.add(sid)
                if res.first_seq is None:
                    res.first_seq = seq
                for w in r.get("writes", []):
                    ts.add(int(w["vid"]))
    res.versions = ts.vids
    return res


def all_cones(records, versions, roots) -> Dict[str, ConeResult]:
    return {"C_lin": cone_lin(records, versions, roots), "C_sess": cone_sess(records, versions, roots),
            "C_sql": cone_sql(records, versions, roots), "C_db": cone_sql(records, versions, roots, track_all_db=True)}
