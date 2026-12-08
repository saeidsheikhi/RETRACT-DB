# Reproducing the results

There are three levels of reproduction. The first two run offline, from the files in this repository.

| Level | Command | Needs | What it shows |
|---|---|---|---|
| 1. Analysis | `bash scripts/reproduce.sh` | Python, PostgreSQL | Every reported number is regenerated from the per-cell result files and equals the committed value. |
| 2. Strict replay | `bash scripts/reproduce.sh --all` | Python, PostgreSQL | The system, run again on the recorded model outputs, yields the committed metrics of the Tier-1 cells. |
| 3. Live re-run | `python -m retract.eval.run --tier tier1 --out ...` | Ollama, models, GPU | A replication with new model samples. |

Run `bash scripts/setup.sh` first. The commands below assume the virtual environment is active
(`source .venv/bin/activate`) or that `python` is replaced by `.venv/bin/python`.

## Level 1: the analysis

```bash
python -m retract.repro --skip-replay      # or: bash scripts/reproduce.sh, which also replays one cell
```

The stage runs these steps and then compares the regenerated files with the committed ones:

| Step | Module | Output |
|---|---|---|
| Restore the Tier-1 schemas | `retract.archive_schemas --restore` | 231 schemas `t1r_*` in the database, from `results/raw/tier1_schemas.dump` |
| Aggregate | `retract.eval.aggregate --tier tier1` | `results/main/metrics.jsonl`, `results/main/summary.json` |
| Statistics | `retract.eval.stats` | `results/stats.json` |
| Hypotheses | `retract.hypotheses` | `results/hypotheses.json` |
| Descriptive analyses | `retract.analysis.context_carried`, `controls_vs_original`, `exploratory_prefix`, `exploratory_cstar_misses`, `exploratory_nondet`, `memory_reads` | `results/main/*.json`, `results/exploratory/*.json` |
| Demo reconciliation lists | `retract.ui.reconcile_recorded --repro` | `results/demo/reconciliation.json` |
| Tier-2 aggregation | `retract.eval.aggregate_tier2` | `results/extensions/summary.json`, `metrics.jsonl` |
| Figures and numbers | `retract.analysis.make_figures` | `results/figures/*.png`, `results/reported_numbers.csv` |
| Report | `retract.analysis.results_md` | `RESULTS.md` |

JSON files are compared structurally, ignoring generation timestamps; text files byte by byte; the figure images
are not compared. Afterwards the committed files are put back, so the working tree stays unchanged. If a file
differed, the report lists it and the regenerated version is kept under `results/tmp/repro/regenerated/`. The
report is `results/tmp/repro/report.json`; the exit status is 0 only if everything matched.

The schema restore is needed because four descriptive analyses read the database states of the Tier-1 runs. The
restore never overwrites an existing schema. `python -m retract.archive_schemas --check` verifies the dump
against the SHA-256 recorded in `results/main/schemas_archive.json`.

### Where a number comes from

`results/reported_numbers.csv` has three columns: the name of the number, its value as reported, and the file
it was computed from. `RESULTS.md` is generated from the same files. The chain for a Tier-1 number is:

```
results/main/runs/<cell>/cell.json      one file per cell, written by the run itself
  -> results/main/metrics.jsonl         retract.eval.aggregate
  -> results/stats.json                 retract.eval.stats       (bootstrap intervals, Wilcoxon tests, Holm)
  -> results/hypotheses.json            retract.hypotheses       (verdicts against preregistration/prereg.json)
  -> results/reported_numbers.csv, RESULTS.md
```

Every run, including failed and aborted ones, is listed in `results/registry.jsonl` with its run id, time,
configuration, seeds, models and status.

### Hypothesis verdicts

```bash
python -m retract.prereg       # checks preregistration/PREREG.md and prereg.json against SHA256SUMS
python -m retract hypotheses --metrics results/main/metrics.jsonl --out /tmp/hypotheses.json
```

The verdicts are computed mechanically from `prereg.json`: metric, aggregate, comparison, threshold and
population. The evaluation refuses to run if a preregistration file has changed.

## Level 2: strict replay

```bash
python -m retract.repro --skip-analysis                  # one Tier-1 cell (the fastest poisoned one)
python -m retract.repro --skip-analysis --cell tier1/base/repair/procurement_ap/early/s3/poisoned
python -m retract.repro --skip-analysis --cells all      # all 33 repair cells, about 1.5 minutes
```

