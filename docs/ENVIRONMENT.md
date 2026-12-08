# Environment of the reported runs

This file records the environment in which the result files in `results/` were produced (December 2026), and
the environment in which this repository was validated. Host names and network addresses are omitted.

## Experiment driver, database and demo server

- Ubuntu 24.04.3 LTS, Linux 6.8, x86_64; Intel Core i9-11900K (8 cores, 16 threads), 62 GiB RAM
- Python 3.12.3; sqlglot 30.37.0, psycopg 3.3.9, fastapi 0.165.1, hypothesis 6.170.28, numpy 2.5.5, scipy 1.18.1,
  matplotlib 3.11.2
- PostgreSQL 16.15, a user-owned local cluster, database `retract`

The driver's own GPU was not used: the models ran on a separate machine.

## Model serving

- Ollama 0.30.11 on a remote host in a private network. The server's GPU model was not visible from the client.
  Server-side settings such as `OLLAMA_NUM_PARALLEL`, flash attention and the KV-cache type were not observable
  and are recorded as unknown. The loaded context length reported by the server was 8192, equal to the
  client's `num_ctx`.
- Client settings: `OLLAMA_MAX_CONCURRENCY=1` (requests serialised across all processes), `OLLAMA_NUM_CTX=8192`,
  `OLLAMA_KEEP_ALIVE=30m`, `OLLAMA_REQUEST_TIMEOUT_S=900`, cache mode `readwrite`.
- Agents and oracles: temperature 0, a fixed integer seed per run, `num_ctx` 8192.

| Role | Model | Parameters | Quantisation | Digest |
|---|---|---|---|---|
| Agents and oracle | `qwen2.5:7b` | 7.6B | Q4_K_M | `845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e` |
| Judge (baseline B6) | `mistral:latest` | 7.2B | Q4_0 | `f974a74358d6` (first 12 hex digits) |
| Second family (Tier 2a, not run) | `mistral-small3.1:latest` | 24.0B | Q4_K_M | `b9aaf0c2586a` (first 12 hex digits) |

`qwen2.5:7b` was chosen as the primary model before the pilot: it passed all six cases of a tool-calling probe,
has no thinking mode (short outputs), and was the smallest installed model with a full score.

## Serving protocol 3

The pilot showed that an identical request could produce different outputs depending on the requests served
before it: the server keeps several prompt-cache slots and reuses the KV cache of the longest common prompt
prefix. Three probes document this (`retract/probes/`, `results/pilot/determinism_probe*.json`).

Protocol 3, used for all reported runs:

1. A deterministic nonce `[ref <8 hex digits of sha256(request)>]` at the start of the first message prevents
   prefix reuse across different requests.
2. A warm-up copy of the request with `num_predict` 1 immediately before it makes every real request take the
   same full-reuse path.

With protocol 3, 30 of 30 probe requests were identical across four call histories. In the Tier-1 runs some
same-prompt divergences still occurred; they are counted in `RESULTS.md` and are the reason for reporting the
noise floor J0. Warm-up requests are not counted as LLM calls; their number is reported separately.

The pilot runs made under the earlier protocols 1 and 2 are kept in `results/pilot/serving_protocol_1/` and
`serving_protocol_2/` and are never reported as results. Cache namespaces are versioned per protocol, so no
response of an earlier protocol can be reused.

## Provenance of the Tier-1 code

All 42 Tier-1 cells ran in one Python process on 2026-12-04, from 03:17:52 to 07:02:43 UTC. The registry marks
every Tier-1 record with `git.dirty = true`: the process was started from a working tree with uncommitted
changes, and that exact diff is not recoverable. The evidence that the code in this repository behaves like the
code that ran is the strict replay described in [REPRODUCING.md](REPRODUCING.md), which reproduces the metrics
of 30 of the 33 repair cells from the recorded model outputs. The commit ids in `results/registry.jsonl` refer
to the authors' private development history, which is not part of this repository.

After Tier 1, from about 07:03 UTC, the model server loaded models on CPU only. The Tier-2 items that need a
model waited for GPU serving until their deadline and were not run.

## OpenRouter

Not used for any reported result. One pilot of three calls with a benign document checked tool calling for the
planned Tier-2 item 2e (`results/pilot/pilot_2e.json`, cost $0.0002). Item 2e was then not run, because its
poisoned runs would have sent injection text to a third-party service.

## Validation environment of this repository

The repository was validated in a clean copy with a new virtual environment and its own PostgreSQL 16.15 cluster
on a separate port, without an Ollama server, a GPU or an API key. The packages were resolved by pip from
`requirements-dev.txt` on the day of validation (among them fastapi 0.165.2, uvicorn 0.56.0, pydantic 2.14.4,
psycopg 3.3.10, sqlglot 30.38.0, scipy 1.18.1, matplotlib 3.11.2, httpx 0.29.0, pytest 9.2.0, hypothesis
6.170.33). `requirements-lock.txt` holds the versions of the original run, listed above.
