"""Small standard-library helpers: time, atomic files, advisory locks, hashing, subprocesses."""
from __future__ import annotations

import contextlib
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator, List, Optional, Sequence, Tuple

UTC = dt.timezone.utc


# ----------------------------------------------------------------- time ----
def utcnow() -> dt.datetime:
    return dt.datetime.now(UTC)


def now_iso() -> str:
    return utcnow().replace(microsecond=0).isoformat()


def parse_iso(value: Optional[str]) -> Optional[dt.datetime]:
    """Parse ISO-8601 (accepts a trailing 'Z'); naive values are local time."""
    if not value:
        return None
    s = str(value).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.astimezone()
    return d


# ---------------------------------------------------------------- files ----
def atomic_write_text(path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def atomic_write_json(path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, default=str) + "\n")


def read_json(path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError, IsADirectoryError):
        return default


@contextlib.contextmanager
def file_lock(path, timeout: Optional[float] = None, shared: bool = False) -> Iterator[None]:
    """Advisory flock on ``path`` (created if missing). Released on exit or process death."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    try:
        if timeout is None:
            fcntl.flock(fh.fileno(), mode)
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fh.fileno(), mode | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EAGAIN, errno.EACCES):
                        raise
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"lock busy: {path}")
                    time.sleep(0.05)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


def append_jsonl(path, obj: Any) -> None:
    """Append one JSON line under a lock, flushed to disk (safe across processes, survives a crash)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(obj, default=str, separators=(",", ":")) + "\n"
    with file_lock(str(path) + ".lock"):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())


def read_jsonl(path) -> List[dict]:
    out: List[dict] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except FileNotFoundError:
        pass
    return out


# ---------------------------------------------------------------- hashing --
def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except FileNotFoundError:
        return None


# ------------------------------------------------------------ processes ---
def run_cmd(cmd: Sequence[str], timeout: float = 60, cwd=None, env=None,
            input_text: Optional[str] = None) -> Tuple[int, str, str]:
    """Run a command; never raises for ordinary failures. rc 124 = timeout, 127 = not found."""
    try:
        p = subprocess.run(list(cmd), cwd=cwd, env=env, input=input_text, capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return 124, out, err + "\n[timeout]"
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except OSError as exc:
        return 126, "", str(exc)


def which(name: str) -> Optional[str]:
    return shutil.which(name)


def git(*args: str, cwd=None, timeout: float = 60) -> Tuple[int, str, str]:
    from .paths import ROOT
    return run_cmd(["git", *args], timeout=timeout, cwd=str(cwd or ROOT))


def git_head() -> Optional[str]:
    rc, out, _ = git("rev-parse", "HEAD", timeout=15)
    return out.strip() if rc == 0 and out.strip() else None


def redact_url(url: str) -> str:
    """Hide credentials embedded in a URL (http://user:pass@host -> http://***@host)."""
    import re
    return re.sub(r"//[^/@\s]+@", "//***@", url or "")
