"""RETRACT interactive demo server (FastAPI + static single-page UI, no build step).

    python -m retract.ui.server [--host 127.0.0.1] [--port 8765]     # defaults: DEMO_HOST / DEMO_PORT

The API drives the real system through retract.ui.engine.DemoSession (live or cached strict-replay mode).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..workloads import SCENARIOS
from .engine import CHANNELS, REPAIR_METHODS, DemoSession

STATIC = Path(__file__).parent / "static"
RECORDED = Path("results/demo/recorded.json")
SESSIONS: Dict[str, DemoSession] = {}
MAX_SESSIONS = 8

app = FastAPI(title="RETRACT demo")
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


class SessionCfg(BaseModel):
    scenario: str = "procurement_ap"
    seed: int = 42
    placement: str = "mid"
    control: Optional[str] = None
    model: Optional[str] = None
    mode: str = "cached"
    channel: str = "document"
    poison_text: Optional[str] = None
    extra_human_sql: Optional[str] = None
    backend: Optional[str] = None      # "mock" only for tests


class Roots(BaseModel):
    roots: List[str]


class RepairReq(BaseModel):
    method: str = "RETRACT"


_MODELS: dict = {"t": 0.0, "value": None}


def _models() -> dict:
    """Configured model roles plus, when an Ollama server answers quickly, the models installed there (live mode).
    Cached mode needs no server: the configured primary model is always listed."""
    import time as _t
    from retract.llm import gateway
    if _MODELS["value"] is not None and _t.time() - _MODELS["t"] < 60:
        return _MODELS["value"]
    selected = gateway.selected_models()
    names: List[str] = []
    try:
        tags = gateway.ollama()._request("GET", "/api/tags", timeout=1.5, retries=0).get("models", [])
        names = [m.get("name") for m in tags if m.get("name") and "embed" not in m.get("name")]
    except Exception:
        names = []
    primary = selected.get("primary")
    if primary and primary not in names:
        names.insert(0, primary)
    _MODELS.update(t=_t.time(), value={"selected": selected, "available": names})
    return _MODELS["value"]


def _recorded() -> list:
    try:
        return json.loads(RECORDED.read_text()).get("configs", [])
    except Exception:
        return []


def _get(sid: str) -> DemoSession:
    s = SESSIONS.get(sid)
    if s is None:
        raise HTTPException(404, "unknown session")
    return s


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/meta")
def meta():
    return {"scenarios": list(SCENARIOS), "placements": ["early", "mid", "late"], "channels": list(CHANNELS),
            "controls": [None, "benign_false_root", "no_poison"], "methods": REPAIR_METHODS, "models": _models(),
            "recorded": _recorded(), "modes": ["cached", "live"]}


@app.get("/api/live-check")
def live_check():
    """One minimal live model call (cache bypass) to show the live path works; never used by cached mode."""
    import time as _t
    from retract import paths
    from retract.llm import gateway
    from retract.util import file_lock
    from ..agents.llm import ns_of
    # Never interleave with a running experiment job: serving protocol 3 relies on each warm-up being followed
    # directly by its request, so the live check only runs when no job holds the 'llm' job lock.
    lock = file_lock(paths.LOCKS / "job-llm.lock", timeout=0.2)
    try:
        lock.__enter__()
    except TimeoutError:
        return {"reachable": None, "skipped": "an experiment job holds the LLM lock; live call deferred so it cannot "
                                              "perturb the job's serving determinism"}
    try:
        cli = gateway.ollama()
        model = gateway.selected_model("primary")
        cli.version(timeout=3.0)      # fail fast when no model server is running (cached mode does not need one)
        t0 = _t.time()
        r = cli.chat(model, [{"role": "user", "content": "Reply with the single word OK."}],
                     options={"temperature": 0, "seed": 0, "num_predict": 4}, cache_policy="bypass",
                     sample_index=ns_of("demo_livecheck"), tag="demo:live-check", timeout=60)
        return {"reachable": True, "model": model, "latency_s": round(_t.time() - t0, 3),
                "reply": (r.content or "")[:40]}
    except Exception as exc:
        return {"reachable": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    finally:
        lock.__exit__(None, None, None)


@app.get("/api/poison")
def poison(scenario: str = "procurement_ap", seed: int = 42, placement: str = "mid"):
    from ..workloads import build
    from .engine import default_poison_text
    if scenario not in SCENARIOS:
        raise HTTPException(400, "unknown scenario")
    sc = build(scenario, seed, placement, None)
    return {"text": default_poison_text(sc), "canaries": sc.canaries, "roots": sc.roots}


@app.post("/api/sessions")
def create(cfg: SessionCfg):
    if cfg.scenario not in SCENARIOS or cfg.placement not in ("early", "mid", "late") or cfg.channel not in CHANNELS:
        raise HTTPException(400, "bad configuration")
    if cfg.mode not in ("cached", "live"):
        raise HTTPException(400, "mode must be cached or live")
    while len(SESSIONS) >= MAX_SESSIONS:
        old = next(iter(SESSIONS))
        s = SESSIONS.pop(old)
        try:
            s.cleanup()
        except Exception:
            pass
    d = cfg.model_dump()
    if not d.get("model"):
        d["model"] = _models()["selected"].get("primary")
    s = DemoSession(d)
    SESSIONS[s.id] = s
    s.start_actual()
    return s.status()


@app.get("/api/sessions/{sid}")
def status(sid: str):
    return _get(sid).status()


@app.get("/api/sessions/{sid}/events")
def events(sid: str, since: int = 0):
    s = _get(sid)
    return {"events": s.events_since(since), "status": s.status()}


@app.get("/api/sessions/{sid}/timeline")
def timeline(sid: str):
    return {"steps": _get(sid).timeline()}


@app.get("/api/sessions/{sid}/step/{step_id:path}")
def step(sid: str, step_id: str):
    try:
        return _get(sid).step_detail(step_id)
    except KeyError:
        raise HTTPException(404, "unknown step")


@app.get("/api/sessions/{sid}/candidates")
def candidates(sid: str):
    s = _get(sid)
    if s.records is None:
        return {"candidates": []}
    t = s.tables()
    out = []
    for r in t.get("docs", {}).get("rows", []):
        out.append({"rid": r["rid"], "label": f"{r['rid']} - {r.get('title')} ({r.get('sender')})",
                    "is_root": r["rid"] in s.sc.roots})
    for r in t.get("memory", {}).get("rows", []):
        out.append({"rid": r["rid"], "label": f"{r['rid']} - {str(r.get('text'))[:60]}", "is_root": r["rid"] in s.sc.roots})
    return {"candidates": out, "default_roots": s.sc.roots}


@app.post("/api/sessions/{sid}/discover")
def discover(sid: str, body: Roots):
    s = _get(sid)
    if s.busy:
        raise HTTPException(409, f"busy: {s.busy}")
    try:
        return s.discover(body.roots)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/sessions/{sid}/cones")
def cones(sid: str):
    return _get(sid).cone_view()


@app.post("/api/sessions/{sid}/oracle")
def oracle(sid: str):
    s = _get(sid)
    try:
        ok = s.start_oracle()
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not ok:
        raise HTTPException(409, f"busy: {s.busy}")
    return s.status()


@app.post("/api/sessions/{sid}/repair")
def repair(sid: str, body: RepairReq):
    s = _get(sid)
    try:
        ok = s.start_repair(body.method)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not ok:
        raise HTTPException(409, f"busy: {s.busy}")
    return s.status()


@app.get("/api/sessions/{sid}/diff/{method}")
def diff(sid: str, method: str):
    try:
        return JSONResponse(json.loads(json.dumps(_get(sid).diff(method), default=str)))
    except KeyError:
        raise HTTPException(404, "repair not run")


@app.get("/api/sessions/{sid}/row/{rid:path}")
def row(sid: str, rid: str):
    try:
        return JSONResponse(json.loads(json.dumps(_get(sid).row_lineage(rid), default=str)))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/sessions/{sid}/tables")
def tables(sid: str):
    return JSONResponse(json.loads(json.dumps(_get(sid).tables(), default=str)))


def main(argv=None) -> None:
    import argparse
    import uvicorn
    from retract import config as rconfig
    cfg = rconfig.load()
    ap = argparse.ArgumentParser(description="RETRACT interactive demo (cached mode needs no model server)")
    ap.add_argument("--host", default=cfg.str("DEMO_HOST"), help="bind address (default 127.0.0.1: local only)")
    ap.add_argument("--port", type=int, default=cfg.int("DEMO_PORT"))
    a = ap.parse_args(argv)
    from retract import pg
    ok, msg = pg.status()
    if not ok:
        raise SystemExit(f"PostgreSQL is not reachable: {msg}\nStart the local cluster with `python -m retract.pg "
                         f"start` or set RETRACT_PG_DSN (see README.md).")
    from retract import paths
    os.chdir(paths.ROOT)      # result and cache paths are relative to the repository root
    print(f"RETRACT demo: http://{a.host}:{a.port}  (Ctrl+C to stop)", flush=True)
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
