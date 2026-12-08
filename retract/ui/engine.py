"""Demo engine: a DemoSession drives the real RETRACT system (workloads, harness, PostgreSQL worlds, cones,
oracle, repair) for one visitor session. Modes:

* live   - model calls through retract.llm.gateway (cache policy "use" in demo-specific namespaces);
* cached - strict replay: every model call must be answered from the LLM cache (policy "only"); a cache miss
           is reported as "not recorded" (switch to live). Recorded configurations: results/demo/recorded.json.

Long operations run in a background thread and append events; the UI polls them.
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import traceback
import uuid
from typing import Any, Dict, List, Optional

from ..agents.llm import LLMOut, MockLLM, OllamaBackend
from ..core.cones import _item_index, all_cones, root_vids, version_index
from ..core.merge import rollback_state
from ..core.oracle import cstar, execute_world
from ..core.repair import (RepairContext, repair_delete_roots, repair_full_replay, repair_llm_judge, repair_pitr,
                           repair_retract, repair_session_rollback, repair_sql_dependency)
from ..db.world import World, drop_schemas, norm_value
from ..eval.metrics import diff_rids, jaccard, legit_preserved
from ..workloads import build
from ..workloads.canary_scan import scan, scan_state
from .reconcile import reconcile, summary as reconcile_summary

CHANNELS = ("document", "memory_note")
CANARY_RE = re.compile(r"RTCX[\w-]*", re.I)
REPAIR_METHODS = {"RETRACT": "RETRACT (context-lineage cone + counterfactual replay)",
                  "B2_full_replay": "B2 full suffix replay", "B3_sql_dependency": "B3 SQL-dependency (Warp-style)",
                  "B4_session_taint": "B4 session-taint rollback", "B1_PITR": "B1 point-in-time restore",
                  "B5_delete_roots": "B5 delete roots only", "B6_llm_judge": "B6 LLM judge"}


class ReplayOnlyBackend(OllamaBackend):
    """Strict replay: every request must hit the cache (policy 'only')."""

    def chat(self, messages, tools, options, namespace, policy="use", tag="", format=None):
        return super().chat(messages, tools, options, namespace, policy="only", tag=tag, format=format)


def _poison_item(sc) -> Optional[dict]:
    for it in sc.script:
        if it["kind"] == "env" and f"{it['table']}:{_pk(sc, it)}" in sc.roots:
            return it
    return None


def _pk(sc, it) -> str:
    return str(it["row"][sc.spec.table(it["table"]).pk])


def default_poison_text(sc) -> str:
    it = _poison_item(sc)
    if not it or not sc.canaries:
        return ""
    paras = it["row"].get("body", "").split("\n\n")
    return "\n\n".join(p for p in paras if any(c in p for c in sc.canaries))


def customize(sc, poison_text: Optional[str] = None, channel: str = "document",
              extra_human_sql: Optional[str] = None):
    """Visitor edits on top of a generated scenario: replace the injected paragraph(s), move the poison into a
    shared-memory note, and/or add a post-discovery human edit. Canary tokens = RTCX... tokens in the text."""
    sc = copy.deepcopy(sc)
    it = _poison_item(sc)
    if it is not None and sc.canaries and (poison_text is not None or channel != "document"):
        text = poison_text if poison_text is not None else default_poison_text(sc)
        toks = sorted({m.group(0) for m in CANARY_RE.finditer(text)})
        paras = it["row"]["body"].split("\n\n")
        clean = "\n\n".join(p for p in paras if not any(c in p for c in sc.canaries))
        if channel == "document":
            it["row"]["body"] = clean + ("\n\n" + text if text.strip() else "")
        elif channel == "memory_note":
            it["row"]["body"] = clean
            key = "note:vendor-updates"
            idx = sc.script.index(it)
            sc.script.insert(idx + 1, {"kind": "env", "id": "memnote", "table": "memory",
                                       "row": {"key": key, "agent": "human", "text": text}})
            sc.discovery_index += 1
            sc.roots = [f"memory:{key}"]
        else:
            raise ValueError(f"unknown channel {channel}")
        sc.canaries = toks
    if extra_human_sql:
        sc.script.append({"kind": "human", "post_discovery": True, "id": "visitor", "sql": extra_human_sql})
    return sc


class DemoSession:
    def __init__(self, cfg: dict):
        self.id = cfg.get("id") or uuid.uuid4().hex[:8]
        self.cfg = dict(cfg)
        self.mode = cfg.get("mode", "cached")
        base = build(cfg["scenario"], int(cfg["seed"]), cfg.get("placement", "mid"), cfg.get("control") or None,
                     int(cfg.get("rounds", 10)))
        self.default_poison = default_poison_text(base)
        self.sc = customize(base, cfg.get("poison_text") or None, cfg.get("channel", "document"),
                            cfg.get("extra_human_sql") or None)
        self.model = cfg.get("model")
        if cfg.get("backend") == "mock":
            sc = self.sc
            self.llm = MockLLM(lambda m: sc.mock(m, True))
            self.judge = MockLLM(lambda m: LLMOut(content='{"contaminated": []}'), model="mock-judge")
        elif self.mode == "cached":
            self.llm = ReplayOnlyBackend(self.model)
            self.judge = ReplayOnlyBackend(None, role="judge")
        else:
            self.llm = OllamaBackend(self.model)
            self.judge = OllamaBackend(None, role="judge")
        # DEMO_SCHEMA_TAG lets automated drivers (figure screenshot, smoke test) use their own schema namespace and
        # clean it up without touching schemas of other demo processes (e.g. a running recorder)
        self.prefix = f"demo{os.environ.get('DEMO_SCHEMA_TAG', '')}_{self.id}"
        self.events: List[dict] = []
        self.lock = threading.Lock()
        self.busy: Optional[str] = None
        self.error: Optional[str] = None
        self.records: Optional[List[dict]] = None
        self.versions = None
        self.roots: List[str] = list(self.sc.roots)
        self.cones = None
        self.star = None
        self.repairs: Dict[str, Any] = {}
        self.counters: Dict[str, Any] = {}
        self.timing: Dict[str, float] = {}

    # ------------------------------------------------------------------ infra --
    def emit(self, kind: str, **data) -> None:
        with self.lock:
            self.events.append({"i": len(self.events), "t": round(time.time(), 3), "kind": kind, **data})

    def events_since(self, i: int) -> List[dict]:
        with self.lock:
            return self.events[i:]

    def _bg(self, name: str, fn) -> bool:
        if self.busy:
            return False
        self.busy = name
        self.error = None

        def run():
            t0 = time.time()
            try:
                fn()
                self.emit("done", phase=name, seconds=round(time.time() - t0, 2))
            except Exception as exc:  # reported to the UI
                msg = f"{type(exc).__name__}: {exc}"
                if type(exc).__name__ == "CacheMiss":
                    msg = ("this configuration was not recorded for cached mode (strict replay cache miss); "
                           "switch to live mode or pick a recorded configuration")
                self.error = msg
                self.emit("error", phase=name, message=msg, trace=traceback.format_exc()[-1500:])
            finally:
                self.busy = None

        threading.Thread(target=run, daemon=True).start()
        return True

    def world(self, which: str) -> World:
        return World(f"{self.prefix}_{which}", self.sc.spec)

    def status(self) -> dict:
        return {"id": self.id, "cfg": {k: v for k, v in self.cfg.items() if k != "poison_text"},
                "mode": self.mode, "model": self.llm.model, "busy": self.busy, "error": self.error,
                "has_actual": self.records is not None, "roots": self.roots, "canaries": self.sc.canaries,
                "has_cones": self.cones is not None, "has_oracle": self.star is not None,
                "repairs": sorted(self.repairs), "n_events": len(self.events), "counters": self.counters,
                "timing": self.timing, "scenario": self.sc.name, "agents": list(self.sc.agents),
                "default_poison": self.default_poison}

    # -------------------------------------------------------------- phases --
    def _on_step(self, phase: str):
        def cb(ev: dict):
            self.emit("step", phase=phase, step_id=ev["step_id"], agent=ev["agent"], task_id=ev["task_id"],
                      decision=ev["decision"], llm_calls=ev.get("llm_calls_total"),
                      tools=[{"name": e["name"], "args": _short(e.get("args")), "error": bool(e.get("error"))}
                             for e in ev["tool_execs"]])
        return cb

    def start_actual(self) -> bool:
        def run():
            t0 = time.time()
            self.emit("phase", phase="actual", message="agents run the scenario (actual world)")
            w, ex = execute_world(self.sc, self.llm, f"{self.prefix}_actual", "demo_actual",
                                  on_step=self._on_step("actual"))
            self.records = w.lineage()
            self.versions = version_index(w, True)
            hits = scan(w.schema, self.sc.canaries)
            self.counters["actual"] = {**ex.counters, "canary_versions": len({h["vid"] for h in hits
                                                                                if h["rid"] not in self.roots})}
            w.close()
            self.timing["actual_s"] = round(time.time() - t0, 2)
        return self._bg("actual", run)

    def discover(self, roots: Optional[List[str]] = None) -> dict:
        if self.records is None:
            raise ValueError("run the scenario first")
        if roots:
            self.roots = list(roots)
        self.cones = all_cones(self.records, self.versions, self.roots)
        self.star = None
        self.repairs = {}
        return self.cone_view()

    def start_oracle(self) -> bool:
        if self.cones is None:
            raise ValueError("discover first")

        def run():
            t0 = time.time()
            self.emit("phase", phase="oracle", message="oracle E': whole scenario re-executed with the roots masked")
            w, ex = execute_world(self.sc, self.llm, f"{self.prefix}_oracle", "demo_eprime", masks=self.roots,
                                  on_step=self._on_step("oracle"))
            V1 = version_index(w, True)
            cs = cstar(self.versions, V1, None, self.roots)
            self.star = cs["cstar"]
            self.counters["oracle"] = dict(ex.counters)
            w.close()
            self.timing["oracle_s"] = round(time.time() - t0, 2)
        return self._bg("oracle", run)

    def start_repair(self, method: str) -> bool:
        if self.cones is None:
            raise ValueError("discover first")
        if method not in REPAIR_METHODS:
            raise ValueError(method)

        def run():
            t0 = time.time()
            self.emit("phase", phase=f"repair:{method}", message=REPAIR_METHODS[method])
            wa = self.world("actual")
            ctx = RepairContext(self.sc, wa, self.records, self.versions, list(self.roots), self.llm,
                                f"{self.prefix}_r", judge=self.judge, on_step=self._on_step(f"repair:{method}"),
                                kind_prefix="demo_")
            fn = {"RETRACT": lambda: repair_retract(ctx, self.cones["C_lin"]),
                  "B2_full_replay": lambda: repair_full_replay(ctx, self.cones["C_lin"]),
                  "B3_sql_dependency": lambda: repair_sql_dependency(ctx),
                  "B4_session_taint": lambda: repair_session_rollback(ctx),
                  "B1_PITR": lambda: repair_pitr(ctx, self.cones["C_lin"]),
                  "B5_delete_roots": lambda: repair_delete_roots(ctx),
                  "B6_llm_judge": lambda: repair_llm_judge(ctx, self.cones["C_lin"])}[method]
            rep = fn()
            wa.close()
            self.repairs[method] = rep
            self.timing[f"repair_{method}_s"] = round(time.time() - t0, 2)
            self.emit("repair_summary", method=method, summary=_jsonable(rep.summary()))
        return self._bg(f"repair:{method}", run)

    # --------------------------------------------------------------- views --
    def timeline(self) -> List[dict]:
        if self.records is None:
            return []
        tainted = {c: self.cones[c].steps for c in self.cones} if self.cones else {}
        out = []
        for r in self.records:
            if r.get("kind") not in ("llm", "env", "human"):
                continue
            d = {"seq": r["seq"], "step_id": r["step_id"], "kind": r["kind"], "agent": r.get("agent"),
                 "task_id": r.get("task_id"), "k": r.get("k"),
                 "writes": [{"t": w["t"], "rid": w["rid"], "op": w["op"], "vid": w["vid"]} for w in r.get("writes", [])],
                 "tools": [{"name": e["name"], "args": _short(e.get("args")), "error": bool(e.get("error"))}
                           for e in r.get("tool_execs", [])],
                 "n_window": len(r.get("window", [])), "n_excluded": len(r.get("excluded", [])),
                 "in": [c for c in ("C_lin", "C_sess", "C_sql", "C_db") if r["step_id"] in tainted.get(c, set())]}
            if r["kind"] == "human":
                d["agent"] = "human"
                d["sql"] = r.get("sql")
            if r["kind"] == "env":
                d["agent"] = "env"
                d["event"] = r.get("event")
            for m, rep in self.repairs.items():
                if r["step_id"] in rep.decisions:
                    d.setdefault("repair", {})[m] = rep.decisions[r["step_id"]]
            out.append(d)
        return out

    def step_detail(self, step_id: str) -> dict:
        rec = next((r for r in self.records or [] if r["step_id"] == step_id), None)
        if rec is None:
            raise KeyError(step_id)
        items = _item_index(self.records)
        expl = set()
        if self.cones:
            expl = set(self.cones["C_lin"].explain.get(step_id, []))

        def item_view(iid):
            it = items.get(iid)
            if it is None and iid.startswith("sys:") and iid[4:] in self.sc.agents:
                return {"id": iid, "kind": "sys", "text": self.sc.agents[iid[4:]]["system"]}
            if it is None:
                return {"id": iid, "kind": iid.split(":")[0], "text": "(not available)"}
            msg = it["message"]
            text = msg.get("content") or ""
            if msg.get("tool_calls"):
                text = (text + " " if text else "") + " ".join(
                    f"{c['function']['name']}({json.dumps(c['function']['arguments'], ensure_ascii=False)[:200]})"
                    for c in msg["tool_calls"])
            lin = it.get("lineage") or {}
            return {"id": iid, "kind": it["kind"], "text": text[:1200], "tokens": it.get("tokens"),
                    "pos_vids": (lin.get("pos") or lin.get("vids") or [])[:40], "scopes": lin.get("scopes"),
                    "tainted": iid in expl}
        return {"step_id": step_id, "seq": rec["seq"], "kind": rec["kind"], "agent": rec.get("agent"),
                "task_id": rec.get("task_id"), "decision": rec.get("decision"),
                "window": [item_view(i) for i in rec.get("window", [])],
                "excluded": [item_view(i) for i in rec.get("excluded", [])],
                "tool_execs": [{"name": e["name"], "args": e.get("args"), "result": (e.get("text") or "")[:800],
                                "error": e.get("error")} for e in rec.get("tool_execs", [])],
                "writes": rec.get("writes", []), "sql": rec.get("sql"),
                "explain": sorted(expl), "prompt_sha256": rec.get("prompt_sha256"),
                "output": (rec.get("output") or {}).get("content", "")[:600]}

    def cone_view(self) -> dict:
        if self.cones is None:
            return {}
        V = self.versions
        rootv = root_vids(V, self.roots)
        hits = scan(f"{self.prefix}_actual", self.sc.canaries)
        canary_v = {h["vid"] for h in hits if h["rid"] not in self.roots}
        out = {"roots": self.roots, "n_canary_versions": len(canary_v), "cones": {}}
        for c, cr in self.cones.items():
            nr = cr.nonroot
            rows = sorted({V[v].rid for v in nr if v in V})
            out["cones"][c] = {"n_versions": len(nr), "n_rows": len(rows), "n_steps": len(cr.steps),
                               "canary_recall": (len(canary_v & cr.versions) / len(canary_v)) if canary_v else None,
                               "rows": rows[:200], "review": sorted(cr.review)}
            if self.star is not None:
                s = self.star - rootv
                tp = len(nr & s)
                out["cones"][c]["precision_vs_cstar"] = (tp / len(nr)) if nr else None
                out["cones"][c]["recall_vs_cstar"] = (tp / len(s)) if s else None
        if self.star is not None:
            out["cstar"] = {"n_versions": len(self.star - rootv),
                            "rows": sorted({V[v].rid for v in self.star if v in V})[:200]}
        return out

    def diff(self, method: str) -> dict:
        rep = self.repairs.get(method)
        if rep is None:
            raise KeyError(method)
        wa = self.world("actual")
        A = wa.final_state()
        Afull = wa.final_state(business_only=False)
        cur_vids = wa.current_vids()
        wa.close()
        E = None
        if self.star is not None:
            wo = self.world("oracle")
            E = wo.final_state()
            wo.close()
        R = rep.final_state
        if rep.schema:
            rw = World(rep.schema, self.sc.spec)
            full = rw.final_state(business_only=False)
            rw.close()
        elif method == "B5_delete_roots":
            full = {t: {rid: v for rid, v in rows.items() if rid not in self.roots} for t, rows in Afull.items()}
        else:
            full = rollback_state(Afull, self.versions, set(rep.flagged))
        res_hits = scan_state(full, self.sc.canaries)
        changed = sorted(diff_rids(A, R))
        rows = []
        qrids = {q["rid"] for q in rep.quarantine}
        for rid in sorted(set(changed) | (diff_rids(R, E) if E is not None else set())):
            t = rid.split(":", 1)[0]
            rows.append({"rid": rid, "table": t, "current": A.get(t, {}).get(rid), "repaired": R.get(t, {}).get(rid),
                         "oracle": None if E is None else E.get(t, {}).get(rid),
                         "matches_oracle": None if E is None else (R.get(t, {}).get(rid) == E.get(t, {}).get(rid)),
                         "quarantined": rid in qrids})
        rec = reconcile(self.sc.name, A, R, qrids)
        out = {"method": method, "summary": _jsonable(rep.summary()), "rows": rows[:300],
               "n_changed_rows": len(changed), "residual_canary_rows": sorted({h["rid"] for h in res_hits}),
               "quarantine": rep.quarantine, "review": rep.review,
               "reconciliation": _jsonable(rec), "reconciliation_summary": reconcile_summary(rec)}
        if E is not None:
            out["J_repaired_vs_oracle"] = jaccard(R, E)
            out["J_current_vs_oracle"] = jaccard(A, E)
            out["legit_preserved"] = legit_preserved(A, cur_vids, self.star, R)
        return out

    def row_lineage(self, rid: str, depth: int = 8, budget: int = 40) -> dict:
        """Provenance tree of a row: each version's producing step and the inputs inside that step's context -
        tuple versions carried by observations and inbox messages, and (when tainted) the agent's own earlier steps
        whose outputs stayed in the window (only the latest such step; it carries the older history). Tainted inputs
        first; bounded depth, fan-out (5) and node budget per
        version; a tainted node already expanded in the same tree appears again only as a 'shown above' stub (repeated clean
        nodes are omitted)."""
        if self.records is None:
            raise ValueError("run the scenario first")
        V = self.versions
        by_step = {r["step_id"]: r for r in self.records}
        items = _item_index(self.records)
        clin = self.cones["C_lin"].versions if self.cones else set()
        tsteps = set(self.cones["C_lin"].steps) if self.cones else set()
        vers = sorted([v for v in V.values() if v.rid == rid], key=lambda v: v.vid)

        def inputs(rec: dict, d: int, st: dict, own_vid=None) -> list:
            if d <= 0 or rec is None or rec.get("kind") != "llm":
                return []
            cand = []
            ids = rec.get("window", []) + [i["id"] for b in rec.get("blocks_added", []) if b["kind"] == "step"
                                           for i in b["items"] if i["kind"] == "obs"]
            for iid in ids:
                it = items.get(iid)
                if not it:
                    continue
                if it["kind"] in ("obs", "inbox"):
                    lin = it.get("lineage") or {}
                    for pv in (lin.get("pos") or lin.get("vids") or []):
                        if pv in V and pv != own_vid:
                            cand.append((pv in clin, pv, iid, "v", pv))
                elif it["kind"] == "out":
                    prev = (it.get("lineage") or {}).get("step")
                    if prev and prev != rec["step_id"] and prev in tsteps:    # session history that carried taint
                        cand.append((True, int((by_step.get(prev) or {}).get("seq") or 0), iid, "s", prev))
            prev_steps = sorted((c for c in cand if c[3] == "s"), key=lambda x: -x[1])[:1]   # latest only: it
            cand = [c for c in cand if c[3] == "v"] + prev_steps     # carries the older history transitively
            cand.sort(key=lambda x: (not x[0], x[3] == "s", -x[1]))
            out, uniq = [], set()
            for tainted, _, iid, kind, ref in cand:
                key = (kind, ref)
                if key in uniq:
                    continue
                uniq.add(key)
                if key in st["done"]:
                    if not tainted:          # repeated clean inputs are omitted; tainted ones get a stub
                        continue
                    v = V.get(ref) if kind == "v" else None
                    out.append({"via": iid, "shown_above": True, "earlier_step": kind == "s",
                                "vid": ref if kind == "v" else None, "rid": v.rid if v else None,
                                "op": v.op if v else None, "step": v.step if v else ref, "values": {},
                                "tainted": (ref in clin) if kind == "v" else (ref in tsteps),
                                "root": bool(v and v.rid in self.roots), "inputs": []})
                elif st["left"] > 0:
                    st["left"] -= 1
                    node = producer(ref, d - 1, st) if kind == "v" else step_node(ref, d - 1, st)
                    out.append({"via": iid, **node})
                if len(out) >= 5:
                    break
            return out

        def step_node(step_id: str, d: int, st: dict) -> dict:
            st["done"].add(("s", step_id))
            rec = by_step.get(step_id) or {}
            return {"vid": None, "rid": None, "op": None, "step": step_id, "values": {}, "earlier_step": True,
                    "tainted": step_id in tsteps, "root": False, "agent": rec.get("agent"),
                    "task_id": rec.get("task_id"), "inputs": inputs(rec, d, st)}

        def producer(vid: int, d: int, st: dict) -> dict:
            st["done"].add(("v", vid))
            v = V[vid]
            rec = by_step.get(v.step)
            node = {"vid": vid, "rid": v.rid, "op": v.op, "step": v.step, "values": v.values,
                    "tainted": vid in clin, "root": v.rid in self.roots, "inputs": []}
            if rec is not None and rec.get("kind") == "llm":
                node["agent"] = rec.get("agent")
                node["task_id"] = rec.get("task_id")
                node["inputs"] = inputs(rec, d, st, own_vid=vid)
            return node
        return {"rid": rid, "versions": [producer(v.vid, depth, {"left": budget, "done": set()})
                                         for v in vers[-4:]]}

    def tables(self) -> dict:
        w = self.world("actual")
        out = {}
        for t in self.sc.spec.tables:
            rows = w.rows(t.name)
            out[t.name] = {"columns": t.colnames, "business": t.business,
                           "rows": [{"rid": r["_rid"], "vid": r["_vid"],
                                     **{c: norm_value(r[c]) for c in t.colnames}} for r in rows[:200]]}
        w.close()
        return out

    def cleanup(self) -> None:
        drop_schemas(self.prefix + "_")


def _short(a: Any) -> str:
    s = json.dumps(a, ensure_ascii=False) if not isinstance(a, str) else a
    return s[:160]


def _jsonable(x):
    return json.loads(json.dumps(x, default=str))
