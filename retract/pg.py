"""PostgreSQL for RETRACT: use an existing server, or a user-owned local cluster (no root needed).

    python -m retract.pg start     # create (first time) and start a local cluster in .retract/pgdata
    python -m retract.pg status
    python -m retract.pg dsn
    python -m retract.pg stop

Resolution order of the connection string used by the system (``retract.pg.dsn()``):
1. RETRACT_PG_DSN (environment or .env), e.g. postgresql://user:password@host:5432/dbname
2. the local cluster started by ``python -m retract.pg start`` (recorded in .retract/pg.json)

The local cluster needs the PostgreSQL server binaries (initdb, pg_ctl), e.g. Ubuntu's ``postgresql``
package or Homebrew's ``postgresql@16``; it listens on 127.0.0.1:RETRACT_PG_PORT only (default 55432),
with trust authentication for local connections, database and user ``retract``.
"""
from __future__ import annotations

import glob
import os
import re
import socket
import sys
import tempfile
from pathlib import Path
from typing import Optional, Tuple

from . import config as rconfig
from . import paths
from .util import atomic_write_json, now_iso, read_json, run_cmd, which

PGDATA = paths.VAR / "pgdata"
PGLOG = paths.VAR / "postgres.log"
DB = "retract"
USER = "retract"


def _sockdir() -> Path:
    # Unix socket paths are limited to about 107 bytes, so keep the socket directory short.
    base = "/tmp" if os.path.isdir("/tmp") else tempfile.gettempdir()
    return Path(base) / f"retract-db-pgsock-{os.getuid()}"


def _bin(name: str) -> Optional[str]:
    p = which(name)
    if p:
        return p
    cands = sorted(glob.glob(f"/usr/lib/postgresql/*/bin/{name}") + glob.glob(f"/usr/local/pgsql/bin/{name}")
                   + glob.glob(f"/usr/pgsql-*/bin/{name}") + glob.glob(f"/opt/homebrew/opt/postgresql*/bin/{name}")
                   + glob.glob(f"/usr/local/opt/postgresql*/bin/{name}"),
                   key=lambda s: [int(x) if x.isdigit() else 0 for x in re.findall(r"\d+", s)], reverse=True)
    return cands[0] if cands else None


def dsn() -> str:
    """Connection string for the RETRACT database (see the module docstring for the resolution order)."""
    cfg = rconfig.load()
    if cfg.str("RETRACT_PG_DSN"):
        return cfg.str("RETRACT_PG_DSN")
    st = read_json(paths.PG_FILE, {}) or {}
    if st.get("dsn"):
        return st["dsn"]
    raise RuntimeError("PostgreSQL is not configured: run `python -m retract.pg start` for a local user-owned "
                       "cluster, or set RETRACT_PG_DSN to an existing server (see README.md)")


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex((host, port)) == 0


def _cluster_running() -> bool:
    pg_ctl = _bin("pg_ctl")
    if not pg_ctl or not (PGDATA / "PG_VERSION").exists():
        return False
    rc, _, _ = run_cmd([pg_ctl, "-D", str(PGDATA), "status"], timeout=20)
    return rc == 0


def check(dsn_str: Optional[str] = None) -> Tuple[bool, str]:
    """(reachable, server version or error message)."""
    try:
        import psycopg
        with psycopg.connect(dsn_str or dsn(), connect_timeout=5) as con:
            return True, con.execute("select version()").fetchone()[0]
    except Exception as exc:
        return False, str(exc).strip()[:300]


