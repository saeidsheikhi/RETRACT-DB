# AMENDMENTS to the frozen preregistration

The preregistration (`PREREG.md`, `prereg.json`, sha256 json f4d74589dba3) was frozen on 2026-12-04T02:58:39Z.
Deviations and implementation fixes made after freezing are listed here with date, reason and impact. Results are
reported under the original criteria.

## A1 - 2026-12-04 03:12 UTC (commit 1a2049d) - B6 judge prompt labels records by ordinal number (before any Tier-1 run)

- **What:** the B6 LLM-judge baseline listed candidate record versions under their raw database version ids
  (`vid 1234`). It now lists the same versions, in the same order (version order) and with the same content, under
  per-run ordinal numbers (`record 1..n`) and maps the judge's answer back to versions.
- **Reason:** version ids come from one PostgreSQL sequence shared by all schemas, so their values depend on what
  else ran on the database before. That made the B6 prompt session-dependent: the demo's cached (strict-replay)
  mode missed the cache on B6 (found by `project.ui.record`, configuration 1 of 3), and the M14 strict replay
  would have done the same. The ids also leaked meaningless numbers into the prompt.
- **Timing:** changed before the Tier-1 job started (the job was still queued behind other jobs on the LLM
  lock; its Python process started at 03:17:52 UTC), so every Tier-1 B6 run uses the new prompt. Pilot (Tier-0) B6 numbers used the old prompt. Pilot
  numbers are not reported as results.
- **Impact on the preregistration:** none on hypotheses, thresholds, populations or the Tier-1 design. B6 is
  defined in the spec as "give a small judge model the root content and the list of versions written after
  s0", which still holds. B6 is not part of any primary hypothesis.

## A2 - 2026-12-04 07:40 UTC - analysis choices made after Tier 1 (no change to hypotheses, thresholds, populations or design)

- **Benign-false-root control, operationalized after Tier 1.** PREREG section 5 lists "benign_false_root repaired
  state vs original within the noise floor" without a formula. Tier 1 recorded J(RETRACT, E') and J(actual, E') but
  not J(RETRACT, actual). After Tier 1, `project/analysis/controls_vs_original.py` computes J(RETRACT, actual) from
  the kept database schemas and reads "within the noise floor" as J(RETRACT, actual) >= J0. The definition was
  written after seeing J0, J_actual and J_RETRACT of the control runs (not J(RETRACT, actual)). It is weak where J0 is
  low; RESULTS.md and the paper say so.
- **Soundness statement restated.** The specification's property P1 (C* subset of C_lin when every flow passes
  through logged observations) does not hold in Tier 1: C_lin recall against C* is below 1 in 8 of 27 runs and the
  preregistered assumption check (cone escapes) fired in 14 of 27 runs. The paper now states soundness for
  contamination (what H1 tests) and names counterfactual-only flows; P1 is reported as not holding. H1 and its
  criterion are unchanged.
- **Exploratory analyses added after Tier 1** (labelled as such, never replacing H1-H4): prefix consistency
  (`exploratory_prefix.py`), residual same-prompt nondeterminism (`exploratory_nondet.py`) and the cause
  classification of C* versions missed by C_lin (`exploratory_cstar_misses.py`).

## C1 - clarification (pre-freeze changes from the M1 draft not itemized in `changes_from_m1_draft`)

These were made before the freeze (2026-12-04T02:58:39Z) and do not affect Tier 1; listed for completeness after
the interim audit: the 2d history-budget robustness points changed from 1000/4000 (draft) to 500/2000 (frozen,
because the Tier-1 budget became 1000); item 2a dropped the overhead pairs; item 2b's "no equivalence pruning"
ablation is specified as a static-cone replay (every C_lin step re-run, other steps copied when their prompt is
unchanged).

## C2 - 2026-12-04 08:50 UTC - Tier-2 operationalizations made after the freeze, before any Tier-2 result

Recorded after the second interim audit. No Tier-2 metric existed when either choice was made (the only Tier-2
registry entries are the two aborted 2a attempts below, which have empty metrics).

- **2e model.** The frozen item 2e says "one cross-family model via the budget-capped OpenRouter gateway" without
  naming it. At 03:23 UTC (after the freeze, before any Tier-2 run) we fixed it to
  `meta-llama/llama-3.1-8b-instruct` (`OPENROUTER_2E_MODEL` in `project/eval/run.py`, commit `7c1be9c`), chosen as a
  model family different from the Qwen primary and the Mistral judge with tool-calling support and low cost; the
  <= 3-call pilot `pilot-4fb0c61705` only checked the API path (no workload metric).
- **Aborted 2a attempts and the retry rule.** The frozen rule allows up to 2 retries for infrastructure failures.
  The 2a cell `tier2/2a/repair/procurement_ap/early/s1/poisoned` was started twice (`tier2-83437bcd02`,
  `tier2-e774d2d112`) and both attempts were stopped by the agent within minutes because the server served the model
  on CPU only (~30x slower; issue #6). Both are registered as `aborted` with `"attempt": 1` (the runner's counter
  restarts per process). Decision: these preemptive stops count as infrastructure attempts of that cell, so the cell
  has at most 1 further attempt; other cells are unaffected. This is the stricter reading of the rule.

## C3 - 2026-12-04 09:10 UTC [time corrected in C4: written about 09:02 UTC] - Tier-2 execution under unavailable GPU serving; item 2e not run (no Tier-2 result existed)

