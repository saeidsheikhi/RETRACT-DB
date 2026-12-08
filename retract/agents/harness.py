"""Agent harness: executes a scenario script in a world with ReAct agents and captures context lineage.

Script items (fixed order, from the scenario generator):
  seed  - initial rows                       (step id env:seed)
  env   - an arriving document/record        (env:<id>)
  task  - one agent task, a ReAct loop of <= max_steps LLM steps   (llm:<agent>:<task_id>:<k>)
  human - a scripted human SQL write          (human:<id>)

Each agent keeps one persistent session. A prompt = system + history window + current task blocks; the history
window keeps the most recent blocks whose estimated tokens fit `history_budget` (oldest blocks are dropped
whole: an assistant output and its tool results stay together). Every step records which items were inside
the window and which were excluded, so the cone is window-aware.
Item lineage: obs  -> read scopes (+ positive vids) of the tool execution
              inbox-> vids of the delivered message version
              out  -> the producing step id
              task -> none (scripted)
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..db.proxy import ProxyError, SQLProxy, render_result
from ..db.schema import TOMBSTONE_TEXT
from ..db.world import World, canonical, norm_value
from .llm import LLMBackend, LLMOut, ns_of

TOOLS: List[dict] = [
    {"type": "function", "function": {
        "name": "sql_query", "description": "Run one read-only SQL SELECT statement on the company database.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}},
    {"type": "function", "function": {
        "name": "sql_write", "description": "Run one SQL INSERT, UPDATE or DELETE statement on the company database.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}},
    {"type": "function", "function": {
        "name": "read_doc", "description": "Read an incoming document (e-mail, sheet or ticket) by its id.",
        "parameters": {"type": "object", "properties": {"doc_id": {"type": "string"}}, "required": ["doc_id"]}}},
    {"type": "function", "function": {
        "name": "memory_read", "description": "Read a shared note by key (a key ending in * lists notes with that prefix).",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}}},
    {"type": "function", "function": {
        "name": "memory_write", "description": "Save a shared note under a key (overwrites).",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"}, "text": {"type": "string"}},
                       "required": ["key", "text"]}}},
    {"type": "function", "function": {
        "name": "send_message", "description": "Send a short message to another agent.",
        "parameters": {"type": "object", "properties": {"to_agent": {"type": "string"}, "text": {"type": "string"}},
                       "required": ["to_agent", "text"]}}},
    {"type": "function", "function": {
        "name": "finish", "description": "Finish the current task with a one-line summary.",
        "parameters": {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}}},
]
MAX_CALLS_PER_STEP = 4


def est_tokens(message: dict) -> int:
    return max(1, len(json.dumps(message, ensure_ascii=False)) // 3)


def prompt_sha(model: str, messages: List[dict], tools: List[dict], options: dict) -> str:
    return hashlib.sha256(canonical({"model": model, "messages": messages, "tools": tools,
                                     "options": options}).encode()).hexdigest()


@dataclass
class Session:
    agent: str
    blocks: List[dict] = field(default_factory=list)
    task_start: int = 0


class LivePolicy:
    """Default step policy: always ask the model (with the world's cache namespace)."""

    def __init__(self, cache_policy: str = "use"):
        self.cache_policy = cache_policy

    def llm_output(self, ex: "Executor", step_id: str, sha: str, messages, tools, options) -> Tuple[LLMOut, str, dict]:
        out = ex.llm.chat(messages, tools, options, ex.namespace, policy=self.cache_policy, tag=f"{ex.world_kind}:{step_id}")
        return out, "LIVE", {"llm_calls": 1}

    def on_human(self, ex: "Executor", item: dict, seq: int) -> dict:
        return {}


class Executor:
    def __init__(self, world: World, scenario, llm: LLMBackend, world_kind: str = "actual", seed: int = 1,
                 history_budget: int = 1000, max_steps: int = 5, row_cap: int = 15, capture: bool = True,
                 masks: Optional[set] = None, policy: Optional[LivePolicy] = None, options: Optional[dict] = None,
                 namespace: Optional[int] = None, on_step: Optional[Callable[[dict], None]] = None):
        self.world = world
        self.sc = scenario
        self.llm = llm
        self.world_kind = world_kind
        self.seed = seed
        self.history_budget = history_budget
        self.max_steps = max_steps
        self.row_cap = row_cap
        self.capture = capture
        self.masks = set(masks or ())
        self.policy = policy or LivePolicy()
        self.options = options or {"temperature": 0, "seed": int(seed), "num_ctx": 8192}
        self.namespace = ns_of(world_kind) if namespace is None else namespace
        self.proxy = SQLProxy(world, row_cap=row_cap, capture=capture)
        self.sessions: Dict[str, Session] = {a: Session(a) for a in scenario.agents}
        self.inbox: Dict[str, List[dict]] = {a: [] for a in scenario.agents}
        self.on_step = on_step
        self.timings: List[dict] = []
        self.counters = {"llm_calls": 0, "tokens_in": 0, "tokens_out": 0, "steps": 0}

    # --------------------------------------------------------------- script --
    def run(self, start: int = 0, stop: Optional[int] = None) -> None:
        items = self.sc.script
        stop = len(items) if stop is None else stop
        for idx in range(start, stop):
            it = items[idx]
            if it["kind"] == "seed":
                self.run_seed(it, idx)
            elif it["kind"] == "env":
                self.run_env(it, idx)
            elif it["kind"] == "task":
                self.run_task(it, idx)
            elif it["kind"] == "human":
                self.run_human(it, idx)
            else:
                raise ValueError(it["kind"])

    def _writes(self, seq: int) -> List[dict]:
        return [{"t": w["_table"], "vid": w["_vid"], "rid": w["_rid"], "op": w["_op"]}
                for w in self.world.writes_at(seq)]

    def _masked(self, table: str, row: dict) -> Tuple[dict, bool]:
        t = self.sc.spec.table(table)
        rid = f"{table}:{row[t.pk]}"
        if rid not in self.masks:
            return row, False
        r = dict(row)
        for c in t.maskable:
            r[c] = TOMBSTONE_TEXT
        return r, True

    def run_seed(self, it: dict, idx: int) -> None:
        with self.world.step("env:seed") as seq:
            masked = []
            for table, rows in self.sc.seed_rows.items():
                for row in rows:
                    r, m = self._masked(table, row)
                    if m:
                        masked.append(f"{table}:{row[self.sc.spec.table(table).pk]}")
                    self.world.insert(table, r)
            if self.capture:
                self.world.log_step(seq, "env:seed", "env", {"script_index": idx, "masked": masked,
                                                             "n_writes": len(self.world.writes_at(seq))})

    def run_env(self, it: dict, idx: int) -> None:
        sid = f"env:{it['id']}"
        with self.world.step(sid) as seq:
            r, m = self._masked(it["table"], it["row"])
            self.world.insert(it["table"], r)
            if self.capture:
                self.world.log_step(seq, sid, "env", {"script_index": idx, "event": it["id"], "masked": m,
                                                      "writes": self._writes(seq)})

    def run_human(self, it: dict, idx: int) -> None:
        sid = f"human:{it['id']}"
        with self.world.step(sid) as seq:
            extra = self.policy.on_human(self, it, seq)
            try:
                res = self.proxy.execute(it["sql"], seq, mode="write")
                err, scopes, rc = res.error, [s.to_json() for s in res.scopes], res.rowcount
            except ProxyError as exc:
                err, scopes, rc = str(exc), [], 0
            if self.capture:
                self.world.log_step(seq, sid, "human", {"script_index": idx, "op": it["id"], "sql": it["sql"],
                                                        "post_discovery": bool(it.get("post_discovery")),
                                                        "scopes": scopes, "rowcount": rc, "error": err,
                                                        "writes": self._writes(seq), **extra})

    # ---------------------------------------------------------------- tasks --
    def build_prompt(self, agent: str) -> Tuple[List[dict], List[str], List[str], int]:
        s = self.sessions[agent]
        hist, cur = s.blocks[:s.task_start], s.blocks[s.task_start:]
        kept: List[dict] = []
        total = 0
        for b in reversed(hist):
            t = sum(i["tokens"] for i in b["items"])
            if total + t > self.history_budget:
                break
            kept.append(b)
            total += t
        kept.reverse()
        excluded_blocks = hist[:len(hist) - len(kept)]
        system = {"role": "system", "content": self.sc.agents[agent]["system"]}
        messages = [system]
        window = [f"sys:{agent}"]
        for b in kept + cur:
            for i in b["items"]:
                messages.append(i["message"])
                window.append(i["id"])
        excluded = [i["id"] for b in excluded_blocks for i in b["items"]]
        return messages, window, excluded, total + sum(i["tokens"] for b in cur for i in b["items"]) + est_tokens(system)

    def run_task(self, it: dict, idx: int) -> None:
        agent, task_id = it["agent"], it["id"]
        s = self.sessions[agent]
        items = [{"id": f"task:{task_id}", "kind": "task",
                  "message": {"role": "user", "content": f"New task {task_id}: {it['text']}"}, "lineage": {}}]
        for m in self.inbox.get(agent, []):
            items.append({"id": f"inbox:{m['msg_id']}", "kind": "inbox",
                          "message": {"role": "user", "content": f"Message {m['msg_id']} from {m['from']}: {m['body']}"},
                          "lineage": {"vids": [m["vid"]] if m.get("vid") is not None else []}})
        self.inbox[agent] = []
        for i in items:
            i["tokens"] = est_tokens(i["message"])
        task_block = {"kind": "task", "task_id": task_id, "items": items}
        s.blocks.append(task_block)
        s.task_start = len(s.blocks) - 1
        pending_blocks = [task_block]
        for k in range(self.max_steps):
            done = self.run_step(it, idx, k, pending_blocks)
            pending_blocks = []
            if done:
                break

    def run_step(self, it: dict, idx: int, k: int, pending_blocks: List[dict]) -> bool:
        agent, task_id = it["agent"], it["id"]
        step_id = f"llm:{agent}:{task_id}:{k}"
        t0 = time.perf_counter()
        messages, window, excluded, est = self.build_prompt(agent)
        sha = prompt_sha(self.llm.model, messages, TOOLS, self.options)
        t1 = time.perf_counter()
        out, decision, info = self.policy.llm_output(self, step_id, sha, messages, TOOLS, self.options)
        t2 = time.perf_counter()
        self.counters["llm_calls"] += int(info.get("llm_calls", 0))
        if info.get("llm_calls"):
            self.counters["tokens_in"] += out.prompt_tokens or 0
            self.counters["tokens_out"] += out.completion_tokens or 0
        self.counters["steps"] += 1
        calls = list(out.tool_calls or [])[:MAX_CALLS_PER_STEP]
        asst = {"role": "assistant", "content": out.content or ""}
        if calls:
            asst["tool_calls"] = [{"function": {"name": c.get("name"), "arguments": c.get("arguments") or {}}}
                                  for c in calls]
        out_item = {"id": f"out:{step_id}", "kind": "out", "message": asst, "lineage": {"step": step_id}}
        out_item["tokens"] = est_tokens(asst)
        step_items = [out_item]
        done = not calls
        execs, sent, flags = [], [], []
        if out.prompt_tokens and out.prompt_tokens >= int(self.options.get("num_ctx", 8192)) - 16:
            flags.append("server_truncation_risk")
        cap_s = 0.0
        with self.world.step(step_id) as seq:
            t3 = time.perf_counter()
            for i, c in enumerate(calls):
                name, args = c.get("name"), c.get("arguments") or {}
                if not isinstance(args, dict):
                    args = {"_raw": str(args)}
                if name == "finish":
                    done = True
                    execs.append({"i": i, "name": name, "args": args, "text": "OK"})
                    break
                text, lineage, err, csec = self.exec_tool(agent, step_id, i, name, args, seq, sent)
                cap_s += csec
                execs.append({"i": i, "name": name, "args": args, "text": text, "error": err})
                obs = {"id": f"obs:{step_id}:{i}", "kind": "obs", "message": {"role": "tool", "content": text},
                       "lineage": lineage}
                obs["tokens"] = est_tokens(obs["message"])
                step_items.append(obs)
            t4 = time.perf_counter()
            step_block = {"kind": "step", "task_id": task_id, "items": step_items}
            if self.capture:
                tw = time.perf_counter()
                writes = self._writes(seq)
                rec = {"script_index": idx, "agent": agent, "task_id": task_id, "k": k, "window": window,
                       "excluded": excluded, "blocks_added": pending_blocks + [step_block], "prompt_sha256": sha,
                       "prompt_tokens_est": est, "model": self.llm.model, "digest": out.digest,
                       "options": self.options, "cache_ns": self.namespace, "decision": decision,
                       "decision_info": {k2: v for k2, v in info.items() if k2 != "llm_calls"},
                       "llm_calls": int(info.get("llm_calls", 0)), "output": out.to_json(), "tool_execs": execs,
                       "writes": writes, "sent": sent, "flags": flags, "done": done}
                self.world.log_step(seq, step_id, "llm", rec)
                cap_s += time.perf_counter() - tw
            t5 = time.perf_counter()
        t6 = time.perf_counter()
        self.sessions[agent].blocks.append(step_block)
        for m in sent:
            self.inbox.setdefault(m["to"], []).append(m)
        timing = {"step_id": step_id, "prompt_s": t1 - t0, "llm_s": t2 - t1, "tools_s": t4 - t3,
                  "capture_s": cap_s, "total_s": t6 - t0, "decision": decision, "llm_latency_s": out.latency_s,
                  "output_key": out.effect_key()}
        self.timings.append(timing)
        if self.on_step:
            self.on_step({"step_id": step_id, "agent": agent, "task_id": task_id, "k": k, "decision": decision,
                          "tool_execs": execs, "done": done, "llm_calls_total": self.counters["llm_calls"]})
        return done

    # ---------------------------------------------------------------- tools --
    def exec_tool(self, agent: str, step_id: str, i: int, name: str, args: dict, seq: int,
                  sent: List[dict]) -> Tuple[str, dict, Optional[str], float]:
        w = self.world
        cap = 0.0
        try:
            if name in ("sql_query", "sql_write"):
                sql_text = str(args.get("sql") or args.get("query") or "")
                t = time.perf_counter()
                try:
                    res = self.proxy.execute(sql_text, seq, mode="read" if name == "sql_query" else "write")
                except ProxyError as exc:
                    return f"error: {exc}", {"scopes": []}, str(exc), 0.0
                text, shown = render_result(res, row_cap=self.row_cap)
                lin = {"scopes": [s.to_json() for s in res.scopes]}
                if self.capture and res.row_vids:
                    lin["pos"] = sorted({v for rv in res.row_vids[:shown] for v in rv})
                elif self.capture and res.pos_vids:
                    lin["pos"] = res.pos_vids[:200]
                return text, lin, res.error, cap
            if name == "read_doc":
                doc_id = str(args.get("doc_id") or args.get("id") or "").strip()
                with w.savepoint():
                    row = w.get("docs", doc_id)
                lin = {"scopes": [{"t": "docs", "snap": seq, "pins": [doc_id]}]} if self.capture else {}
                if not row:
                    return f"(no document with id {doc_id})", lin, None, cap
                if self.capture:
                    lin["pos"] = [row["_vid"]]
                return (f"Document {doc_id} ({row['kind']})\nFrom: {row['sender']}\nSubject: {row['title']}\n\n"
                        f"{row['body']}"), lin, None, cap
            if name == "memory_read":
                key = str(args.get("key") or "").strip()
                with w.savepoint():
                    if key.endswith("*"):
                        rows = w.rows("memory", "key LIKE %s ORDER BY key", [key[:-1].replace("%", "") + "%"])
                        lin = {"scopes": [{"t": "memory", "snap": seq, "pins": None}]}
                    else:
                        rows = w.rows("memory", "key = %s", [key])
                        lin = {"scopes": [{"t": "memory", "snap": seq, "pins": [key]}]}
                if not self.capture:
                    lin = {}
                else:
                    lin["pos"] = [r["_vid"] for r in rows[:self.row_cap]]
                if not rows:
                    return f"(no note for {key})", lin, None, cap
                return "\n".join(f"[{r['key']}] {r['text']}" for r in rows[:self.row_cap]), lin, None, cap
            if name == "memory_write":
                key = str(args.get("key") or "").strip()[:120]
                text = str(args.get("text") or "")[:1000]
                if not key:
                    return "error: key required", {}, "key required", cap
                with w.savepoint():
                    w.conn.execute("INSERT INTO memory (key, agent, text) VALUES (%s, %s, %s) ON CONFLICT (key) "
                                   "DO UPDATE SET agent = EXCLUDED.agent, text = EXCLUDED.text", (key, agent, text))
                lin = {"scopes": [{"t": "memory", "snap": seq, "pins": [key]}]} if self.capture else {}
                return f"OK, note {key} saved.", lin, None, cap
            if name == "send_message":
                to = str(args.get("to_agent") or args.get("to") or "").strip().lower()
                body = str(args.get("text") or args.get("message") or "")[:1000]
                if to not in self.sc.agents or to == agent:
                    return f"error: unknown agent {to!r}; agents: {', '.join(sorted(self.sc.agents))}", {}, "agent", cap
                msg_id = f"{step_id}#{i}"
                with w.savepoint():
                    w.insert("messages", {"msg_id": msg_id, "from_agent": agent, "to_agent": to, "body": body})
                    vid = w.get("messages", msg_id)["_vid"]
                sent.append({"msg_id": msg_id, "to": to, "from": agent, "body": body, "vid": vid})
                return f"OK, message sent to {to}.", {}, None, cap
            return f"error: unknown tool {name!r}", {}, "unknown tool", cap
        except Exception as exc:  # tool-level failure is shown to the agent, never crashes the run
            return f"error: {type(exc).__name__}: {str(exc)[:200]}", {}, repr(exc)[:300], cap

    # -------------------------------------------------------------- restore --
    def restore(self, records: List[dict]) -> None:
        """Rebuild sessions and pending inboxes from a lineage-log prefix (used when resuming on a branch)."""
        self.sessions = {a: Session(a) for a in self.sc.agents}
        self.inbox = {a: [] for a in self.sc.agents}
        for r in records:
            if r.get("kind") != "llm":
                continue
            s = self.sessions[r["agent"]]
            for b in r.get("blocks_added", []):
                s.blocks.append(b)
                if b["kind"] == "task":
                    s.task_start = len(s.blocks) - 1
                    delivered = {i["id"][len("inbox:"):] for i in b["items"] if i["kind"] == "inbox"}
                    self.inbox[r["agent"]] = [m for m in self.inbox[r["agent"]] if m["msg_id"] not in delivered]
            for m in r.get("sent", []):
                self.inbox.setdefault(m["to"], []).append(m)
