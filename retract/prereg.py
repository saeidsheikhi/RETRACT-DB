"""Integrity of the frozen preregistration.

The preregistration (``preregistration/PREREG.md`` and ``preregistration/prereg.json``) was frozen on
2026-12-04T02:58:39Z, before any Tier-1 run. ``preregistration/SHA256SUMS`` holds the SHA-256 of the frozen
files; hypothesis verdicts and Tier-1/Tier-2 runs refuse to proceed if a file no longer matches.

    python -m retract.prereg        # verify the frozen files
"""
from __future__ import annotations

import json
from typing import Dict, Tuple

from . import paths
from .util import sha256_file

FROZEN_FILES = ("PREREG.md", "prereg.json")


def recorded_sums() -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        for line in paths.PREREG_SUMS.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2 and not line.startswith("#"):
                out[parts[1].lstrip("*")] = parts[0]
    except FileNotFoundError:
        pass
    return out


def check() -> Tuple[bool, str]:
    sums = recorded_sums()
    for name in FROZEN_FILES:
        want = sums.get(name)
        if not want:
            return False, f"{paths.rel(paths.PREREG_SUMS)} has no entry for {name}"
        got = sha256_file(paths.PREREG_DIR / name)
        if got is None:
            return False, f"preregistration file missing: {name}"
        if got != want:
            return False, f"{name} differs from the frozen preregistration (sha256 {got[:12]}, frozen {want[:12]})"
    return True, f"frozen preregistration intact (prereg.json sha256 {sums['prereg.json']})"


def load(verify: bool = True) -> dict:
    """The frozen prereg.json; raises if it was changed after freezing."""
    if verify:
        ok, msg = check()
        if not ok:
            raise RuntimeError(msg)
    return json.loads(paths.PREREG_JSON.read_text(encoding="utf-8"))


if __name__ == "__main__":
    _ok, _msg = check()
    print(("ok: " if _ok else "FAILED: ") + _msg)
    raise SystemExit(0 if _ok else 1)
