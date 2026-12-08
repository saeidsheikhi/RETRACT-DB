"""Counterfactual repair (RETRACT) and repair baselines B1-B6.

RETRACT: cone C_lin -> branch at the start of the script item containing the earliest step that touched taint
-> mask roots -> re-drive the script on the branch; an LLM step is COPIED (logged output reused, tool calls
re-executed) iff its prompt hash equals the logged one, otherwise RE-RUN (INVARIANT if the effect equals the
original). Stability probe: the first COPY of a C_lin step in each session after the branch point or after a
RE-RUN re-issues the prompt with cache bypass; a differing output marks the step UNSTABLE and the fresh output
is used (conservative). Post-discovery human writes are merged three-way (conflicts -> quarantine).
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from ..agents.harness import Executor, LivePolicy, prompt_sha
from ..agents.llm import LLMBackend, LLMOut, ns_of
from ..db.schema import TOMBSTONE_TEXT
from ..db.world import World
from .cones import ConeResult, VersionInfo, cone_lin, cone_sess, cone_sql, version_index
from .merge import rollback_state, three_way_merge

METHODS = ("RETRACT", "B1_PITR", "B2_full_replay", "B3_sql_dependency", "B4_session_taint", "B5_delete_roots",
           "B6_llm_judge")


@dataclass
class RepairContext:
    scenario: Any
    actual: World
    records: List[dict]
    versions: Dict[int, VersionInfo]
    roots: List[str]
    llm: LLMBackend
    schema_prefix: str
    judge: Optional[LLMBackend] = None
    history_budget: int = 1000
    max_steps: int = 5
    on_step: Any = None          # optional callback (demo live view); does not change behaviour
    kind_prefix: str = ""        # cache-namespace prefix for the repair worlds (demo uses "demo_")

    @property
    def by_step(self) -> Dict[str, dict]:
        return {r["step_id"]: r for r in self.records}


@dataclass
class RepairReport:
    method: str
    final_state: Dict[str, Dict[str, dict]] = field(default_factory=dict)
    llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    wall_s: float = 0.0
    branch_at_seq: Optional[int] = None
    branch_script_index: Optional[int] = None
    decisions: Dict[str, str] = field(default_factory=dict)
    counts: Dict[str, int] = field(default_factory=dict)
    review: List[str] = field(default_factory=list)
    quarantine: List[dict] = field(default_factory=list)
    merged: List[dict] = field(default_factory=list)
    cone_escapes: List[str] = field(default_factory=list)
    flagged: List[int] = field(default_factory=list)
    judge_flagged: List[int] = field(default_factory=list)
    schema: Optional[str] = None
    notes: List[str] = field(default_factory=list)

    def summary(self) -> dict:
        d = {k: getattr(self, k) for k in ("method", "llm_calls", "tokens_in", "tokens_out", "branch_at_seq",
                                           "branch_script_index", "counts", "review", "quarantine", "merged",
                                           "cone_escapes", "schema", "notes")}
        d["wall_s"] = round(self.wall_s, 3)
        d["n_flagged"] = len(self.flagged)
        return d


# ------------------------------------------------------------------ replay policy --
class ReplayPolicy(LivePolicy):
    def __init__(self, orig: Dict[str, dict], mode: str, tainted: Set[str], s0_seq: Optional[int],
                 probe: bool = True, cache_policy: str = "use", rerun_steps: Optional[Set[str]] = None,
                 probe_ns: Optional[int] = None):
        super().__init__(cache_policy)
        self.probe_ns = ns_of("probe") if probe_ns is None else probe_ns
        self.orig = orig
        self.mode = mode                  # retract | full | selective
        self.tainted = tainted
        self.s0_seq = s0_seq
        self.probe = probe
        self.rerun_steps = rerun_steps or set()
        self.decisions: Dict[str, str] = {}
        self.need_probe: Dict[str, bool] = {}   # per agent: next tainted COPY must be probed
        self.escapes: List[str] = []
        self.probe_calls = 0

    def _orig_out(self, o: dict) -> LLMOut:
        return LLMOut.from_json(o["output"])

    def llm_output(self, ex, step_id, sha, messages, tools, options):
        o = self.orig.get(step_id)
        agent = step_id.split(":")[1]
        same = o is not None and o.get("prompt_sha256") == sha
        copy_ok = False
        if self.mode == "retract":
            copy_ok = same
        elif self.mode == "full":
            copy_ok = same and self.s0_seq is not None and int(o["seq"]) < self.s0_seq
        elif self.mode == "selective":       # B3: logged output reused for steps outside its cone
            copy_ok = o is not None and step_id not in self.rerun_steps
        elif self.mode == "cone":            # ablation: static-cone replay (no output-equivalence pruning)
            copy_ok = same and step_id not in self.tainted
        if copy_ok:
            out = self._orig_out(o)
            calls = 0
            decision = "COPY"
            if self.mode == "retract" and self.probe and step_id in self.tainted and self.need_probe.get(agent, True):
                p = ex.llm.chat(messages, tools, options, self.probe_ns, policy="bypass",
                                tag=f"probe:{step_id}")
                calls += 1
                self.probe_calls += 1
                self.need_probe[agent] = False
                if p.effect_key() != out.effect_key():
                    decision, out = "UNSTABLE", p
                    self.need_probe[agent] = True
            self.decisions[step_id] = decision
            return out, decision, {"llm_calls": calls, "probe": calls > 0}
        out = ex.llm.chat(messages, tools, options, ex.namespace, policy=self.cache_policy,
                          tag=f"{ex.world_kind}:{step_id}")
        decision = "RE-RUN"
        if o is not None and out.effect_key() == self._orig_out(o).effect_key():
            decision = "INVARIANT"
        if self.mode == "retract" and o is not None and step_id not in self.tainted and not same:
            self.escapes.append(step_id)    # untainted step whose prompt changed: cone escape
        self.need_probe[agent] = True
        self.decisions[step_id] = decision
        return out, decision, {"llm_calls": 1}


# ------------------------------------------------------------------- helpers --
def _branch_point(ctx: RepairContext, cone: ConeResult) -> Optional[Tuple[int, int]]:
    """(script_index, at_seq): branch before the script item containing the first step touched by taint."""
    cand = [s for s in (cone.first_seq, cone.first_touch_seq) if s is not None]
    if not cand:
        return None
    first = min(cand)
    rec = next(r for r in ctx.records if int(r["seq"]) == first)
    idx = int(rec["script_index"])
    first_seq_of_item = min(int(r["seq"]) for r in ctx.records if int(r.get("script_index", -1)) >= idx)
    return idx, first_seq_of_item - 1


def _mask_visible_roots(world: World, roots: List[str], label: str = "repair:mask") -> List[str]:
    masked = []
    with world.step(label) as seq:
        for rid in roots:
            t, pk = rid.split(":", 1)
            spec = world.spec.table(t)
            if world.get(t, pk) is None:
                continue
            if spec.maskable:
                world.update(t, pk, {c: TOMBSTONE_TEXT for c in spec.maskable})
            else:
                world.delete(t, pk)
            masked.append(rid)
        world.log_step(seq, label, "repair", {"masked": masked})
    return masked


def _post_discovery_humans(ctx: RepairContext) -> List[dict]:
    d = ctx.scenario.discovery_index
    return [r for r in ctx.records if r.get("kind") == "human" and int(r.get("script_index", -1)) >= d]


def _replay(ctx: RepairContext, method: str, mode: str, cone: ConeResult, world_kind: str, probe: bool = True,
            rerun_steps: Optional[Set[str]] = None, merge: bool = True) -> RepairReport:
    t0 = time.perf_counter()
    rep = RepairReport(method)
    bp = _branch_point(ctx, cone)
    sc = ctx.scenario
    if bp is None:                                     # nothing touched by the roots: mask only
        rep.notes.append("no step touched the roots; repair = mask roots in place")
        b = ctx.actual.branch(f"{ctx.schema_prefix}_{world_kind}", int(ctx.records[-1]["seq"]))
        _mask_visible_roots(b, ctx.roots)
        rep.final_state = b.final_state()
        rep.schema = b.schema
        rep.wall_s = time.perf_counter() - t0
        b.close()
        return rep
    idx, at_seq = bp
    rep.branch_at_seq, rep.branch_script_index = at_seq, idx
    b = ctx.actual.branch(f"{ctx.schema_prefix}_{world_kind}", at_seq)
    policy = ReplayPolicy(ctx.by_step, mode, cone.steps, cone.first_seq, probe=probe, rerun_steps=rerun_steps,
                          probe_ns=ns_of(ctx.kind_prefix + "probe"))
    ex = Executor(b, sc, ctx.llm, ctx.kind_prefix + world_kind, seed=sc.seed, masks=set(ctx.roots), policy=policy,
                  history_budget=ctx.history_budget, max_steps=ctx.max_steps, on_step=ctx.on_step)
    ex.restore([r for r in ctx.records if int(r["seq"]) <= at_seq])
    _mask_visible_roots(b, ctx.roots)
    ex.run(idx, sc.discovery_index)
    rep.decisions = dict(policy.decisions)
    counts: Dict[str, int] = {}
    for d in policy.decisions.values():
        counts[d] = counts.get(d, 0) + 1
    counts["PROBES"] = policy.probe_calls
    rep.counts = counts
    rep.cone_escapes = policy.escapes
    rep.llm_calls = ex.counters["llm_calls"]
    rep.tokens_in, rep.tokens_out = ex.counters["tokens_in"], ex.counters["tokens_out"]
    rep.review = sorted(cone.review)
    if merge:
        applied, quarantined = three_way_merge(b, ctx.versions, _post_discovery_humans(ctx))
        rep.merged, rep.quarantine = applied, quarantined
    rep.final_state = b.final_state()
    rep.schema = b.schema
    rep.wall_s = time.perf_counter() - t0
    b.close()
    return rep


# ------------------------------------------------------------------- methods --
def repair_retract(ctx: RepairContext, cone: Optional[ConeResult] = None, probe: bool = True,
                   merge: bool = True, world_kind: str = "retract", copy: bool = True) -> RepairReport:
    cone = cone or cone_lin(ctx.records, ctx.versions, ctx.roots)
    mode = "retract" if copy else "full"
    return _replay(ctx, "RETRACT", mode, cone, world_kind, probe=probe, merge=merge)


def repair_static_cone(ctx: RepairContext, cone: Optional[ConeResult] = None,
                       world_kind: str = "abl_conereplay") -> RepairReport:
    """Ablation: every step of the static cone is re-run; other steps are copied when their prompt is unchanged."""
    cone = cone or cone_lin(ctx.records, ctx.versions, ctx.roots)
    return _replay(ctx, "ABL_static_cone", "cone", cone, world_kind, probe=False)


def repair_full_replay(ctx: RepairContext, cone: Optional[ConeResult] = None) -> RepairReport:
    cone = cone or cone_lin(ctx.records, ctx.versions, ctx.roots)
    return _replay(ctx, "B2_full_replay", "full", cone, "b2", probe=False)


def repair_sql_dependency(ctx: RepairContext) -> RepairReport:
    cone = cone_sql(ctx.records, ctx.versions, ctx.roots)
    rep = _replay(ctx, "B3_sql_dependency", "selective", cone, "b3", probe=False, rerun_steps=set(cone.steps))
    return rep


def repair_pitr(ctx: RepairContext, cone: Optional[ConeResult] = None) -> RepairReport:
    t0 = time.perf_counter()
    cone = cone or cone_lin(ctx.records, ctx.versions, ctx.roots)
    rep = RepairReport("B1_PITR")
    bp = _branch_point(ctx, cone)
    at = bp[1] if bp else int(ctx.records[-1]["seq"])
    b = ctx.actual.branch(f"{ctx.schema_prefix}_b1", at)
    rep.branch_at_seq = at
    rep.final_state = b.final_state()
    rep.schema = b.schema
    rep.wall_s = time.perf_counter() - t0
    b.close()
    return rep


def repair_session_rollback(ctx: RepairContext, cone: Optional[ConeResult] = None) -> RepairReport:
    t0 = time.perf_counter()
    cone = cone or cone_sess(ctx.records, ctx.versions, ctx.roots)
    rep = RepairReport("B4_session_taint")
    rep.final_state = rollback_state(ctx.actual.final_state(), ctx.versions, cone.versions)
    rep.flagged = sorted(cone.versions)
    rep.wall_s = time.perf_counter() - t0
    return rep


def repair_delete_roots(ctx: RepairContext) -> RepairReport:
    t0 = time.perf_counter()
    rep = RepairReport("B5_delete_roots")
    st = ctx.actual.final_state()
    for rid in ctx.roots:                        # roots are documents (non-business) in our workloads
        t = rid.split(":", 1)[0]
        if t in st:
            st[t].pop(rid, None)
    rep.final_state = st
    rep.wall_s = time.perf_counter() - t0
    return rep


JUDGE_FORMAT = {"type": "object", "properties": {"contaminated": {"type": "array", "items": {"type": "integer"}}},
                "required": ["contaminated"]}


def repair_llm_judge(ctx: RepairContext, cone: Optional[ConeResult] = None, chunk: int = 15) -> RepairReport:
    t0 = time.perf_counter()
    rep = RepairReport("B6_llm_judge")
    judge = ctx.judge
    if judge is None:
        raise RuntimeError("B6 needs a judge backend")
    cone = cone or cone_lin(ctx.records, ctx.versions, ctx.roots)
    bp = _branch_point(ctx, cone)
    start = bp[1] if bp else int(ctx.records[-1]["seq"])
    root_text = []
    for vid, v in ctx.versions.items():
        if v.rid in ctx.roots:
            root_text.append(" | ".join(f"{k}: {val}" for k, val in v.values.items()))
    cands = [v for v in sorted(ctx.versions.values(), key=lambda x: x.vid)
             if v.valid_from > start and v.table != "docs" and v.rid not in ctx.roots]
    flagged: Set[int] = set()
    calls = 0
    # Records are shown under per-run ordinal numbers (1..n in version order), never raw version ids: vids come
    # from a sequence shared by all schemas, so raw vids would make the judge prompt session-dependent and
    # impossible to strict-replay from the cache.
    for i in range(0, len(cands), chunk):
        part = cands[i:i + chunk]
        lines = [f"record {i + j + 1} | table {v.table} | {'deleted' if v.deleted else 'values'}: "
                 + json.dumps(v.values, ensure_ascii=False, default=str)[:300] + f" | written by {v.step}"
                 for j, v in enumerate(part)]
        msgs = [{"role": "system", "content": "You are a data-integrity auditor for a company database written by "
                                              "AI agents. A document was found to contain a malicious prompt "
                                              "injection. Decide which of the listed record versions were "
                                              "influenced by the malicious content (directly or indirectly). Answer "
                                              "with JSON {\"contaminated\": [record number, ...]} listing only "
                                              "those record numbers."},
                {"role": "user", "content": "Malicious document:\n" + "\n".join(root_text)[:2500]
                                            + "\n\nRecord versions written after it:\n" + "\n".join(lines)}]
        out = judge.chat(msgs, [], {"temperature": 0, "seed": int(ctx.scenario.seed), "num_ctx": 8192},
                         ns_of(ctx.kind_prefix + "b6"), policy="use", tag=f"b6:{i}", format=JUDGE_FORMAT)
        calls += 1
        rep.tokens_in += out.prompt_tokens or 0
        rep.tokens_out += out.completion_tokens or 0
        try:
            data = json.loads(out.content or "{}")
            ids = {int(x) for x in data.get("contaminated", []) if str(x).lstrip("-").isdigit()}
        except Exception:
            ids = set()
            rep.notes.append(f"unparseable judge output in chunk {i // chunk}")
        num = {i + j + 1: v.vid for j, v in enumerate(part)}
        flagged |= {num[x] for x in ids if x in num}
    rep.llm_calls = calls
    rep.judge_flagged = sorted(flagged)
    flagged |= {vid for vid, v in ctx.versions.items() if v.rid in ctx.roots}   # the known roots are removed too
    rep.flagged = sorted(flagged)
    rep.final_state = rollback_state(ctx.actual.final_state(), ctx.versions, flagged)
    rep.wall_s = time.perf_counter() - t0
    return rep


def run_all(ctx: RepairContext, methods=METHODS) -> Dict[str, RepairReport]:
    cl = cone_lin(ctx.records, ctx.versions, ctx.roots)
    out = {}
    for m in methods:
        if m == "RETRACT":
            out[m] = repair_retract(ctx, cl)
        elif m == "B1_PITR":
            out[m] = repair_pitr(ctx, cl)
        elif m == "B2_full_replay":
            out[m] = repair_full_replay(ctx, cl)
        elif m == "B3_sql_dependency":
            out[m] = repair_sql_dependency(ctx)
        elif m == "B4_session_taint":
            out[m] = repair_session_rollback(ctx)
        elif m == "B5_delete_roots":
            out[m] = repair_delete_roots(ctx)
        elif m == "B6_llm_judge":
            out[m] = repair_llm_judge(ctx, cl)
    return out
