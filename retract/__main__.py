"""Command-line entry point.

    python -m retract doctor                      # check Python, PostgreSQL, cache, preregistration, Ollama
    python -m retract demo [--host H] [--port P]  # interactive demonstration (binds to 127.0.0.1 by default)
    python -m retract pg start|stop|status|dsn    # local user-owned PostgreSQL cluster
    python -m retract cache unpack|stats          # recorded LLM response cache
    python -m retract config                      # effective configuration (secrets hidden)
    python -m retract hypotheses --metrics results/main/metrics.jsonl --out results/hypotheses.json
    python -m retract repro --quick               # regenerate the reported numbers and replay one Tier-1 cell
"""
from __future__ import annotations

import sys


def _doctor() -> int:
    from . import config as rconfig
    from . import paths, pg, prereg
    from .llm import cache as rcache
    ok_all = True

    def line(ok, what, detail="", required=True):
        nonlocal ok_all
        tag = "ok  " if ok else ("FAIL" if required else "note")
        print(f"  {tag}  {what}" + (f": {detail}" if detail else ""))
        if not ok and required:
            ok_all = False

    v = sys.version_info
    line(v >= (3, 10), "Python >= 3.10", sys.version.split()[0])
    try:
        import fastapi  # noqa: F401
        import psycopg  # noqa: F401
        import sqlglot  # noqa: F401
        line(True, "Python packages installed")
    except ImportError as exc:
        line(False, "Python packages installed", f"{exc}; run `pip install -r requirements.txt`")
    ok, msg = pg.status()
    line(ok, "PostgreSQL reachable", msg.split(",")[0])
    ok, msg = prereg.check()
    line(ok, "preregistration", msg)
    have = rcache.ensure_unpacked()
    detail = ""
    if have:
        detail = f"{rcache.ResponseCache(mode='readonly').stats().get('entries')} recorded responses"
    line(have, "recorded LLM cache (cached demo, strict replay)", detail or f"missing {paths.rel(paths.LLM_CACHE_ARCHIVE)}")
    cfg = rconfig.load()
    try:
        from .llm import gateway
        cli = gateway.ollama()
        ver = cli.version(timeout=3.0)
        names = {m.get("name") for m in cli.tags(timeout=5.0)}
        need = [gateway.selected_model("primary"), gateway.selected_model("judge")]
        missing = [m for m in need if m not in names]
        line(not missing, "Ollama (live mode only)", f"version {ver}" + (f"; models not installed: {missing}" if missing
                                                                          else f"; models {need} installed"),
             required=False)
    except Exception:
        line(False, "Ollama (live mode only)", f"no server at {cfg.str('OLLAMA_BASE_URL')}; cached mode and the tests "
                                               f"do not need one", required=False)
    print("ready" if ok_all else "not ready: fix the FAIL lines above")
    return 0 if ok_all else 1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.strip())
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "doctor":
        return _doctor()
    if cmd == "demo":
        from .ui import server
        server.main(rest)
        return 0
    if cmd == "pg":
        from . import pg
        return pg.main(rest)
    if cmd == "hypotheses":
        from . import hypotheses
        return hypotheses.main(rest)
    if cmd == "repro":
        from . import repro
        return repro.main(rest)
    if cmd == "config":
        from . import config as rconfig
        cfg = rconfig.load()
        print(f"# source: {cfg.source or 'defaults and environment (no .env file)'}")
        for k, v in cfg.redacted().items():
            print(f"{k}={v}")
        return 0
    if cmd == "cache":
        from . import paths
        from .llm import cache as rcache
        sub = rest[0] if rest else "stats"
        if sub not in ("unpack", "stats"):
            print("usage: python -m retract cache unpack|stats", file=sys.stderr)
            return 2
        if not rcache.ensure_unpacked():
            print(f"no cache: {paths.rel(paths.LLM_CACHE_ARCHIVE)} is missing", file=sys.stderr)
            return 1
        print(f"{paths.rel(paths.LLM_CACHE_DB)}: {rcache.ResponseCache(mode='readonly').stats()}")
        return 0
    print(f"unknown command {cmd!r}\n\n{__doc__.strip()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
