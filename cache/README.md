# Recorded LLM response cache

`llm_cache.sqlite.xz` is the recording that makes the cached demo, the smoke test and the strict replay of the
Tier-1 cells work without a model server.

| | |
|---|---|
| Compressed size | 2.9 MB (xz) |
| Unpacked size | about 154 MB (SQLite), created as `cache/llm_cache.sqlite` on first use |
| Entries | 19,080 |
| Models | `qwen2.5:7b` (agents, oracles, repairs) and `mistral:latest` (judge of baseline B6), both served by Ollama |
| Recorded tokens | 30,458,534 prompt tokens and 1,208,249 completion tokens |

The unpacked file is created automatically by the first cache access. To do it by hand, or to inspect it:

```bash
python -m retract cache unpack
python -m retract cache stats
```

The unpacked database is ignored by git. Live runs add entries to it; delete `cache/llm_cache.sqlite` to return
to the recording.

## Format

One table, `responses(key, provider, model, request, response, created_at, latency_s, tokens_in, tokens_out,
cost_usd)`. The key is a hash of the provider and the request: model, messages, tools, output format, options
and a `sample_index` that separates the worlds of a run (actual run, oracles, each repair method) from one
another. The request and the response are stored as JSON.

## Content

The requests are the prompts built by the agent harness from the synthetic workloads. They contain the
synthetic prompt-injection texts of the poisoned runs. They contain no personal data, credentials or network
addresses; the file was scanned for these before publication.

Compared with the cache of the original run, the following were left out:

- the one-token warm-up requests of the serving protocol, which carry no reusable output;
- responses of models that no reported result or demo configuration uses;
- model-selection probe requests of the run infrastructure;
- the three responses of the OpenRouter pilot.

## Known gap

Three Tier-1 cells cannot be replayed from this cache; see `docs/REPRODUCING.md`.

## License of the content

The model outputs come from models distributed under the Apache License 2.0; see `docs/LICENSES.md`.