def start() -> Tuple[bool, str]:
    cfg = rconfig.load()
    if cfg.str("RETRACT_PG_DSN"):
        ok, msg = check(cfg.str("RETRACT_PG_DSN"))
        return ok, ("external server reachable: " if ok else "RETRACT_PG_DSN is set but not reachable: ") + msg
    port = cfg.int("RETRACT_PG_PORT")
    initdb, pg_ctl = _bin("initdb"), _bin("pg_ctl")
    if not (initdb and pg_ctl):
        return False, ("PostgreSQL server binaries (initdb, pg_ctl) not found. Install the PostgreSQL server "
                       "package of your system (see README.md, 'Installation'), or set RETRACT_PG_DSN to an "
                       "existing server.")
    if os.geteuid() == 0:
        return False, "initdb refuses to run as root: run as a normal user, or set RETRACT_PG_DSN"
    sock = _sockdir()
    sock.mkdir(parents=True, exist_ok=True)
    paths.VAR.mkdir(parents=True, exist_ok=True)
    if not (PGDATA / "PG_VERSION").exists():
        rc, out, err = run_cmd([initdb, "-D", str(PGDATA), "-U", USER, "-A", "trust", "-E", "UTF8", "--no-locale"],
                               timeout=300)
        if rc != 0:
            return False, f"initdb failed: {(err or out)[-500:]}"
    if not _cluster_running():
        if _port_open(port):
            return False, (f"port {port} on 127.0.0.1 is already in use by another server; choose another port with "
                           f"RETRACT_PG_PORT (environment or .env) and run this command again")
        opts = f"-p {port} -k {sock} -c listen_addresses=127.0.0.1 -c max_connections=200"
        rc, out, err = run_cmd([pg_ctl, "-D", str(PGDATA), "-o", opts, "-l", str(PGLOG), "-w", "-t", "60", "start"],
                               timeout=120)
        if rc != 0 and not _cluster_running():
            return False, f"pg_ctl start failed (log: {paths.rel(PGLOG)}): {(err or out)[-500:]}"
    else:
        # the running cluster keeps the port it was started with
        port = int((read_json(paths.PG_FILE, {}) or {}).get("port") or port)
    psql, createdb = _bin("psql"), _bin("createdb")
    exists = False
    if psql:
        rc, out, _ = run_cmd([psql, "-h", "127.0.0.1", "-p", str(port), "-U", USER, "-d", "postgres", "-Atc",
                              f"select 1 from pg_database where datname='{DB}'"], timeout=30)
        exists = rc == 0 and out.strip() == "1"
    if not exists and createdb:
        run_cmd([createdb, "-h", "127.0.0.1", "-p", str(port), "-U", USER, DB], timeout=60)
    d = f"postgresql://{USER}@127.0.0.1:{port}/{DB}"
    atomic_write_json(paths.PG_FILE, {"mode": "local", "dsn": d, "port": port, "started_at": now_iso()})
    ok, msg = check(d)
    if ok:
        return True, f"local cluster on 127.0.0.1:{port} ({msg.split(',')[0]})"
    return False, f"cluster started but not reachable: {msg}"


def stop() -> Tuple[bool, str]:
    if not (PGDATA / "PG_VERSION").exists():
        return True, "no local cluster (nothing to stop)"
    if not _cluster_running():
        return True, "local cluster is not running"
    rc, out, err = run_cmd([_bin("pg_ctl"), "-D", str(PGDATA), "-m", "fast", "stop"], timeout=120)
    return rc == 0, (out or err).strip()[-300:]


def status() -> Tuple[bool, str]:
    try:
        d = dsn()
    except RuntimeError as exc:
        return False, str(exc)
    ok, msg = check(d)
    mode = "external (RETRACT_PG_DSN)" if rconfig.load().str("RETRACT_PG_DSN") else "local cluster"
    return ok, f"{mode}: {msg}"


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m retract.pg",
                                 description="Local user-owned PostgreSQL cluster for RETRACT (no root needed).")
    ap.add_argument("command", choices=["start", "stop", "status", "dsn"])
    a = ap.parse_args(argv)
    if a.command == "dsn":
        try:
            print(dsn())
            return 0
        except RuntimeError as exc:
            print(exc, file=sys.stderr)
            return 1
    ok, msg = {"start": start, "stop": stop, "status": status}[a.command]()
    print(("ok: " if ok else "FAILED: ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
