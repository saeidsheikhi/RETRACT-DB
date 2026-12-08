"""LLM access. All model calls of the system go through these clients:

    from retract.llm import gateway
    llm = gateway.ollama()                       # local Ollama server (OLLAMA_BASE_URL)
    model = gateway.selected_model("primary")    # PRIMARY_AGENT_MODEL, default qwen2.5:7b
    r = llm.chat(model, messages, tools=tools, options=gateway.default_options(seed=1))

Every response is stored in the SQLite response cache (``cache/llm_cache.sqlite``); the cache policy "only"
gives strict replay without any model server. The optional, budget-capped OpenRouter client is obtained
with ``gateway.openrouter()``.
"""