A replayed cell executes everything again: the agents of the actual run, the oracles E′ and E″, all cones and
all seven repair methods, in fresh database schemas. Model calls are answered from the recorded cache with the
policy `only`, so no request can reach a server. All non-timing metrics of the new `cell.json` are then compared
with the committed one.

**Result on the validation machine: 30 of 33 cells identical, 3 cells not replayable.** The three cells are

- `tier1/base/repair/support_crm/mid/s1/poisoned`
- `tier1/base/repair/procurement_ap/mid/s1/poisoned`
- `tier1/base/repair/procurement_ap/early/s1/poisoned`

Each stops with a cache miss while executing E″, the cache-bypass repetition of the oracle. The cache stores one
response per request key, and a call with the bypass policy overwrites the stored response. Cells with the same
scenario and seed share cache namespaces. The likely explanation is therefore that a later cell with seed 1
(the six control cells also use seed 1) received a different sample for a request of E″, overwrote the earlier
response, and thereby changed the continuation that the earlier cell had followed. This is the same serving
nondeterminism that the noise floor measures. It does not affect the reported numbers of these cells, which
come from the `cell.json` files written when the cells ran. It does mean that for these three cells the
repository offers the recorded result but not an independent replay.

The nine overhead cells measure latency with lineage capture on and off. They are timing measurements and are
not replayed.

### The five demo configurations

```bash
python -m retract.ui.verify_recorded
```

replays the agents, the oracle and every recorded repair method of each prepared configuration and compares
cone sizes and per-method results with `results/demo/recorded.json`. All five replay identically.

## Level 3: running the evaluation with a live model

Requirements: an Ollama server with `qwen2.5:7b` and `mistral:latest` (`bash scripts/pull_models.sh`), a GPU,
and `OLLAMA_BASE_URL` in `.env` if the server is not local.

```bash
python -m retract doctor                                             # the Ollama line must be ok
python -m retract.eval.smoke --backend ollama --scenarios procurement_ap --seed 101 --placement early
python -m retract.eval.run --tier tier1 --out results/rerun/tier1    # 42 cells; about 3 h 45 min originally
```

Notes:

- Without `--out`, the runner uses `results/main/`, finds all 42 cells finished and does nothing. Give a new
  directory to run again. `results/rerun/` is ignored by git.
- The aggregation and analysis scripts read `results/main/`. They do not take the new directory into account;
  compare the new `cell.json` files with the committed ones yourself, or adapt the scripts.
- New runs are appended to `results/registry.jsonl` and their calls to `results/llm_calls.jsonl`.
- New responses are written to the local cache `cache/llm_cache.sqlite`. Delete this file to restore the
  recorded cache; it is unpacked again from `cache/llm_cache.sqlite.xz` on next use.
- A live run is a replication, not a bitwise reproduction: the server, the model build and the serving
  nondeterminism differ. Compare distributions, not single outputs.
- Pilot seeds (9001, 9002) are disjoint from the Tier-1 seeds (1, 2, 3). Pilot numbers in `results/pilot/` informed
  sizing and engineering only and are not results.

### Tier 2

The preregistration fixes the order of the Tier-2 items: 2a second model family, 2b ablations, 2c seeds 4 and 5,
2d robustness variants, 2e cross-family run through OpenRouter. In the study only the cone part of 2b was
completed (`results/extensions/2b_cones/`, 27 runs); the reasons for the others are recorded in
`results/extensions/not_run_reasons.json`.

```bash
python -m retract.eval.ablations_cones     # 2b, cone part: no model calls, needs the restored Tier-1 schemas
python -m retract.eval.tier2_chain         # all items in the frozen order; needs the live model server
```

Do not run item 2e, or any other poisoned workload, against a third-party API. See the safety note in the
README.

## Noise floor and oracle

- **E′** is the masked-root oracle: the full script executed from scratch with the roots masked on arrival, in
  its own cache namespace.
- **E″** repeats E′ with the cache bypassed.
- **J(A, B)** is the Jaccard agreement between two final database states.
- **J0 = J(E″, E′)** is the noise floor. If J0 is below 1, exact replay of the same script on the same server did
  not reproduce itself, and no repair can be expected to agree with E′ more closely than that.
- **H3a** compares the median of `J0 − J(RETRACT, E′)` over the poisoned runs with 0.02.

The engineering probes that led to the serving protocol are in `retract/probes/`, with their outputs in
`results/pilot/determinism_probe*.json`.
