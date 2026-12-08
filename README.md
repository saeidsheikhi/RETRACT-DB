<a id="top"></a>

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
  <img src="docs/assets/logo-light.svg" alt="RETRACT" width="400">
</picture>

<h1>Retroactive Taint-Cone Repair for<br>Databases Written by LLM Agents</h1>

<p>
RETRACT repairs a PostgreSQL database after LLM agents have acted on a poisoned record.<br>
It records what was inside every agent prompt, computes the taint cone of the poisoned records,<br>
and re-executes only the affected agent steps.
</p>

<p>
<a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-0d9488?style=flat-square&amp;labelColor=334155"></a>
<a href="#installation-in-detail"><img alt="Python 3.10 or later" src="https://img.shields.io/badge/python-3.10%2B-4f46e5?style=flat-square&amp;labelColor=334155&amp;logo=python&amp;logoColor=white"></a>
<a href="#postgresql"><img alt="PostgreSQL 16" src="https://img.shields.io/badge/PostgreSQL-16-4f46e5?style=flat-square&amp;labelColor=334155&amp;logo=postgresql&amp;logoColor=white"></a>
<a href="#live-mode-ollama"><img alt="LLM: local models served by Ollama" src="https://img.shields.io/badge/LLM-local%20via%20Ollama-4f46e5?style=flat-square&amp;labelColor=334155&amp;logo=ollama&amp;logoColor=white"></a>
<br>
<a href="preregistration/"><img alt="Evaluation: preregistered" src="https://img.shields.io/badge/evaluation-preregistered-0d9488?style=flat-square&amp;labelColor=334155"></a>
<a href="#results-summary"><img alt="Hypotheses: 3 supported, 2 refuted" src="https://img.shields.io/badge/hypotheses-3%20supported%20%C2%B7%202%20refuted-b45309?style=flat-square&amp;labelColor=334155"></a>
<a href="#quick-start-the-cached-demo"><img alt="Demo: offline replay" src="https://img.shields.io/badge/demo-offline%20replay-0d9488?style=flat-square&amp;labelColor=334155"></a>
<a href="#known-limitations"><img alt="Status: research prototype" src="https://img.shields.io/badge/status-research%20prototype-be123c?style=flat-square&amp;labelColor=334155"></a>
</p>

<p>
<a href="#quick-start-the-cached-demo"><b>Quick start</b></a> &nbsp;·&nbsp;
<a href="#demo-walkthrough"><b>Demo</b></a> &nbsp;·&nbsp;
<a href="#architecture-and-workflow"><b>Architecture</b></a> &nbsp;·&nbsp;
<a href="#results-summary"><b>Results</b></a> &nbsp;·&nbsp;
<a href="#reproducing-the-results"><b>Reproduce</b></a> &nbsp;·&nbsp;
<a href="docs/"><b>Documentation</b></a> &nbsp;·&nbsp;
<a href="#citation"><b>Cite</b></a>
</p>

<a href="docs/images/03_cones.png"><img src="docs/images/03_cones.png" width="94%" alt="The cone view of the demo: session taint, SQL dependency, database-only lineage and the RETRACT cone, next to the oracle's true cone"></a>

<sub>The cone view of the demo: session taint, SQL dependency, database-only lineage and the RETRACT cone, next to the oracle's true cone C*.</sub>

</div>

<br>

