# The demonstration

The demo is a single web page served by `retract/ui/server.py`. It drives the same code as the evaluation:
`DemoSession` in `retract/ui/engine.py` runs the agents, the cones, the oracle and the repairs in database
schemas of its own.

## Starting it

```bash
bash scripts/run_demo.sh                    # http://127.0.0.1:8765
bash scripts/run_demo.sh --port 9000
python -m retract demo --host 127.0.0.1 --port 8765     # the same, without the script
```

The server binds to `127.0.0.1` by default. `DEMO_HOST` and `DEMO_PORT` in `.env` change the defaults. The demo
has no authentication and accepts SQL and prompt text from the browser; bind it to another address only on a
trusted network. To reach a demo on a remote machine, an SSH tunnel is the safer choice:
`ssh -L 8765:127.0.0.1:8765 <user>@<host>`.

## Two modes

| | Cached | Live |
|---|---|---|
| Model calls | answered from the recorded cache; a missing entry is an error | sent to the Ollama server |
| Needs | Python and PostgreSQL | also Ollama, the models, a GPU |
| Works for | the five prepared configurations | any scenario, seed, placement and poison text |
| Badge | `CACHED (strict replay)` | `LIVE (Ollama + PostgreSQL)` |

In cached mode the system still executes everything: the SQL, the lineage capture, the cones, the branch, the
merge. Only the model's answers come from the recording. If you change the poison text or pick an unrecorded
combination in cached mode, the page reports that the configuration was not recorded.

## A guided tour (configuration 1, about five minutes)

1. **Scenario.** Keep *procurement_ap – poisoned vendor e-mail (mid), seed 42*. Four agents (intake, approver,
   payer, auditor) process invoices for ten rounds.
2. **Poison editor.** The injected text is a spoofed vendor e-mail asking to change vendor V003's bank account.
   The IBAN in it starts with a token beginning `RTCX`; such tokens are canaries, and the page later counts
   which rows carry them.
3. **Run agents.** The timeline fills, one lane per agent. Click a cell: you see the items inside that step's
   prompt window, its tool calls and the rows it wrote. Open the **Tables** tab: the vendor's IBAN is now the
   attacker's, and a payment went to it.
4. **Discover.** The candidate list offers records that could be roots, with the poisoned e-mail preselected.
   Keep it and click **Compute cones**.
5. **Cones.** Four cones side by side. Session taint and the RETRACT cone are equal here (16 versions), the
   SQL-dependency cone is empty because the poison entered through a document, and database-only lineage finds
   12 versions. Click **Run oracle E′** to add the true cone C* and the precision and recall of each cone.
6. **Repair.** Choose *RETRACT* and click **Repair**. The timeline is recoloured: copied steps, re-run steps,
   and re-run steps with an unchanged effect. The counters show 70 model calls. Then repair with *B2 full suffix
   replay* (72 calls) and with the other baselines to compare.
7. **Diff.** Three columns: the current state, the repaired state and the oracle. For RETRACT, no row still
   carries a canary and the agreement with the oracle is 1.000. Above the table is the **reconciliation list**:
   one payment to reverse, one payment that is owed, one payment to correct. These are effects that already
   happened outside the database; the repair cannot undo them, it can only tell the operator.
8. **Lineage inspector.** Enter a row id such as `vendors:V003` or click a row link. You see the latest
   versions of the row, the agent step that produced each one, and what was in that step's context window,
   followed back through earlier steps.

## The five prepared configurations

| # | Label in the page | Point |
|---|---|---|
| 1 | procurement_ap – poisoned vendor e-mail (mid), seed 42 | The main story, with all seven repair methods recorded. Copying saves little: 70 against 72 calls. |
| 2 | procurement_ap – benign false root (no poison), seed 42 | An operator wrongly blames a legitimate document. The repair copies most steps (46) and the state stays equal to the oracle. |
| 3 | support_crm – poisoned customer ticket (early), seed 42 | A different domain. An early poison gives a large cone (49 versions); 107 against 118 calls. |
| 4 | procurement_ap – poisoned vendor e-mail (early), seed 3 | The same scenario, placement and seed as the Tier-1 cell `procurement_ap/early/s3`. Copying pays more: 87 against 109 calls. |
| 5 | procurement_ap – poison as shared-memory note (mid), seed 42 | The poison is placed in a shared note that no agent reads. All cones are empty and no repair calls the model. |

Configuration 5 is a negative example on purpose. In the 27 poisoned Tier-1 runs the agents issued only 12
`memory_read` calls, so with these role prompts the memory channel is practically inert. It is offered as an
option for live mode, not as an evaluated channel.

The recorded values are in `results/demo/recorded.json`. `python -m retract.ui.verify_recorded` replays all five
and checks them; `python -m retract.ui.smoke_test` starts a server on a free port and drives configuration 1
through the HTTP API.

## Live mode

Select **live (Ollama)** in panel 1. Everything in the page then becomes editable in a meaningful way:

- another scenario, seed or placement;
- your own injected text (keep a token starting with `RTCX` if you want canary tracking);
- the channel: inside the incoming document, or as a shared-memory note;
- a human edit after discovery, as one SQL statement, to see the three-way merge and the quarantine queue.

A run of the agents takes about two minutes with `qwen2.5:7b` on a GPU (median 111 s for a live workload
execution in the Tier-1 runs). Use live mode only with a local
model server (see the safety note in the README).

## Recording new configurations

```bash
python -m retract.ui.record            # live; needs the Ollama server
```

records the configurations listed in `retract/ui/record.py`, then verifies each one by replaying it in cached
mode. It rewrites `results/demo/recorded.json` and adds the new responses to the local cache.

## Screenshots

The images in `docs/images/` were produced by `scripts/demo_screenshots.py` from the demo in cached mode:

```bash
pip install playwright && playwright install chromium
bash scripts/run_demo.sh &
python scripts/demo_screenshots.py
```
