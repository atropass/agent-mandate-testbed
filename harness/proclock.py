"""Single-instance lock files for long-running processes (one writer per experiment folder).

A lock file holds the owner's PID. It is held while that PID is alive and still runs the same
module; otherwise it is stale (owner killed or crashed) and is taken over.
"""
from __future__ import annotations

import atexit
import os
import subprocess
from pathlib import Path


class LockHeld(RuntimeError):
    def __init__(self, path: Path, pid: int):
        super().__init__(f"{path.name} is held by running PID {pid}")
        self.pid = pid


def _cmdline(pid: int) -> str:
    try:
        return subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    except OSError:
        return ""


def holder(path: Path, module: str) -> int | None:
    """PID of the live process holding `path` while running `module`, or None if free or stale."""
    try:
        pid = int(path.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    if pid == os.getpid():
        return pid
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    return pid if module in _cmdline(pid) else None


def acquire(path: Path, module: str) -> None:
    """Take the lock for this process or raise LockHeld; released at exit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            pid = holder(path, module)
            if pid is not None and pid != os.getpid():
                raise LockHeld(path, pid)
            path.unlink(missing_ok=True)       # stale: owner is gone
            continue
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{os.getpid()} {module}\n")
        atexit.register(release, path)
        return
    raise LockHeld(path, holder(path, module) or -1)


def release(path: Path) -> None:
    try:
        if int(path.read_text().split()[0]) == os.getpid():
            path.unlink()
    except (OSError, ValueError, IndexError):
        pass
