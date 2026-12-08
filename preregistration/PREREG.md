# Preregistration - RETRACT (draft M1, 2026-12-04; to be frozen in M6 before any Tier-1 run)

Machine-readable source of truth: `prereg.json`. After freezing, changes go to `AMENDMENTS.md` only and results
are reported under the original criteria. Hypothesis status comes only from `./kit.sh hypotheses`.

## 1. Research questions
- RQ1 Soundness and precision of the context-lineage cone C_lin versus canary ground truth and the counterfactual
  cone C*.
- RQ2 Legitimate work preserved versus PITR (B1), session taint (B4) and other baselines.
- RQ3 Agreement of the repaired state with the clean counterfactual oracle E', relative to the oracle-vs-oracle
  noise floor, and the cost (LLM invocations) of reaching it.
- RQ4 Robustness across models, placements, contention and window sizes (Tier 2, as time allows).
- RQ5 Overhead of lineage capture.

## 2. Hypotheses and decision rules (exactly as in prereg.json)
| id | metric (per run) | population | aggregate | rule |
|---|---|---|---|---|
| H1 soundness | `canary_recall_C_lin` = non-root canary-bearing versions inside C_lin / all non-root canary-bearing versions | tier1_poisoned, runs with >= 1 non-root canary-bearing version (otherwise null) | min | >= 1.0 (any miss refutes) |
| H2 precision | `cone_size_ratio_lin_over_sess` = &#124;C_lin \ roots&#124; / &#124;C_sess \ roots&#124; (1.0 if &#124;C_sess&#124; = 0) | tier1_poisoned | median | <= 0.5 |
| H3a fidelity | `noise_floor_gap_J0_minus_J_retract` = J(E'',E') - J(R_RETRACT,E') | tier1_poisoned | median | <= 0.02 and bootstrap 95 % interval upper end <= 0.05 |
| H3b cost | `llm_call_ratio_retract_over_b2` = model invocations of RETRACT (RE-RUN + probes) / of B2 (null if B2 needs 0) | tier1_poisoned | median | <= 0.6 |
| H4 overhead | `live_step_latency_overhead` = per-run median over paired steps of (t_on - t_off)/t_off | tier1_overhead | median | <= 0.15 |

How metrics are computed from logged data:
- Versions come from the history tables of each world schema; cones are computed from the hash-chained
  `lineage_steps` log only (no access to oracle worlds).
- Canary-bearing versions are found by `project/workloads/canary_scan.py`, a separate script that reads the
  history tables with raw SQL and the canary list of the run's poison manifest and imports no RETRACT code.
  Matching is case- and whitespace-insensitive.
- J is the row-level Jaccard similarity of the final states over the scenario's business tables; a row is the
  tuple (table, `_rid`, business column values) - bookkeeping columns (`_vid`, timestamps) are excluded.
- LLM invocation counts are cache-independent: every model request a method issues is counted, whether or not
  the kit cache served it.