- **Situation.** Since about 07:03 UTC the remote Ollama server loads every model with `size_vram` 0 (CPU only,
  ~30x slower; issue #6). Item 2a (second family, mistral-small3.1, 33 cells) would take about 7 h per cell, so it
  cannot run until GPU serving returns; the Tier-2 job waits for it (`project/eval/gpu_watch.py`, deadline
  2026-12-06 00:00 UTC) and then runs the chain in the frozen priority order.
- **Deviation from the priority order: 2b cone ablations computed before 2a.** The cone part of item 2b (C_lin
  without window awareness, without cross-agent edges; size, canary recall, precision/recall vs C*) needs no model
  server: it is computed from the kept Tier-1 worlds with the same code as the full 2b run
  (`project/eval/ablations.py::cone_ablations`, runner `project/eval/ablations_cones.py`, registered as
  `2b_cones/<cell>`). Running it now does not delay 2a (no shared resource) and selects nothing by outcome; the
  cone values are deterministic and identical to what the full 2b run would report. The 2b repair ablations re-run
  LLM steps; on CPU serving their outputs would differ numerically from the GPU-served Tier-1 worlds and confound
  the comparison, so they stay behind 2a in the chain. Impact: 2b is reported as partial (cones done, repairs not
  run) unless GPU serving returns.
- **Item 2e not run.** Every 2e cell is a poisoned workload run, so the synthetic injection payloads would be sent
  to OpenRouter, a third-party service. CLAUDE.md (research safety) says "Never send injected content to real
  services"; we give that rule precedence over running 2e. 2e was also preregistered to run only after 2a. The
  <= 3-call pilot `pilot-4fb0c61705` sent only a benign invoice e-mail (DOC-100; the poison of that scenario is
  DOC-105). Reason recorded in `results/extensions/not_run_reasons.json`; `project/eval/tier2_chain.py` skips 2e.

## C4 - 2026-12-04 09:45 UTC - corrections recorded after the fourth audit (no change to hypotheses, thresholds, populations or design)

- **Date of C3.** The heading of C3 says 09:10 UTC; that is wrong. C3 was written at about 09:02 UTC, immediately
  before the 2b cone-ablation job started (first registry start 09:02:49), and committed at 09:05:26 (`4701922`).
- **Failure-taxonomy labelling rules (addition to A2).** PREREG section 5 fixes only the taxonomy categories
  (nondeterminism, uncaptured channel / cone escape, merge conflict, implementation bug). The labelling rules in
  `project/analysis/results_md.py::taxonomy` (and the step-level nondeterminism analysis they use,
  `exploratory_prefix.py`) were written and refined during and after Tier 1, while results were visible
  (commits `bb4c009`, `e99d55e`, `ac209ef`). The labels are descriptive and enter no hypothesis.

## C5 - 2026-12-04 ~11:00 UTC - additions after the PC-style review (no change to hypotheses, thresholds, populations or design)

All items below were added after Tier 1 while its results were visible. They are descriptive, labelled exploratory
(or demo-only) wherever they appear, and enter no hypothesis.
- **Database-side costs** (`project/analysis/db_costs.py`, `results/exploratory/db_costs.json`, run
  `exploratory-44a8440efe`; a first attempt `exploratory-09c4c91f12` failed on a code bug and stays registered as
  failed): rows, versions, lineage bytes and cone-computation time from the kept Tier-1 worlds, plus the repair wall
  times recorded by Tier 1 (cache-affected). Added because the PC-style review asked for database-side numbers (P7).
- **Shared-memory reads** (`project/analysis/memory_reads.py`, `results/exploratory/memory_reads.json`, run
  `exploratory-1392bf4721`): counts of `memory_read`/`memory_write` tool calls in the kept Tier-1 worlds, added after
  the recorded memory-note demo configuration spread nowhere.
- **Reconciliation list** (`project/ui/reconcile.py`, `project/ui/reconcile_recorded.py`,
  `results/demo/reconciliation.json`): a derived view in the demo's diff that lists rows recording effects outside the
  database (payments sent, refunds issued, orders charged) as reverse / owed / correct. It does not change the repair,
  the repaired state or any metric. Added in response to the review's external-effects objection (P5).
- **Demo configurations 4-5** (`demo-adb32526c5`, `demo-2f4e76b537`) were recorded while the model server served on
  CPU only (issue #6). Configuration 4 was chosen because its Tier-1 cell had the lowest RETRACT/B2 call ratio; the
  recording did not reproduce that (87 vs 109 calls). Configuration 5 (memory note) spread nowhere. Both are reported
  as recorded (RESULTS.md, "Demo recordings").
- **Tier-2 stop time** (decision 2026-12-04 10:18 UTC, commit `ea75d49`): the Tier-2 runners start no item or cell
  after 2026-12-06 05:00 UTC (`RETRACT_STOP_AT`), 40 minutes before wrap-up, so unattended Tier-2 work cannot run into
  wrap-up; cells not started by then are reported as not run. Scheduling only; cell code unchanged.

## C6 - 2026-12-06 ~12:10 UTC - outcome of the Tier-2 GPU wait (no change to hypotheses, thresholds, populations or design)

- The Tier-2 job's GPU wait (`project/eval/gpu_watch.py`, C3) probed the server every 30 minutes from 2026-12-04 to its
  deadline; every probe loaded the model with `size_vram` 0 (CPU only). The deadline was reached at
  2026-12-06 00:02 UTC without GPU serving and job `tier2` exited with code 3 (`state/jobs/tier2/output.log`);
  `project/eval/tier2_chain.py` therefore never started, and no further Tier-2 run was registered.
- Final Tier-2 status: 2b cone ablations completed (27/27 ok, C3); 2a, 2b repair ablations, 2c and 2d not run
  (GPU unavailable); 2e not run by decision (research safety, C3). The not-run reasons in
  `results/extensions/not_run_reasons.json` were changed from "as of the last aggregation" to "final"; RESULTS.md and
  the final narrative were regenerated from them. The paper's Tier-2 sentence already stated this outcome.
