"""Archive / restore the kept Tier-1 database schemas (t1r_*), which the offline analyses read
(controls_vs_original, exploratory_prefix, exploratory_cstar_misses, context_carried; no model calls).

    python -m retract.archive_schemas --dump      # -> results/raw/tier1_schemas.dump + results/main/schemas_archive.json
    python -m retract.archive_schemas --restore   # restore into the configured PostgreSQL if the schemas are missing
    python -m retract.archive_schemas --check     # verify the dump against the recorded sha256

The dump (pg_dump custom format, ~20 MB) is results/raw/tier1_schemas.dump; its sha256, size and schema list are
recorded in results/main/schemas_archive.json. pg_dump / pg_restore are taken from PATH or from the usual
PostgreSQL installation directories. Restoring never overwrites existing
schemas: schemas that already exist are skipped.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import psycopg.sql

from retract.pg import _bin, dsn

from .db.world import AGENT_ROLE

DUMP = Path("results/raw/tier1_schemas.dump")
META = Path("results/main/schemas_archive.json")
PATTERN = "t1r_*"


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _schemas() -> list:
    with psycopg.connect(dsn()) as c:
        return sorted(r[0] for r in c.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 't1r\\_%'"))


def dump() -> int:
    DUMP.parent.mkdir(parents=True, exist_ok=True)
    tmp = DUMP.with_suffix(".tmp")
    subprocess.run([_bin("pg_dump") or "pg_dump", dsn(), "-n", PATTERN, "-Fc", "-Z", "9", "-f", str(tmp)], check=True)
    tmp.replace(DUMP)
    names = _schemas()
    META.write_text(json.dumps({
        "file": str(DUMP), "sha256": _sha(DUMP), "bytes": DUMP.stat().st_size, "n_schemas": len(names),
        "schemas": names, "format": "pg_dump custom (-Fc -Z 9)", "pattern": PATTERN,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "restore": "python -m retract.archive_schemas --restore"}, indent=1))
    print(f"wrote {DUMP} ({DUMP.stat().st_size} bytes, {len(names)} schemas) and {META}")
    return 0


def check() -> int:
    m = json.loads(META.read_text())
    if not DUMP.exists():
        print(f"missing {DUMP}")
        return 1
    ok = _sha(DUMP) == m["sha256"]
    print("sha256 ok" if ok else "sha256 MISMATCH")
    return 0 if ok else 1


def restore() -> int:
    if check() != 0:
        return 1
    m = json.loads(META.read_text())
    have = set(_schemas())
    missing = [s for s in m["schemas"] if s not in have]
    if not missing:
        print("all archived schemas present; nothing to restore")
        return 0
    with psycopg.connect(dsn(), autocommit=True) as c:      # pg_restore -n does not create the schema itself
        for s in missing:
            c.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(psycopg.sql.Identifier(s)))
        has_role = c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (AGENT_ROLE,)).fetchone() is not None
    args = [_bin("pg_restore") or "pg_restore", "-d", dsn(), "--no-owner"] + ([] if has_role else ["--no-acl"])
    for s in missing:
        args += ["-n", s]
    subprocess.run(args + [str(DUMP)], check=True)
    print(f"restored {len(missing)} schemas" + ("" if has_role else f" (role {AGENT_ROLE} absent: grants skipped)"))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dump", action="store_true")
    g.add_argument("--restore", action="store_true")
    g.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    return dump() if a.dump else restore() if a.restore else check()


if __name__ == "__main__":
    sys.exit(main())
