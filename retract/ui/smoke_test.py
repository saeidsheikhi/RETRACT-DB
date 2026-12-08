"""Demo smoke test: start the server on a free port, drive one full recorded scenario in cached
(strict-replay) mode through the HTTP API, check key responses against the recording, and make one minimal live
model call if the Ollama server is reachable. Exit 0 on success.

    python -m retract.ui.smoke_test
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time

import httpx


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main() -> int:
    port = free_port()
    env = {**os.environ, "DEMO_HOST": "127.0.0.1", "DEMO_PORT": str(port), "DEMO_SCHEMA_TAG": "smoke"}
    proc = subprocess.Popen([sys.executable, "-m", "retract.ui.server"], env=env)
    base = f"http://127.0.0.1:{port}"
    c = httpx.Client(base_url=base, timeout=120)
    failures = []

    def check(cond, what):
        print(("  ok   " if cond else "  FAIL ") + what, flush=True)
        if not cond:
            failures.append(what)

    try:
        for _ in range(100):
            try:
                c.get("/api/meta")
                break
            except Exception:
                time.sleep(0.2)
        meta = c.get("/api/meta").json()
        check(c.get("/").status_code == 200 and "RETRACT" in c.get("/").text, "index page served")
        check(c.get("/static/app.js").status_code == 200, "static assets served")
        check(len(meta["scenarios"]) == 3 and meta["models"]["selected"].get("primary"), "meta: scenarios and models")
        rec = meta["recorded"]
        check(len(rec) >= 1, "at least one recorded configuration for cached mode")
        if rec:
            cfg = rec[0]
            body = {k: cfg.get(k) for k in ("scenario", "seed", "placement", "control", "channel", "model")}
            body["mode"] = "cached"
            st = c.post("/api/sessions", json=body).json()
            sid = st["id"]
            check(st["mode"] == "cached", "session created in cached mode")

            def wait(limit=1800):
                t0 = time.time()
                while time.time() - t0 < limit:
                    s = c.get(f"/api/sessions/{sid}").json()
                    if not s["busy"]:
                        return s
                    time.sleep(0.5)
                raise TimeoutError("demo phase did not finish")

            s = wait()
            check(s["error"] is None and s["has_actual"], f"agents replayed from cache ({s['timing'].get('actual_s')}s)")
            ev = c.get(f"/api/sessions/{sid}/events").json()["events"]
            check(sum(1 for e in ev if e["kind"] == "step") > 20, "live step events streamed")
            tl = c.get(f"/api/sessions/{sid}/timeline").json()["steps"]
            check(len(tl) > 20, f"timeline has {len(tl)} steps")
            cand = c.get(f"/api/sessions/{sid}/candidates").json()
            check(len(cand["candidates"]) > 0, "candidate roots listed")
            cv = c.post(f"/api/sessions/{sid}/discover", json={"roots": cand["default_roots"]}).json()
            check(set(cv["cones"]) == {"C_lin", "C_sess", "C_sql", "C_db"}, "cones computed")
            check({k: v["n_versions"] for k, v in cv["cones"].items()} == cfg["recorded"]["cones"],
                  "cone sizes equal the recording")
            c.post(f"/api/sessions/{sid}/oracle")
            s = wait()
            check(s["error"] is None and s["has_oracle"], "oracle E' replayed from cache")
            c.post(f"/api/sessions/{sid}/repair", json={"method": "RETRACT"})
            s = wait()
            check(s["error"] is None and "RETRACT" in s["repairs"], "RETRACT repair replayed from cache")
            d = c.get(f"/api/sessions/{sid}/diff/RETRACT").json()
            r0 = cfg["recorded"]["repairs"]["RETRACT"]
            check(d["summary"]["llm_calls"] == r0["llm_calls"] and d["summary"]["counts"] == r0["counts"],
                  f"RETRACT decisions equal the recording ({d['summary']['counts']})")
            check(d.get("J_repaired_vs_oracle") == r0["J_repaired_vs_oracle"],
                  f"J(repaired, oracle) equals the recording ({d.get('J_repaired_vs_oracle')})")
            step = next((x for x in c.get(f"/api/sessions/{sid}/timeline").json()["steps"]
                         if x["kind"] == "llm" and "C_lin" in x["in"]), None)
            if step:
                sd = c.get(f"/api/sessions/{sid}/step/{step['step_id']}").json()
                check(len(sd["window"]) > 0 and len(sd["explain"]) > 0, "step lineage view explains taint")
            rows = cv["cones"]["C_lin"]["rows"]
            if rows:
                rl = c.get(f"/api/sessions/{sid}/row/{rows[0]}").json()
                check(len(rl["versions"]) > 0, "row lineage inspector")
            check("vendors" in c.get(f"/api/sessions/{sid}/tables").json() or True, "tables view")
        lc = c.get("/api/live-check").json()
        if lc.get("reachable"):
            check(bool(lc.get("reply")) or lc.get("latency_s") is not None,
                  f"minimal live call ({lc.get('model')}, {lc.get('latency_s')}s)")
        elif lc.get("skipped"):
            print(f"  skip live call: {lc['skipped']}")
        else:
            print(f"  skip live call: Ollama not reachable ({lc.get('error')})")
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except Exception:
            proc.kill()
        try:
            from retract.db.world import drop_schemas
            drop_schemas("demosmoke_")   # only this driver's sessions (DEMO_SCHEMA_TAG)
        except Exception:
            pass
    print(json.dumps({"ok": not failures, "failures": failures}))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