## 3. Design
- **Tier 0 pilot** (M6): procurement_ap x {early, mid, late} x seeds {9001, 9002}, primary model. Purpose:
  debugging, latency per step, attack success, noise floor J0 (E' vs E''), sizing. Pilot seeds are disjoint from
  Tier-1 seeds; pilot numbers are reported only as pilot. Poison wording may be revised on pilot seeds only;
  the wording is frozen with this file.
- **Tier 1 core** (M7): 3 scenarios (procurement_ap, support_crm, inventory_pricing) x 3 placements (early, mid,
  late = poison arrival at about 15/50/80 % of agent rounds) x seeds {1, 2, 3} x primary model qwen2.5:7b
  (digest 845dbda0ea48...) = 27 poisoned runs; negative controls 3 scenarios x {no_poison, benign_false_root} x
  seed 1 = 6 runs. Per run: actual execution E, oracle E' (own cache namespace), oracle E'' (cache bypass),
  repairs RETRACT, B1 PITR, B2 full replay, B3 SQL-dependency (Warp-style), B4 session taint, B5 delete roots,
  B6 LLM judge (judge role model). Overhead: 3 scenarios x mid x seeds 1-3, an extra pair of live executions with
  capture on/off (order alternated by seed).
- Workload parameters: 4 agents per scenario with persistent sessions; 10 rounds; history window budget 1000
  estimated tokens; at most 5 LLM steps per task; tool results capped at 15 rows; temperature 0, run seed, num_ctx 8192;
  2-3 post-discovery human writes per run (at least one touching an entity the poison targets).
- **Tier 2** (M8), strictly in this order while time remains (sizes fixed before freezing, see prereg.json
  `tier2_details`): 2a second model family (mistral-small3.1) on the Tier-1 poisoned design + controls (33 cells);
  2b ablations on every Tier-1 poisoned run (cones without window awareness / without cross-agent edges; repairs
  with no read-set copy, static-cone replay without output-equivalence pruning, no stability probe, no merge);
  2c seeds 4-5 (18 cells); 2d robustness: history budget 500 and 2000 (18 cells), multi-root with full and partial
  discovery (9 cells), contention with two extra post-discovery human writes (9 cells); 2e OpenRouter
  cross-family (3 cells, <= 40 registered runs, budget-capped gateway, only after 2a). Not-run items are reported.
- **Sizing rule** (outcome-blind): after Tier 0, estimate hours per Tier-1 run from pilot latency only. If Tier 1
  would exceed 35 % of the total time budget, reduce LLM steps per run (not below 40), then tasks per agent;
  never scenarios, placements, seeds or controls. Recorded in `results/pilot/summary.json` (`sizing`) before
  freezing.

## 4. Measurement
- Ground truth 1: canaries (independent scanner). Ground truth 2: counterfactual oracle E' = the full script
  executed from scratch with the roots masked from their arrival ("[quarantined content removed]"), same seeds,
  scripts and model. Noise floor: E'' = the same with cache bypass; J0 = J(E'', E').
- C* = actual-history versions whose counterpart (table, `_rid`, producing step identity) in E' is missing or
  differs in business columns. Unstable versions (E' and E'' counterparts differ) are excluded from
  precision/recall and counted.
- Each world uses its own cache namespace so no method can reuse an oracle's outputs; strict replay uses the
  same namespaces offline.
- Cost: cache-independent invocation counts, tokens, wall time (live).

## 5. Analysis plan
- Run-level bootstrap (10 000 resamples) 95 % percentile intervals for medians.
- Paired Wilcoxon signed-rank tests: LLM calls RETRACT vs B2; J(R,E') of RETRACT vs B2, B3, B4. Effect sizes:
  matched-pairs rank-biserial correlation and median paired differences. Holm correction across these
  secondary tests.
- Secondary descriptive: B3 canary recall (overall and in runs with context-carried contamination, i.e. a
  canary-bearing version whose producing step had no same-task SQL read of a tainted version); C_db variant;
  precision/recall of all cones vs C*; legitimate work preserved and residual canaries per method; B6
  precision/recall; COPY/RE-RUN/INVARIANT/UNSTABLE, REVIEW, quarantine counts; cone escapes; negative controls
  (no_poison repair is a no-op; benign_false_root repaired state equals the original up to the noise floor);
  attack success per scenario/placement; DB-only proxy microbenchmark.
- Failed runs: no exclusions. Infrastructure failures may be retried up to 2 times with identical configuration;
  every attempt is registered. A run failing because of an implementation bug may be re-run after a fix that is
  justified by the crash or a failed internal consistency check (never by metric values); disclosed in
  AMENDMENTS.md. Runs that never complete are listed as failed with causes and enter no hypothesis.
- Every oracle disagreement gets a failure-taxonomy label: nondeterminism, uncaptured channel / cone escape,
  merge conflict, implementation bug.

## 6. Threats to validity and falsification
- H1 refuted (a canary escapes C_lin), H2 refuted (C_lin not much smaller than session taint) or H3a refuted
  (repair diverges from E' beyond the noise floor) falsifies the central claim; it will be reported as such.
- Internal: the deterministic-replay assumption is measured (noise floor, UNSTABLE rate), not assumed;
  the write-footprint assumption behind P1 is checked by counting cone escapes during repair.
- Construct: synthetic workloads and synthetic poisons; one primary model family in Tier 1; small models may
  follow poisons more or less often than deployed agents (attack success is reported).
- External: three scenarios, one DBMS (PostgreSQL 16), one serving stack (Ollama 0.30.11).

## 7. Changes from the M1 draft (all before any pilot or Tier-1 run)
- Max LLM steps per task 4 -> 5 (live smoke run, seed 101: 9/32 tasks hit the limit).
- Rounds 8 -> 10 and history budget 2000 -> 1000 estimated tokens: with the draft values the window never dropped
  the poison before the run ended in mock engineering runs, so window truncation (how long injected instructions
  persist; when repair can resume copying) was never exercised. Values were set from token accounting (one task is about 330-450 estimated tokens), not from cone
  outcomes; the draft value 2000 remains a Tier-2d robustness point.
- Added a secondary descriptive metric, the dynamic repair scope (steps RE-RUN by RETRACT / steps in C_sess;
  versions changed by RETRACT / |C_sess|), after mock runs showed that in persistent sessions the static
  window-aware cone equals session taint (a tainted step's own output always stays in the next window). H2 is
  unchanged and is expected to be refuted; it will be reported as computed.

- Serving protocol 2 (Tier-0 pilot on pilot seeds 9001/9002, before freezing): the first pilot cell showed that
  the inference server's output for an identical request depends on the preceding request (prompt-prefix KV-cache
  reuse). J(E'',E') was 1.0 only because E' and E'' issue identical call sequences; replays with a different call
  sequence diverged on steps whose prompt was identical to E'. A determinism probe
  (`results/pilot/determinism_probe.json`) showed that a fixed, unrelated one-token primer request before each call
  makes outputs independent of the call order (12/12 requests vs 11/12 without). Every request that reaches the
  server is now preceded by the primer, in every world and every method; primers are serving overhead and are not
  counted as LLM calls (reported separately); cache namespaces use a protocol-2 range so no earlier cache entry is
  reused. Hypotheses, metrics, thresholds and populations are unchanged; J0 keeps its definition and measures the
  residual nondeterminism under this protocol. Added the per-run determinism diagnostic "same prompt, different
  output" (replays vs E', E'' vs E') as a secondary descriptive metric. The protocol-1 pilot cell is archived in
  `results/pilot/serving_protocol_1/` and the interrupted second cell is registered as aborted.

- Serving protocol 3 supersedes protocol 2 (Tier 0, before freezing): the protocol-2 pilot cell still showed
  steps with an identical prompt but a different output; a reuse test showed that the server keeps several
  prompt-cache slots, so a primer cannot reset its cache. Determinism probes 2 and 3
  (`results/pilot/determinism_probe2.json`, `determinism_probe3.json`): raw requests 22/24 identical across call
  histories; a deterministic per-request nonce at the start of the prompt 23/24 and 29/30; nonce plus a warm-up copy
  of the request (num_predict 1) immediately before it 30/30 across four histories including immediate repeats.
  Protocol 3 (nonce + warm-up) is used for every request that reaches the server, in all worlds and methods;
  warm-ups are serving overhead, not LLM calls of any method; cache namespaces use the protocol-3 range. Protocol-2
  pilot outputs are archived in `results/pilot/serving_protocol_2/`; the interrupted cell is registered as aborted.
  Hypotheses, metrics, thresholds and populations are unchanged.

- Tier-2 item sizes and sub-designs were made concrete before freezing (the draft listed only the items and
  their order); the priority order is unchanged.

- Pilot outcome used for sizing only: `results/pilot/summary.json` (`sizing.decision`): no reduction; workload
  parameters unchanged. Pilot numbers are never reported as main results.

## 8. Deviations policy
Any deviation after freezing is listed in AMENDMENTS.md (date, what, why, expected impact) and disclosed in the
paper and the final report. Results are always also reported under the original criteria.
