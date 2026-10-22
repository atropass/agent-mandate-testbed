"""Process-wide requests-per-minute limiter (one bucket per provider/model)."""
from __future__ import annotations

import threading
import time

_buckets: dict[str, "RpmLimiter"] = {}
_lock = threading.Lock()


class RpmLimiter:
    def __init__(self, rpm: float):
        self.interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self._next = 0.0
        self._lock = threading.Lock()

    def acquire(self) -> float:
        """Blocks until a request may be sent; returns the seconds waited."""
        if self.interval == 0:
            return 0.0
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self.interval
        wait = start - now
        if wait > 0:
            time.sleep(wait)
        return wait


def limiter(key: str, rpm: float) -> RpmLimiter:
    with _lock:
        if key not in _buckets:
            _buckets[key] = RpmLimiter(rpm)
        return _buckets[key]
