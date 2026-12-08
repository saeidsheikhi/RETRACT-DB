"""Abstract counterfactual simulator for property tests of the cones.

A random program of steps over one table of keyed rows. Each step belongs to an agent with a rolling window
of its last W blocks; it reads scopes (pinned keys or whole table), produces an output that is a hash of the
contents of its window, and writes a FIXED footprint of keys (write-footprint assumption) with values that
hash its output and the values it read during execution. Running the program twice - with the root row's
initial value and with it masked - gives the ground-truth dependency set C* (versions whose value differs).
The simulator emits lineage records and version infos in exactly the format of the real system.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from retract.core.cones import VersionInfo


def h(*xs) -> str:
    return hashlib.sha256("|".join(map(str, xs)).encode()).hexdigest()[:12]


@dataclass
class StepSpec:
    agent: int
    reads: List[Optional[Tuple[int, ...]]]   # None = whole table, tuple = pinned keys
    writes: Tuple[int, ...]                  # fixed footprint (keys)
    exec_reads: bool                         # whether written values depend on values read in the same step


def simulate(n_keys: int, steps: List[StepSpec], window: int, root_key: int, masked: bool):
    vid = [0]
    seq = [1]
    cur: Dict[int, Tuple[int, str]] = {}           # key -> (vid, value)
    versions: Dict[int, VersionInfo] = {}

    def new_version(key, value, step, s):
        vid[0] += 1
        old = cur.get(key)
        if old is not None:
            versions[old[0]].valid_to = s
        versions[vid[0]] = VersionInfo(vid[0], "t", f"t:k{key}", s, None, False, step, "U" if old else "I",
                                       {"v": value})
        cur[key] = (vid[0], value)

    # seed
    for k in range(n_keys):
        val = "TOMB" if (masked and k == root_key) else h("init", k)
        new_version(k, val, "env:seed", 1)
    records: List[dict] = [{"seq": 1, "step_id": "env:seed", "kind": "env", "writes": []}]
    sessions: Dict[int, List[dict]] = {}
    contents: Dict[str, str] = {}
    for i, st in enumerate(steps):
        seq[0] += 1
        s = seq[0]
        sid = f"llm:a{st.agent}:task{i}:0"
        blocks = sessions.setdefault(st.agent, [])
        win_blocks = blocks[-window:] if window > 0 else []
        win_ids = [it["id"] for b in win_blocks for it in b["items"]]
        out_val = h("out", *[contents[x] for x in win_ids])
        obs_items, read_vals = [], []
        for j, sc in enumerate(st.reads):
            keys = range(n_keys) if sc is None else [k for k in sc if k < n_keys]
            vals = tuple(cur[k][1] for k in keys if k in cur)
            read_vals.append(vals)
            iid = f"obs:{sid}:{j}"
            contents[iid] = h("obs", *vals)
            obs_items.append({"id": iid, "kind": "obs", "tokens": 1, "message": {},
                              "lineage": {"scopes": [{"t": "t", "snap": s,
                                                      "pins": None if sc is None else [f"k{k}" for k in sc]}]}})
        writes = []
        for k in st.writes:
            val = h("w", out_val, k, *(read_vals if st.exec_reads else []))
            new_version(k, val, sid, s)
            writes.append({"t": "t", "vid": vid[0], "rid": f"t:k{k}", "op": "U"})
        out_item = {"id": f"out:{sid}", "kind": "out", "tokens": 1, "message": {}, "lineage": {"step": sid}}
        contents[out_item["id"]] = out_val
        block = {"kind": "step", "task_id": f"task{i}", "items": [out_item] + obs_items}
        records.append({"seq": s, "step_id": sid, "kind": "llm", "agent": f"a{st.agent}", "task_id": f"task{i}",
                        "k": 0, "window": [f"sys:a{st.agent}"] + win_ids, "excluded": [],
                        "blocks_added": [block], "writes": writes, "tool_execs": [
                            {"i": j, "name": "sql_query"} for j in range(len(st.reads))]})
        blocks.append(block)
    return records, versions


def ground_truth(actual: Dict[int, VersionInfo], cf: Dict[int, VersionInfo], root_rid: str) -> set:
    def key(V):
        out, cnt = {}, {}
        for vid in sorted(V):
            v = V[vid]
            n = cnt.get((v.rid, v.step), 0)
            cnt[(v.rid, v.step)] = n + 1
            out[(v.rid, v.step, n)] = v
        return out
    ka, kc = key(actual), key(cf)
    return {v.vid for k, v in ka.items() if v.rid != root_rid and (k not in kc or kc[k].values != v.values)}