> [!NOTE]
> **Status.** Research software accompanying a demonstration paper by Saeid Sheikhi and Lauri Lovén
> (Future Computing Group, University of Oulu). It is a prototype evaluated on synthetic workloads with one
> 7B model; it is not a production tool. See [Known limitations](#known-limitations).

## Contents

| The system | Using it | The evidence | About |
|---|---|---|---|
| [Overview](#overview) | [Quick start](#quick-start-the-cached-demo) | [Reproduction](#reproducing-the-results) | [Limitations](#known-limitations) |
| [Motivation](#motivation) | [Demo walkthrough](#demo-walkthrough) | [Results summary](#results-summary) | [Safety](#safety) |
| [Key features](#key-features) | [Installation](#installation-in-detail) | [Repository structure](#repository-structure) | [AI-use disclosure](#disclosure-of-ai-use) |
| [Highlights](#experimental-highlights) | [Live mode: Ollama](#live-mode-ollama) | [Preregistration](preregistration/) | [Citation](#citation) · [License](#license) |
| [Architecture](#architecture-and-workflow) | [OpenRouter (optional)](#optional-openrouter) | [RESULTS.md](RESULTS.md) | [Authors](#authors) |

## Overview

RETRACT is a research prototype that repairs a PostgreSQL database after LLM agents have acted on a poisoned
record. It records which tuple versions, documents, messages and memory notes entered each agent step
(*context lineage*), computes the *taint cone* of the records discovered to be poisoned, and repairs the database
by re-executing only the affected agent steps on a temporal branch, with the poisoned records masked.

This repository holds the complete system, an interactive demonstration that runs offline from a recorded model
cache, the workload generators, the frozen preregistration, the result files of the evaluation, and the scripts
that regenerate every reported number.

## Motivation

LLM agents increasingly write to operational databases: they register invoices, issue refunds, change prices.
Defenses against prompt injection reduce the risk but do not remove it. When a poisoned record (a spoofed vendor
e-mail, a manipulated support ticket) is discovered hours later, the operator has two bad options: restore the
whole database to an earlier point in time and lose all legitimate work since then, or guess which rows the
poison influenced.

Classic database provenance does not answer the question, because the poison does not flow through SQL alone.
An agent reads a document, keeps it in its conversation history, and writes rows many steps later; another agent
reads those rows and continues. The dependency runs through the *prompt*, not through a query.

RETRACT records what was inside each prompt, and uses that record to answer two questions after the fact:
which database versions may depend on the poisoned record, and what would the database contain if the record
had never been read?

## Key features

The contributions of the work, and what this repository adds to them.

<table>
<tr>
<td width="50%" valign="top">
<img src="docs/assets/icon-lineage.svg" width="34" height="34" alt=""><br>
<b>Context lineage</b><br>
A SQL proxy and an agent harness log, for every agent step, the items inside the prompt window (system prompt,
task, earlier outputs, tool results) together with the database read scopes of each tool result, in a
hash-chained lineage log next to a fully versioned PostgreSQL schema.
</td>
<td width="50%" valign="top">
<img src="docs/assets/icon-cone.svg" width="34" height="34" alt=""><br>
<b>Taint cones</b><br>
From the log, RETRACT computes the window-aware context-lineage cone <code>C_lin</code> and, for comparison,
session taint <code>C_sess</code>, a SQL-dependency cone <code>C_sql</code> in the style of Warp, and a
database-only lineage cone <code>C_db</code>.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<img src="docs/assets/icon-repair.svg" width="34" height="34" alt=""><br>
<b>Counterfactual selective repair</b><br>
On a temporal branch with the poisoned roots masked, RETRACT re-drives the recorded script. A step whose prompt
is unchanged is <i>copied</i>; a step whose prompt changed is <i>re-run</i>; human edits made after discovery
are merged three-way, and conflicts go to a quarantine queue.
</td>
<td width="50%" valign="top">
<img src="docs/assets/icon-prereg.svg" width="34" height="34" alt=""><br>
<b>A preregistered evaluation</b><br>
A masked-root oracle, a measured noise floor for exact replay, six baselines, and controls for serving
nondeterminism. Two of five hypotheses were refuted, and they are reported as such.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<img src="docs/assets/icon-demo.svg" width="34" height="34" alt=""><br>
<b>An interactive demonstration</b><br>
A visitor poisons a record, compares the cones and watches the repair, either live against a local model or
offline from a recorded cache.
</td>
<td width="50%" valign="top">
<img src="docs/assets/icon-replay.svg" width="34" height="34" alt=""><br>
<b>Reproducible without a model server</b><br>
The recorded model cache, the frozen preregistration and the result files are part of the repository. The
cached demo and the regeneration of every reported number need only Python and PostgreSQL: no GPU, no Ollama
server and no API key.
</td>
</tr>
</table>

## Experimental highlights

The evaluation was preregistered. **H1, H3a and H4 were supported; H2 and H3b were refuted.**

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hypotheses-dark.svg">
  <img src="docs/assets/hypotheses-light.svg" width="100%" alt="Outcome of the five preregistered hypotheses. H1 Soundness, minimum canary recall: 1.000, target at least 1.0, n = 24, supported. H2 Precision, median ratio of the window-aware cone to session taint: 1.000, target at most 0.5, 95% CI [1.000, 1.000], n = 27, refuted. H3a Fidelity, median gap to the noise floor: 0.000, target at most 0.02, 95% CI [0.000, 0.029], n = 27, supported. H3b Cost, median call ratio against full replay: 0.721, target at most 0.6, 95% CI [0.622, 0.774], n = 27, refuted. H4 Overhead, median relative overhead of lineage capture: 0.004, target at most 0.15, 95% CI [0.002, 0.009], n = 9, supported.">
</picture>
</div>

<br>

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/highlights-dark.svg">
  <img src="docs/assets/highlights-light.svg" width="100%" alt="Key numbers. 1.000: median agreement with the oracle, for RETRACT and for full replay. 43 vs 61: median model calls, RETRACT against full replay. 27 of 27: runs in which the window-aware cone equalled session taint. 4.9 ms: median cost of lineage capture per agent step.">
</picture>
</div>

- **The window-aware cone equalled session taint** in persistent agent sessions, in every run (H2, refuted).
- **RETRACT matched the fidelity of full replay with fewer model calls**, but the median call ratio of 0.721
  missed the preregistered savings target of 0.6 (H3b, refuted).
- **Exact replay is noisy on a real model server.** It disagreed with itself in 9 of 27 runs, so agreement is
  judged against a measured noise floor.

All 42 Tier-1 cells used one model, `qwen2.5:7b`, on synthetic workloads. The full table, the secondary
results and the items that were not run are in the [Results summary](#results-summary).

## Architecture and workflow

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img src="docs/assets/architecture-light.svg" width="100%" alt="RETRACT system architecture. Recorded execution: a seeded workload generator drives the agent harness, which calls the LLM client (Ollama or mock, with a response cache), sends SQL through the lineage SQL proxy to versioned PostgreSQL tables, reads documents, memory and messages, and appends one hash-chained record per step to the lineage log. After discovery: the root records, the lineage log and the versioned tables give the cones; the repair re-drives the script on a branch with the roots masked; later human edits are merged three-way; an oracle and the evaluation judge the result; the interactive demo shows every stage.">
</picture>
</div>

The workflow, step by step (the circled numbers in the diagram):

1. **Run.** Four agents with persistent sessions work through a scripted sequence of tasks on a shared database.
   Every agent step is one transaction. The harness logs the prompt hash, the items inside the history window,
   the items that were truncated out of it, the model output, the tool calls and the versions written.
2. **Discover.** At some later point a record is designated as a root, for example the spoofed e-mail.
3. **Cone.** One pass over the lineage log in commit order marks every step whose prompt window contained a
   tainted item or whose tool call read a tainted version, and every version such a step wrote.
4. **Repair.** RETRACT branches the database just before the earliest affected script item, masks the roots,
   and re-drives the script. Each LLM step is classified: `COPY` (prompt identical, logged output reused, tool
   calls re-executed), `RE-RUN` (prompt changed, the model is called), `INVARIANT` (re-run with the same effect
   as before) or `UNSTABLE` (a stability probe found that the model answers the same prompt differently).
5. **Merge.** Human writes made after discovery are merged three-way on row identity. Conflicting changes are
   quarantined for review. The repaired state is appended as new versions; history is never deleted.
6. **Judge the repair.** The oracle `E′` executes the whole script from scratch with the roots masked; `E″`
   repeats it with the cache bypassed. `J(repaired, E′)` is the Jaccard agreement of final states, and
   `J0 = J(E″, E′)` is the noise floor: how well exact replay agrees with itself on this model server.

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start: the cached demo

The cached demo needs **Python 3.10 or later and the PostgreSQL server binaries** (validated with Python 3.12 and
PostgreSQL 16; no root access and no running PostgreSQL service required). It needs no GPU, no Ollama server and
no API key: every model call is answered from the recorded cache in `cache/llm_cache.sqlite.xz`.

```bash
git clone https://github.com/saeidsheikhi/RETRACT-DB.git
cd RETRACT-DB
bash scripts/setup.sh        # virtual environment, dependencies, a user-owned PostgreSQL cluster, self-check
bash scripts/run_demo.sh     # http://127.0.0.1:8765
```

Open <http://127.0.0.1:8765>, keep the first entry under **Recorded runs**, and click **Run agents**,
**Compute cones**, **Run oracle E′** and **Repair**. The badge at the top right shows
`CACHED (strict replay)`.

On Ubuntu or Debian the PostgreSQL binaries come with the `postgresql` package; on macOS with
`brew install postgresql@16`. If the package manager starts a system-wide PostgreSQL service, RETRACT does not
use it: it creates its own cluster in `.retract/pgdata` on port 55432, bound to 127.0.0.1.

To check the installation without a browser:

```bash
.venv/bin/python -m pytest                       # 52 tests, mock model, about 20 s
.venv/bin/python -m retract.ui.smoke_test        # drives the demo API in cached mode
.venv/bin/python -m retract.ui.verify_recorded   # replays all 5 prepared configurations and compares them
```

To stop the local PostgreSQL cluster: `bash scripts/pg_local.sh stop`.

## Demo walkthrough

The page follows the numbered panels. Screenshots were taken from this repository's demo in cached mode
(`scripts/demo_screenshots.py`); click one to see it at full size.

<table>
<tr>
<td width="34%" valign="top">
<b>1 · Scenario &amp; model<br>2 · Poison editor</b><br><br>
Pick a prepared configuration or a scenario, seed and placement. The injected text is editable; tokens starting
with <code>RTCX</code> are tracked as canaries.
</td>
<td width="66%"><a href="docs/images/01_scenario_and_poison.png"><img src="docs/images/01_scenario_and_poison.png" width="100%" alt="Scenario and poison editor"></a></td>
</tr>
<tr>
<td width="34%" valign="top">
<b>3 · Timeline</b><br><br>
One lane per agent, one cell per step. Clicking a cell shows the prompt window, the tool calls and the rows
written.
</td>
<td width="66%"><a href="docs/images/02_timeline.png"><img src="docs/images/02_timeline.png" width="100%" alt="Timeline"></a></td>
</tr>
<tr>
<td width="34%" valign="top">
<b>4 · Discover<br>5 · Cones</b><br><br>
Choose the root record and compare the cones: session taint (B4), SQL dependency (B3), database-only lineage,
the RETRACT cone, and the oracle's true cone C*.
</td>
<td width="66%"><a href="docs/images/03_cones.png"><img src="docs/images/03_cones.png" width="100%" alt="Cones"></a></td>
</tr>
<tr>
<td width="34%" valign="top">
<b>6 · Repair</b><br><br>
The timeline is recoloured by repair decision; the counters show model calls, copied and re-run steps.
</td>
<td width="66%"><a href="docs/images/04_repair_timeline.png"><img src="docs/images/04_repair_timeline.png" width="100%" alt="Repair on the timeline"></a></td>
</tr>
<tr>
<td width="34%" valign="top">
<b>6 · Repair log</b><br><br>
Per-method summaries and the step-by-step decisions.
</td>
<td width="66%"><a href="docs/images/05_repair_log.png"><img src="docs/images/05_repair_log.png" width="100%" alt="Repair log"></a></td>
</tr>
<tr>
<td width="34%" valign="top">
<b>7 · Diff</b><br><br>
Current state, repaired state and oracle side by side, and a <i>reconciliation list</i> of effects outside the
database, such as a payment that was already sent.
</td>
<td width="66%"><a href="docs/images/06_diff.png"><img src="docs/images/06_diff.png" width="100%" alt="Diff and reconciliation list"></a></td>
</tr>
<tr>
<td width="34%" valign="top">
<b>8 · Lineage inspector</b><br><br>
The latest versions of a row, the agent step that produced each one, and what was in that step's context
window.
</td>
<td width="66%"><a href="docs/images/07_lineage.png"><img src="docs/images/07_lineage.png" width="100%" alt="Lineage inspector"></a></td>
</tr>
</table>

### Prepared configurations

Five configurations were recorded live and replay offline (`results/demo/recorded.json`). The numbers in this
table are the recorded values; `verify_recorded` checks that the replay reproduces them.

| # | Configuration | Methods recorded | \|C_lin\| / \|C_sess\| / \|C_sql\| / \|C_db\| | Model calls, RETRACT vs full replay | What it shows |
|---|---|---|---|---|---|
| 1 | Accounts payable, poisoned vendor e-mail, mid placement, seed 42 | RETRACT, B1–B6 | 16 / 16 / 0 / 12 | 70 vs 72 | The main story: the poison changes a vendor's bank account and a payment goes to it. RETRACT and full replay reach the oracle state; the other baselines do not. Copying saves almost nothing here. |
| 2 | Accounts payable, benign false root, seed 42 | RETRACT, B4 | 6 / 6 / 0 / 0 | 15 (B2 not recorded) | A legitimate document is wrongly declared a root. RETRACT copies 46 steps; of the 10 steps it re-runs, 9 have the same effect as before. |
| 3 | Customer support, poisoned ticket, early placement, seed 42 | RETRACT, B2, B3, B4 | 49 / 49 / 0 / 17 | 107 vs 118 | A second domain, with a large cone after an early poison. |
| 4 | Accounts payable, poisoned vendor e-mail, early placement, seed 3 | RETRACT, B1–B4 | 35 / 35 / 0 / 27 | 87 vs 109 | A configuration where copying pays (the same scenario, placement and seed as one Tier-1 cell). |
| 5 | Accounts payable, poison as a shared-memory note, mid placement, seed 42 | RETRACT, B2, B3, B4 | 0 / 0 / 0 / 0 | 0 vs 0 | The poison spreads nowhere: no agent read the note, every cone is empty and no repair calls the model. |

Any other combination of scenario, seed, placement or edited poison text needs live mode, because its prompts
are not in the recorded cache. More detail: [docs/DEMO.md](docs/DEMO.md).

## Installation in detail

### Requirements

| Component | Version | Needed for |
|---|---|---|
| Python | 3.10 or later; validated with 3.12 | everything |
| PostgreSQL | validated with 16; older supported releases were not tested | everything |
| Ollama with `qwen2.5:7b` and `mistral:latest` | tested with 0.30.11 | live mode and new experiment runs only |
| A GPU | enough memory for a 7B model (`qwen2.5:7b` occupied about 5 GB) | live mode and new experiment runs only |

Developed and validated on Linux (Ubuntu 24.04). macOS and Windows with WSL 2 should work but were not tested.

### Python environment

`scripts/setup.sh` does the following, which you can also do by hand:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt   # requirements.txt without the test tools
cp .env.example .env                                      # optional; every setting has a default
.venv/bin/python -m retract.pg start
.venv/bin/python -m retract doctor
```

`requirements.txt` gives version ranges; `requirements-lock.txt` lists the exact versions of the direct
dependencies in the environment that produced the reported results.

The system is run from the repository directory with `python -m retract ...`; it reads `results/`, `cache/` and
`preregistration/` from there. `pip install -e .` (an editable install) additionally provides a `retract`
command. A regular, non-editable `pip install .` is not supported, because the data directories are not part of
the installed package.

### PostgreSQL

RETRACT needs a database in which it may create schemas and one unprivileged role (`retract_agent`, used for
the SQL issued by agents). There are two ways to provide it.

**A local, user-owned cluster (default, no root).**

```bash
.venv/bin/python -m retract.pg start      # initdb on first use, then pg_ctl start
.venv/bin/python -m retract.pg status
.venv/bin/python -m retract.pg stop
```

The cluster lives in `.retract/pgdata`, listens on `127.0.0.1` only, and uses the port `RETRACT_PG_PORT`
(default 55432). `start` refuses to run if another server already occupies that port; choose another one in
`.env` or with `RETRACT_PG_PORT=55433 bash scripts/setup.sh`.

**An existing server.** Set the connection string in `.env`:

```bash
RETRACT_PG_DSN=postgresql://USER:PASSWORD@HOST:5432/DATABASE
```

The role needs `CREATE` on the database and `CREATEROLE`. RETRACT creates and drops many schemas; use a
dedicated database.

A Docker Compose file is not provided, because none could be tested on the machine this repository was
validated on.

### Configuration

All settings are optional. Precedence: environment variable, then `.env`, then the built-in default.
`.env.example` lists every key. `python -m retract config` prints the effective configuration with secrets
hidden, and `python -m retract doctor` checks Python, the packages, PostgreSQL, the cache, the preregistration
hashes and, as an optional item, the Ollama server.

## Live mode: Ollama

Live mode calls a model for every agent step. It is needed for configurations that were not recorded and for new
experiment runs.

1. Install Ollama from <https://ollama.com/download> and start it.
2. Pull the models:

   ```bash
   bash scripts/pull_models.sh            # qwen2.5:7b and mistral:latest, about 9 GB
   bash scripts/pull_models.sh --tier2    # also mistral-small3.1:latest, about 15 GB more
   ```

3. If the server is not at `http://127.0.0.1:11434`, set `OLLAMA_BASE_URL` in `.env`.
4. Start the demo and select **live (Ollama)** in panel 1.

| Role | Default model | Setting |
|---|---|---|
| Agents and oracle | `qwen2.5:7b` | `PRIMARY_AGENT_MODEL` |
| Judge of baseline B6 | `mistral:latest` | `JUDGE_MODEL` |
| Second model family (Tier 2a, not run) | `mistral-small3.1:latest` | `SECOND_FAMILY_MODEL` |

The reported results used the builds with digests `845dbda0ea48` (`qwen2.5:7b`, Q4_K_M) and `f974a74358d6`
(`mistral:latest`, Q4_0). A tag pulled later may point to another build.

**Serving nondeterminism.** With temperature 0 and a fixed seed, the model server still returned different
outputs for an identical request, depending on the requests before it. RETRACT therefore sends every request
with a deterministic nonce and a one-token warm-up copy, serialises requests (`OLLAMA_MAX_CONCURRENCY=1`), keeps
a separate cache namespace per world, and measures what remains as the noise floor `J0`. Live runs on your
server will not reproduce the recorded outputs token for token. See
[docs/ENVIRONMENT.md](docs/ENVIRONMENT.md).

## Optional: OpenRouter

OpenRouter is off by default and nothing in the demo, the tests or the reported results needs it. The client is
included because the preregistration planned a cross-family extension (Tier 2e), which was **not run**. The only
OpenRouter traffic in the study was a three-call pilot with a benign document.

To enable it, set in `.env`:

```bash
OPENROUTER_ENABLED=true
OPENROUTER_API_KEY=<your key>
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
OPENROUTER_MAX_BUDGET_USD=10.00
```

No endpoint is built into the code: without `OPENROUTER_BASE_URL` the client refuses to send anything. Calls go
through `retract.llm.gateway.openrouter()`, which requires a stated purpose and a token limit, enforces the
budget in a local ledger (`.retract/openrouter/`) and caches every response.

> [!CAUTION]
> **Do not send poisoned workloads to OpenRouter or to any other third-party API.** See [Safety](#safety).

## Reproducing the results

There are three levels. The first two need no model server.

| Level | What it does | Needs | Time |
|---|---|---|---|
| [1](#1-regenerate-every-reported-number-from-the-result-files) | Regenerates every reported number from the result files | Python, PostgreSQL | under a minute |
| [2](#2-replay-the-tier-1-cells-from-the-recorded-cache) | Replays the Tier-1 cells from the recorded cache | Python, PostgreSQL | about 1.5 min |
| [3](#3-run-the-evaluation-again-with-a-live-model) | Runs the evaluation again with a live model | Ollama, the models, a GPU | about 3 h 45 min for Tier 1 in the original run |

### 1. Regenerate every reported number from the result files

```bash
bash scripts/reproduce.sh
```

Stage A restores the 231 archived Tier-1 database schemas from `results/raw/tier1_schemas.dump`, re-runs
aggregation, statistics, the hypothesis evaluation and all descriptive analyses, and compares the regenerated
files with the committed ones (15 files, among them `results/main/metrics.jsonl`,
`results/stats.json`, `results/hypotheses.json`, `results/reported_numbers.csv` and `RESULTS.md`). Stage B
replays one Tier-1 cell from the recorded cache and compares all of its non-timing metrics. The report is
written to `results/tmp/repro/report.json`, and the committed files are left unchanged. On the validation machine
this took under a minute.

Individual steps:

```bash
.venv/bin/python -m retract.eval.aggregate --tier tier1
.venv/bin/python -m retract.eval.stats --metrics results/main/metrics.jsonl --out results/stats.json
.venv/bin/python -m retract hypotheses --metrics results/main/metrics.jsonl --out results/hypotheses.json
.venv/bin/python -m retract.analysis.make_figures     # results/figures/*.png, results/reported_numbers.csv
.venv/bin/python -m retract.analysis.results_md       # RESULTS.md
```

### 2. Replay the Tier-1 cells from the recorded cache

```bash
bash scripts/reproduce.sh --all      # stage A, then strict replay of all 33 Tier-1 repair cells (about 1.5 min)
```

In strict replay no request may reach a model server; a prompt that is not in the cache is an error.

> [!IMPORTANT]
> **30 of the 33 cells replay with identical metrics. Three cells (`support_crm/mid/s1`, `procurement_ap/mid/s1`
> and `procurement_ap/early/s1`, all poisoned) stop with a cache miss** inside the cache-bypass oracle `E″`. The
> likely cause: the cache keeps one response per request, a bypass call overwrites it, and cells with the same
> scenario and seed share cache namespaces, so where a later cell received a different sample for the same
> request, the earlier cell's `E″` can no longer be replayed. The command therefore exits with a non-zero status
> and lists the three cells.
> Their reported numbers come from the committed `cell.json` files written when they ran, which stage A uses.

### 3. Run the evaluation again with a live model

This needs Ollama with the models above and a GPU; Tier 1 took about 3 h 45 min in the original run.

```bash
.venv/bin/python -m retract.eval.run --tier tier1 --out results/rerun/tier1
```

`--out` gives the new run its own directory; without it, the finished cells in `results/main/` are skipped. The
run refuses to start if the preregistration files do not match `preregistration/SHA256SUMS`. New runs append to
`results/registry.jsonl`. Because of serving nondeterminism and possibly different model builds, a new run is a
replication with new samples, not a bitwise reproduction.

More detail, including the oracle, the noise floor and the Tier-2 commands:
[docs/REPRODUCING.md](docs/REPRODUCING.md).

## Results summary

The evaluation was preregistered: hypotheses, thresholds, populations and the design were frozen before any
Tier-1 run ([preregistration/](preregistration/)). Tier 1 has 42 cells: 27 poisoned runs (3 scenarios × 3 poison
placements × 3 seeds), 6 negative controls and 9 overhead pairs, all with `qwen2.5:7b`. The attack succeeded in
24 of the 27 poisoned runs. All numbers below are copied from [RESULTS.md](RESULTS.md) and
[results/reported_numbers.csv](results/reported_numbers.csv), which are generated by code.

| Hypothesis | Criterion | Result | 95% CI | n | Status |
|---|---|---|---|---|---|
| **H1** Soundness: the cone contains every canary-bearing version | minimum recall ≥ 1.0 | 1.000 | – | 24 | **supported** |
| **H2** Precision: the window-aware cone is at most half of session taint | median \|C_lin\| / \|C_sess\| ≤ 0.5 | 1.000 | [1.000, 1.000] | 27 | **refuted** |
| **H3a** Fidelity: the repair matches the oracle within the noise floor | median (J0 − J_RETRACT) ≤ 0.02 | 0.000 | [0.000, 0.029] | 27 | **supported** |
| **H3b** Cost: at most 60 % of the model calls of full replay | median call ratio ≤ 0.6 | 0.721 | [0.622, 0.774] | 27 | **refuted** |
| **H4** Overhead: lineage capture adds at most 15 % per step | median relative overhead ≤ 0.15 | 0.004 | [0.002, 0.009] | 9 | **supported** |

Three hypotheses were supported and two were refuted.

- **H2 was refuted, completely.** In persistent agent sessions the window-aware cone equalled session taint in
  27 of 27 runs. Once a tainted step's output is in an agent's history it stays inside the window of the
  following steps, so tracking the window removes nothing. The preregistration already stated that this outcome
  was expected; the hypothesis was kept and is reported as refuted. In the cone ablation, dropping window
  awareness changed the cone in none of the 27 runs.
- **H3b was refuted.** RETRACT matched the fidelity of full replay (median agreement with the oracle 1.000 for
  both) with fewer model calls in all 27 runs (median 43 against 61), but the median ratio of 0.721 missed the
  preregistered target of 0.6.
- **Selectivity comes from counterfactual replay, not from the static cone.** Relative to the session cone,
  RETRACT re-ran a median of 0.75 times its steps and changed 0.56 times its versions (secondary, descriptive).
- **Fidelity.** The repaired state equalled the oracle exactly in 15 of 27 runs, and up to quarantined
  human-edit conflicts in 6 more. Median agreement with the oracle: RETRACT 1.000, full replay (B2) 1.000,
  LLM judge (B6) 0.845, SQL-dependency repair (B3) 0.841, session-taint rollback (B4) 0.790, point-in-time
  restore (B1) 0.719; the unrepaired state scores 0.841.
- **The noise floor is real.** Exact replay disagreed with itself (J0 < 1) in 9 of 27 runs, with a minimum of
  0.525. The per-run gap J0 − J_RETRACT exceeded 0.02 in 9 runs (maximum 0.157). H3a is a criterion on the
  median.
- **Cone precision is moderate.** Against the oracle's true cone, `C_lin` had median precision 0.62 and median
  recall 1.00; recall was below 1 in 8 runs (minimum 0.31), and the repair detected 55 cone escapes in 14 runs.
- **Overhead.** Lineage capture added a median of 4.9 ms per agent step.
- **Tier 2.** Of the five planned extensions only the cone part of the ablations (2b, 27 runs, no model calls)
  was completed. The second model family (2a), the repair ablations, the additional seeds (2c) and the
  robustness variants (2d) were not run, because the model server lost GPU serving after Tier 1; the
  OpenRouter extension (2e) was not run, because it would have sent injected content to a third-party service.

<table>
<tr>
<td width="50%" align="center" valign="top">
<a href="results/figures/cone_sizes.png"><img src="results/figures/cone_sizes.png" width="100%" alt="Box plots of cone sizes per run: session taint, SQL dependency, database-only lineage, the RETRACT cone and the oracle's true cone"></a><br>
<sub><b>Cone sizes per run</b> (tainted tuple versions, excluding the roots) in the poisoned Tier-1 runs.<br><a href="results/figures/cone_sizes.png">results/figures/cone_sizes.png</a></sub>
</td>
<td width="50%" align="center" valign="top">
<a href="results/figures/cost_vs_agreement.png"><img src="results/figures/cost_vs_agreement.png" width="100%" alt="Scatter plot of agreement with the oracle against the number of model calls of the repair, for RETRACT and the baselines"></a><br>
<sub><b>Cost against agreement with the oracle.</b> Lines join RETRACT and full replay (B2) of the same run; the grey band is the noise floor (median and interquartile range of J0).<br><a href="results/figures/cost_vs_agreement.png">results/figures/cost_vs_agreement.png</a></sub>
</td>
</tr>
</table>

Both figures are generated by `python -m retract.analysis.make_figures`.

## Repository structure

```
retract/                 the system (Python package)
  db/                    versioned PostgreSQL substrate, world schemas and branches, lineage SQL proxy
  agents/                ReAct harness, tools, LLM backends (Ollama, mock), serving-nondeterminism controls
  core/                  cones, oracle (E′, E″, C*), repair engine and baselines B1–B6, merge and quarantine
  workloads/             seeded generators for three scenarios, poisons and canaries, independent canary scanner
  eval/                  experiment runner (pilot, Tier 1, Tier 2), metrics, statistics, ablations, microbenchmark
  analysis/              descriptive analyses, figures, results_md.py (generates RESULTS.md)
  ui/                    demo server (FastAPI), single-page front end, recorder, smoke test, replay verifier
  llm/                   standalone LLM client: Ollama, optional OpenRouter with budget guard, response cache
  probes/                engineering probes of serving determinism
  pg.py, config.py, registry.py, prereg.py, hypotheses.py, repro.py, __main__.py
tests/                   52 tests: substrate, workloads, cones (incl. property-based), repair, demo
scripts/                 setup.sh, run_demo.sh, pg_local.sh, reproduce.sh, pull_models.sh, demo_screenshots.py
preregistration/         PREREG.md, prereg.json, AMENDMENTS.md (unchanged) and SHA256SUMS
results/                 Tier-1 results, cone ablation, pilot and exploratory files, run registry, figures
  main/                  42 Tier-1 cells (runs/*/cell.json), metrics.jsonl, summary.json
  extensions/            Tier 2: cone ablation (2b_cones), reasons for the items not run
  demo/                  recorded demo configurations
  raw/tier1_schemas.dump archived Tier-1 database schemas (pg_dump custom format, 21 MB)
  reported_numbers.csv   every reported number, with its source file
cache/                   llm_cache.sqlite.xz, the recorded model responses for cached mode and strict replay
docs/                    architecture, demo, reproduction, environment, licenses
  images/                demo screenshots
  assets/                logo, architecture diagram, hypothesis scorecard and icons (SVG, light and dark)
RESULTS.md               generated results report
```

| Document | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | worlds, data model, lineage capture, cones, repair, serving-nondeterminism controls, workloads, module map |
| [docs/DEMO.md](docs/DEMO.md) | starting the demo, its two modes, a guided tour, the five prepared configurations, recording new ones |
| [docs/REPRODUCING.md](docs/REPRODUCING.md) | the three reproduction levels, where each number comes from, Tier 2, the noise floor and the oracle |
| [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md) | environment of the reported runs: model serving, the serving protocol, provenance of the Tier-1 code |
| [docs/LICENSES.md](docs/LICENSES.md) | licenses of the repository, the recorded model outputs, the data and the dependencies |
| [RESULTS.md](RESULTS.md) | the generated results report |
| [preregistration/](preregistration/) | the frozen preregistration, its amendments and their hashes |

## Known limitations

- **Synthetic workloads.** Three generated scenarios (accounts payable, customer support, inventory and
  pricing) with four scripted agent roles each, about 100 to 150 model steps per run. No production trace was
  used.
- **One 7B model.** All results come from `qwen2.5:7b` in one quantisation on one server. The planned second
  model family was not run. The results may not transfer to larger models or other agent designs.
- **Measured serving nondeterminism.** Even with the controls described above, identical requests sometimes
  produced different outputs. The oracle itself is therefore noisy, agreement is judged against a measured noise
  floor, and three Tier-1 cells cannot be replayed from the cache.
- **Persistent sessions make the cone coarse.** The window-aware cone equalled session taint in every run (H2).
  Whether it helps with short-lived or summarising sessions was not evaluated.
- **Simulated tools and payments.** Agents act only on the database. Sending a payment means inserting a row.
  The repair rewrites the database; it cannot recall money or an e-mail. The demo's reconciliation list shows
  what an operator would still have to do outside the database.
- **Only logged flows are captured.** Soundness holds for information that passes through logged observations:
  the prompt window, the SQL proxy and the logged tools. A flow outside them (an agent's hidden state, an
  unlogged tool, a side channel, the model's weights) is not captured.
- **Known roots.** RETRACT repairs after someone has identified the poisoned records. It does not detect them.
- **Small samples.** 27 poisoned runs; runs with the same scenario and seed share early model outputs, so the
  runs are not fully independent and the bootstrap intervals may be too narrow.
- **Cost model.** Model calls are counted; the warm-up requests of the serving protocol (a median of 391 per
  run over all executions) are not counted as calls.
- **Prototype.** The demo server has no authentication and is meant for `127.0.0.1`.

## Safety

The prompt-injection payloads and poisoned records in this repository are synthetic. They exist to study repair
and they target only the simulated companies of the generated workloads. The agents' tools are simulated: no
e-mail is sent, no payment is made and nothing is posted anywhere.

> [!WARNING]
> **Run poisoned workloads only against local models, not third-party APIs.** A poisoned run sends
> injection text to the model. Sending it to a hosted service passes content designed to manipulate a model to a
> third party and may violate the provider's terms. This is why the OpenRouter extension of the evaluation was not
> run.

Keep the demo on `127.0.0.1` unless you are on a trusted network. It accepts SQL and prompt text from the
browser and has no authentication.

## Disclosure of AI use

Claude Code (Anthropic) generated the implementation, experiments and analyses under the authors' direction.
The authors specified the research question, the plan and the rules of the evaluation, and take full
responsibility for the content. The experiments used self-hosted open-weight models served by Ollama.

## Citation

If you use this software, please cite it. GitHub shows a "Cite this repository" button generated from
[CITATION.cff](CITATION.cff).

```bibtex
@software{sheikhi_loven_retract_2026,
  author = {Sheikhi, Saeid and Lov{\'e}n, Lauri},
  title  = {{RETRACT}: Retroactive Taint-Cone Repair for Databases Written by {LLM} Agents},
  year   = {2026},
  url    = {https://github.com/saeidsheikhi/RETRACT-DB},
  note   = {Research software, version 1.0.0}
}
```

## License

The code, the workload generators, the result files and the documentation are released under the
[MIT License](LICENSE), copyright 2026 Saeid Sheikhi and Lauri Lovén. The recorded cache contains outputs of
`qwen2.5:7b` and `mistral:latest`, both distributed under the Apache License 2.0; see
[docs/LICENSES.md](docs/LICENSES.md) for the models and the dependencies.

## Authors

Saeid Sheikhi and Lauri Lovén, Future Computing Group, University of Oulu.

<br>

<div align="center">
<a href="#top"><img src="docs/assets/logo-mark.svg" width="34" height="34" alt="Back to top"></a><br>
<sub>RETRACT · research software · <a href="LICENSE">MIT License</a> · <a href="#top">back to top</a></sub>
</div>
