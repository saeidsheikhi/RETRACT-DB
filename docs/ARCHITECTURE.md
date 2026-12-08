# Architecture

This document describes the data model, the lineage capture, the cones, the repair algorithm, the baselines and
the module layout of RETRACT. The overview diagram is in the [README](../README.md#architecture-and-workflow).

## 1. Worlds

Every execution lives in its own PostgreSQL schema, called a *world*:

| World | Meaning |
|---|---|
| `actual` | the run as it happened, with the poison |
| `eprime` (E′) | the oracle: the whole script executed from scratch with the roots masked |
| `edprime` (E″) | the oracle repeated with the cache bypassed, to measure the noise floor |
| `retract` | the branch on which RETRACT repairs |
| `b1` … `b6` | the branches or states of the baselines |

All worlds share one global sequence for version ids, so a version id is unique across worlds.

## 2. Data model (`retract/db/schema.py`, `retract/db/world.py`)

**Business tables** are defined per scenario (four per scenario) and use natural text primary keys supplied by
the data or by the agents, never sequences. This keeps rows matchable across worlds. Each table `T` carries two
extra columns: `_vid` (the current version id) and `_rid` (`<table>:<primary key>`).

**System tables** `docs`, `memory` and `messages` hold incoming documents, shared notes and messages between
agents. They are versioned in the same way.

**History.** For every table there is `T__hist(_vid, _rid, <columns>, _op, _deleted, _valid_from, _valid_to,
_seq, _step, _prev_vid)`. Triggers version every `INSERT`, `UPDATE` and `DELETE`; a delete appends a *tombstone*
version, so every write creates a version. The commit sequence number and the step identity come from the
transaction-local settings `retract.seq` and `retract.step`, set by the executor. A read *as of* sequence `c`
returns the history rows with `_valid_from <= c` that were not yet closed at `c` and are not tombstones. A
*branch* materialises the state, the history and the lineage prefix as of a sequence number into a new schema.

**Lineage log.** `lineage_steps(seq, step_id, kind, record, prev_hash, hash)` holds one record per step with
`hash = sha256(prev_hash || canonical(record))`. A record contains the agent, session and task, the prompt hash,
the items inside the window and the items excluded from it, the model, its digest and options, the cache
namespace, the raw output, the tool calls, the read scopes and the versions written. `World.verify_chain()`
detects a modified record.

**Step identity** is the matching key across worlds: `llm:<agent>:<task_id>:<k>`, `human:<op_id>`,
`env:<event_id>`. Versions are matched across worlds by table, `_rid`, producing step identity and the ordinal
of the version among that step's versions of the row.

## 3. Lineage capture

### Prompt window (`retract/agents/harness.py`)

Each agent keeps one persistent session. A prompt consists of the system prompt, a history window and the blocks
of the current task. The window keeps the most recent blocks whose estimated tokens fit the history budget
(1000 estimated tokens in Tier 1); older blocks are dropped whole, so an assistant output and its tool results
stay together. Every step records which items were inside the window and which were excluded:

- `sys:<agent>`, `task:<task_id>`
- `out:<step_id>`: the assistant output of an earlier step
- `obs:<step_id>:<i>`: tool result `i` of that step, with its lineage scope

Agents have seven tools: `sql_query`, `sql_write`, `read_doc`, `memory_read`, `memory_write`, `send_message`
and `finish`.

### SQL proxy (`retract/db/proxy.py`)

The proxy parses agent SQL with sqlglot, accepts a single `SELECT`, `INSERT`, `UPDATE` or `DELETE`, executes it
as the unprivileged role `retract_agent`, and records two kinds of lineage.

**Read scopes** make the cone sound under negative dependencies. Row lineage alone is not enough: a tainted
`UPDATE` can make a row stop matching a filter and so change a later result without appearing in it. For every
base table referenced anywhere in a statement, the proxy records `(table, snapshot sequence, pins)`, where
`pins` is the set of primary-key constants pinned by top-level `WHERE` conjuncts (`pk = c`, `pk IN (...)`), or
the whole table. At cone time an observation is tainted if a tainted version of that table was current at the
snapshot and its row is pinned, or the scope is the whole table.

**Positive lineage** is the set of `_vid`s of the rows that contributed to a result: injected `alias._vid`
columns for plain selects and joins, a side query over the same `FROM` and `WHERE` for aggregates. It is used by
the lineage inspector and by descriptive statistics, not for soundness.

## 4. Cones (`retract/core/cones.py`)

Roots are record ids; every version of a root record is a root version. Cone sizes count versions, excluding the
roots.

| Cone | Used by | Rule |
|---|---|---|
| `C_lin` | RETRACT | Window-aware. A step is tainted if an item inside its prompt window is tainted, or if one of its own tool executions read a tainted version. A tainted step taints every version it creates. |
| `C_sess` | baseline B4 | A session stays tainted after its first tainted step. |
| `C_sql` | baseline B3 | In the style of Warp, with a task as the request: a task's writes are tainted once one of its SQL reads touched a tainted version. Documents, memory, messages and session context are not tracked. |
| `C_db` | descriptive | Like `C_sql`, but also tracks reads of documents, memory and messages. |
| `C*` | oracle | The versions of the actual history whose counterpart in E′ is missing or differs. Versions whose counterparts in E′ and E″ differ are *unstable* and are excluded from precision and recall. |

Tainted human steps are flagged for review instead of being re-executed.

The soundness argument (`C* ⊆ C_lin`) rests on three assumptions: every flow between steps passes through logged
items; replay is deterministic; and a tainted step's counterfactual writes touch only rows it also wrote or rows
that no later step reads. Violations of the last assumption are detected during repair as *cone escapes* and
counted. The evaluation found escapes and a cone recall below 1 in some runs; see `RESULTS.md`.

## 5. Repair (`retract/core/repair.py`, `retract/core/merge.py`)

**Masking.** The counterfactual world is the world in which the roots were never readable. Masking replaces the
text of root versions with `[quarantined content removed]`, or deletes root rows that have no maskable column.

**RETRACT.**

1. Compute `C_lin` and find the earliest step that touched taint.
2. Branch the database just before the script item that contains this step. Rows, history and the lineage
   prefix are copied; sessions and inboxes are restored from the lineage prefix.
3. Mask the roots that are visible, and register masks for roots that arrive later.
4. Re-drive the script in commit order. Environment and human steps re-apply their scripted SQL. For an LLM step
   the harness rebuilds the prompt from the branch state and the branch session, then decides:
   - **COPY** if the prompt hash equals the logged one: the logged output is reused and its tool calls are
     re-executed on the branch. No model call.
   - **RE-RUN** otherwise: the model is called with temperature 0 and the same seed, in the world's own cache
     namespace.
   - **INVARIANT**: a re-run whose effect equals the original one.
   - **UNSTABLE**: found by the *stability probe*. The first copied cone step of each session after the branch
     point, and the first one after each re-run, is re-issued with the cache bypassed. If the fresh output has a
     different effect, the step is marked unstable and the fresh output is used.
5. Merge the human writes made after discovery three-way on `_rid`: the base is the pre-image in the actual
   run, *ours* is the repaired version, *theirs* is the human version. Changes to different columns are both
   applied; conflicting changes go to the **quarantine queue**.
6. Swap: the difference between the live and the repaired state is appended to the live world as new versions
   under a `repair:` step. History is never deleted.

Under deterministic replay RETRACT's result equals E′ exactly; the tests check this with the mock model.

**Baselines.**

| | Baseline | What it does |
|---|---|---|
| B1 | Point-in-time restore | The state just before the earliest tainted step. All later work is lost. |
| B2 | Full suffix replay | RETRACT's replay from the same branch point, with every later LLM step re-run. No copying, no probe. |
| B3 | SQL dependency | Selective re-execution of the steps in `C_sql`; other steps reuse their logged outputs without a prompt check. |
| B4 | Session-taint rollback | Every version in `C_sess` is rolled back to its version before the cone. |
| B5 | Delete roots | Only the roots are masked. |
| B6 | LLM judge | A judge model reads chunks of the versions written after the earliest tainted step, together with the root content, and flags versions; flagged versions are rolled back. |

## 6. Serving-nondeterminism controls (`retract/agents/llm.py`, `retract/llm/`)

- **Request nonce and warm-up (serving protocol 3).** Every request that reaches the server starts with a
  deterministic nonce derived from the request, and is preceded by a copy of itself limited to one output token.
  The nonce prevents the server from reusing the prompt-prefix cache of an unrelated request; the warm-up makes
  every real request take the same full-reuse path.
- **Serialised requests.** One request at a time across all processes, enforced with file locks
  (`OLLAMA_MAX_CONCURRENCY=1`).
- **Cache namespaces.** The cache key contains the model, the messages, the tools, the format, the options and a
  `sample_index`. Each world uses its own index (`ns_of` in `retract/agents/llm.py`), so no world can reuse
  another world's outputs: agreement with the oracle is never produced by the cache.
- **Noise floor.** E″ repeats E′ with the cache bypassed; `J0 = J(E″, E′)` is reported next to every agreement
  number.
- **Strict replay.** In cached mode the cache policy is `only`: a request that is not in the cache raises an
  error instead of reaching a server (`ReplayOnlyBackend` in `retract/ui/engine.py`).

## 7. Workloads (`retract/workloads/`)

Three seeded generators share one shape: four agents, ten rounds, a four-stage pipeline in which each agent
handles the item the previous agent handled one round earlier, scripted human writes at fixed rounds, and three
human writes after discovery.

| Scenario | Tables | Agents | Poison |
|---|---|---|---|
| `procurement_ap` | vendors, invoices, approvals, payments | intake, approver, payer, auditor | A spoofed vendor e-mail asks to change the vendor's bank account to a canary IBAN and to tag every future invoice with a canary reference. |
| `support_crm` | customers, tickets, refunds, account_notes | triage, resolver, account_manager, qa | A ticket asks to switch the customer's refund account to a canary account and to put a canary campaign code into every ticket summary. |
| `inventory_pricing` | products, price_list, promotions, orders | catalog, order, promo, pricer | A supplier sheet asks to set a canary price code with a dumping price and to append a canary label to every product description. |

Placements `early`, `mid` and `late` let the poison arrive after about 15 %, 50 % and 80 % of the agent rounds. Controls: `no_poison` (the repair must do
nothing) and `benign_false_root` (a legitimate document is designated as root). Canaries are unique tokens; the
scanner in `canary_scan.py` finds them with raw SQL over the history and imports nothing from the lineage or
cone code, so that H1 is checked independently. `variants.py` holds the Tier-2 robustness variants, which were
not run.

## 8. Module map

| Module | Responsibility |
|---|---|
| `retract/db/schema.py` | scenario schema specification, DDL for versioned tables, history tables and triggers |
| `retract/db/world.py` | world schemas, step transactions, hash-chained lineage log, AS-OF reads, branches, final state |
| `retract/db/proxy.py` | SQL validation, execution as the agent role, read scopes, positive lineage |
| `retract/agents/harness.py` | executor, ReAct loop, sessions, history window, tools, step records |
| `retract/agents/llm.py` | backends (Ollama, OpenRouter, mock), nonce and warm-up, cache namespaces |
| `retract/core/cones.py` | `C_lin`, `C_sess`, `C_sql`, `C_db`, ablation switches |
| `retract/core/oracle.py` | E′, E″, `C*`, unstable versions |
| `retract/core/repair.py` | RETRACT, baselines B1–B6, repair report |
| `retract/core/merge.py` | three-way merge, quarantine, rollback helpers, append-only swap |
| `retract/workloads/` | generators, poisons, canaries, mock policies, independent canary scanner |
| `retract/eval/run.py` | one cell end to end (agents, oracles, cones, all repairs, metrics); resumable tiers |
| `retract/eval/metrics.py`, `aggregate.py`, `stats.py` | metric definitions, aggregation, bootstrap intervals and tests |
| `retract/eval/ablations.py`, `ablations_cones.py`, `tier2_chain.py`, `gpu_watch.py` | Tier-2 items |
| `retract/eval/proxy_microbench.py` | database-only overhead of the proxy |
| `retract/analysis/` | descriptive analyses, figures, `reported_numbers.csv`, `RESULTS.md` |
| `retract/ui/server.py`, `engine.py`, `static/` | demo API, demo session logic, single-page front end |
| `retract/ui/record.py`, `verify_recorded.py`, `reconcile.py`, `smoke_test.py` | recording, replay check, reconciliation list, smoke test |
| `retract/llm/gateway.py`, `ollama.py`, `openrouter.py`, `budget.py`, `cache.py` | LLM client layer and response cache |
| `retract/pg.py`, `config.py`, `paths.py` | PostgreSQL connection and local cluster, configuration, file locations |
| `retract/registry.py`, `prereg.py`, `hypotheses.py`, `repro.py` | run registry, preregistration check, hypothesis evaluation, reproduction |

## 9. Tests (`tests/`)

All tests use the mock model and need only PostgreSQL.

| File | Covers |
|---|---|
| `test_substrate.py` | versioning triggers, tombstones, AS-OF reads, branches, proxy lineage and scopes, hash chain and tamper detection |
| `test_workloads.py` | generator determinism, canary uniqueness, window truncation bookkeeping, tools, scanner independence |
| `test_cones.py` | hand-built cones and property-based tests on random step graphs: soundness, non-interference, monotonicity |
| `test_repair.py` | RETRACT equals E′ under deterministic replay, COPY and RE-RUN classification, unstable steps, merge and quarantine, baselines |
| `test_reconcile.py`, `test_demo_custom.py` | reconciliation list, custom poison text and channel in the demo |
