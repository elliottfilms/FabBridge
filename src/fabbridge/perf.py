"""Timing instrumentation. ``with timed("settings.build.houdini"):`` records how long a block took on the calling thread;
anything over the frame budget (UI thread: 16 ms) is logged as a warning so the operation that causes a stutter is named.
FABBRIDGE_PERF=1 also prints every measurement. ``report()`` returns the slowest blocks (shown in Diagnostics)."""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from contextlib import contextmanager

log = logging.getLogger("fabbridge.perf")
BUDGET_MS = 16.0
_records: deque = deque(maxlen=400)
_lock = threading.Lock()
VERBOSE = bool(os.environ.get("FABBRIDGE_PERF"))


@contextmanager
def timed(label: str, budget_ms: float = BUDGET_MS):
    t0 = time.perf_counter()
    try:
        yield
    finally:
        ms = (time.perf_counter() - t0) * 1000
        main = threading.current_thread() is threading.main_thread()
        with _lock:
            _records.append((label, ms, main))
        if main and ms > budget_ms:
            log.warning("UI thread blocked %.0f ms in %s", ms, label)
        elif VERBOSE:
            print(f"[perf] {label}: {ms:.1f} ms{'' if main else ' (worker)'}")


def report(n: int = 15) -> list[tuple[str, float, bool]]:
    with _lock:
        return sorted(_records, key=lambda r: -r[1])[:n]


def clear() -> None:
    with _lock:
        _records.clear()
