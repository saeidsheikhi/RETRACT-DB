"""RETRACT: retroactive taint-cone repair for databases written by LLM agents.

Sub-packages
    db         system-versioned PostgreSQL substrate, lineage-capturing SQL proxy, worlds and branches
    agents     ReAct agent harness with persistent sessions, LLM backends, serving-nondeterminism controls
    workloads  procedural workload generators, poison and canary placement, independent canary scanner
    core       taint cones, masked-root oracle, counterfactual repair engine, three-way merge, baselines
    eval       experiment runner (pilot, Tier 1, Tier 2), metrics, statistics, hypothesis verdicts
    analysis   regeneration of the result tables, figures and RESULTS.md from the result files
    ui         interactive demonstration (FastAPI + single page), cached and live mode
    llm        standalone LLM clients (Ollama, optional OpenRouter) with the response cache
"""

__version__ = "1.0.0"
