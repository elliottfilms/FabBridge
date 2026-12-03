"""Background download manager (stdlib only: urllib + threads).

Behaviour that matters, all covered by tests/test_downloads.py:

* a queue with a fixed number of worker threads (``max_concurrent``); the UI thread never blocks;
* **resume**: data goes to ``<file>.part`` and is continued with an HTTP ``Range`` request, so pause, cancel,
  a lost connection and an application crash all keep the bytes already downloaded;
* **retry** with back-off for transient problems (timeouts, connection resets, HTTP 5xx/429); permanent ones
  (404, 403, bad checksum after a clean re-download) fail at once with a readable message;
* **integrity**: size and MD5 are verified when the provider supplies them; a bad file is never moved into place;
* **safety**: when a plan names ``allowed_hosts`` only https URLs on those hosts are fetched (redirects included),
  and a file path from a listing can never escape its destination folder;
* **disk space** is checked before starting, with a message that says how much is missing.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from ..providers.base import DownloadPlan

log = logging.getLogger(__name__)

USER_AGENT = "FabBridge/0.1 (desktop asset browser for Houdini)"
CHUNK = 64 * 1024
QUEUED, RUNNING, PAUSED, DONE, FAILED, CANCELLED = "queued", "running", "paused", "done", "failed", "cancelled"
FINISHED = (DONE, FAILED, CANCELLED)


class DownloadError(Exception):
    """Permanent failure (no point retrying)."""


class TransientError(Exception):
    """Worth retrying."""


class _Stop(Exception):
    """Internal: the task was paused or cancelled while a file was in flight."""


@dataclass
class TaskView:
    """Immutable-by-convention snapshot handed to the UI."""
    id: str
    label: str
    state: str
    done_bytes: int
    total_bytes: int
    speed: float                     # bytes/second over the last few seconds
    eta: float | None                # seconds, when it can be estimated
    files_done: int
    files_total: int
    current: str
    error: str
    dest_dir: str
    created: float
    finished: float | None
    notes: list[str]
    plan: DownloadPlan

    @property
    def fraction(self) -> float:
        return (self.done_bytes / self.total_bytes) if self.total_bytes else (1.0 if self.state == DONE else 0.0)


@dataclass
class _Task:
    id: str
    plan: DownloadPlan
    dest_dir: Path
    on_complete: Callable[["TaskView"], None] | None
    state: str = QUEUED
    done_bytes: int = 0
    total_bytes: int = 0
    files_done: int = 0
    current: str = ""
    error: str = ""
    created: float = field(default_factory=time.time)
    finished: float | None = None
    samples: deque = field(default_factory=lambda: deque(maxlen=64))
    want: str = ""                    # "pause" | "cancel" requested while running
    notes: list[str] = field(default_factory=list)
    file_base: int = 0                # bytes of already-finished files (for the running total)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed: tuple):
        self.allowed = tuple(h.lower() for h in allowed)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlparse(newurl)
        if self.allowed and (u.scheme != "https" or (u.hostname or "").lower() not in self.allowed):
            raise DownloadError(f"Refused a redirect to {u.hostname or newurl!r}: outside the provider's hosts")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class DownloadManager:
    def __init__(self, max_concurrent: int = 3, opener=None, retries: int = 3, backoff: tuple = (1.0, 3.0, 8.0),
                 on_change: Callable[[TaskView], None] | None = None, history_file: str | Path | None = None,
                 timeout: float = 30.0):
        self.max_concurrent = max(1, max_concurrent)
        self._opener = opener                     # tests inject one; None = real network with safe redirects
        self.retries, self.backoff, self.timeout = retries, backoff, timeout
        self.on_change = on_change or (lambda v: None)
        self.history_file = Path(history_file) if history_file else None
        self._tasks: dict[str, _Task] = {}
        self._queue: deque[str] = deque()
        self._lock = threading.RLock()
        self._wake = threading.Condition(self._lock)
        self._workers: list[threading.Thread] = []
        self._stop = threading.Event()
        self._events: dict[str, threading.Event] = {}      # set = the task should stop waiting (pause/cancel)
        self._last_emit: dict[str, float] = {}

    # ---------------------------------------------------------------- public API
    def submit(self, plan: DownloadPlan, dest_dir: str | Path, on_complete=None) -> str:
        """Queue a plan. Re-submitting the same plan resumes from any ``.part`` files already on disk."""
        t = _Task(uuid.uuid4().hex[:10], plan, Path(dest_dir), on_complete)
        t.total_bytes = plan.total_size
        with self._lock:
            self._tasks[t.id] = t
            self._events[t.id] = threading.Event()
            self._queue.append(t.id)
            self._last_emit[t.id] = time.monotonic()
            try:                                      # delivered under the lock, before any worker can move it on: "queued" is always first
                self.on_change(self._view(t))
            except Exception:
                log.exception("download on_change callback failed")
            self._spawn_workers()
            self._wake.notify()
        return t.id

    def pause(self, task_id: str) -> None:
        with self._lock:
            t = self._tasks.get(task_id)
            if not t or t.state in FINISHED or t.state == PAUSED:
                return
            if t.state == QUEUED:
                self._queue = deque(i for i in self._queue if i != task_id)
                t.state = PAUSED
            else:
                t.want = "pause"
                self._events[task_id].set()
        self._emit(t, force=True)

    def resume(self, task_id: str) -> None:
        with self._lock:
            t = self._tasks.get(task_id)
            if not t or t.state != PAUSED:
                return
            t.want, t.state = "", QUEUED
            self._events[task_id].clear()
            self._queue.append(task_id)
            self._spawn_workers()
            self._wake.notify()
        self._emit(t, force=True)

    def cancel(self, task_id: str, delete_partial: bool = True) -> None:
        with self._lock:
            t = self._tasks.get(task_id)
            if not t or t.state in FINISHED:
                return
            if t.state in (QUEUED, PAUSED):
                self._queue = deque(i for i in self._queue if i != task_id)
                t.state, t.finished = CANCELLED, time.time()
                self._cleanup_partials(t) if delete_partial else None
            else:
                t.want = "cancel"
                self._events[task_id].set()
        self._emit(t, force=True)
        self._record_history(t) if t.state == CANCELLED else None

    def retry(self, task_id: str) -> None:
        """Re-run a failed or cancelled task; files already complete are kept, partials resumed."""
        with self._lock:
            t = self._tasks.get(task_id)
            if not t or t.state not in (FAILED, CANCELLED):
                return
            t.state, t.error, t.want, t.finished = QUEUED, "", "", None
            self._events[task_id].clear()
            self._queue.append(task_id)
            self._spawn_workers()
            self._wake.notify()
        self._emit(t, force=True)

    def remove(self, task_id: str) -> None:
        with self._lock:
            t = self._tasks.get(task_id)
            if t and t.state in FINISHED:
                del self._tasks[task_id]
                self._events.pop(task_id, None)

    def tasks(self) -> list[TaskView]:
        with self._lock:
            return [self._view(t) for t in sorted(self._tasks.values(), key=lambda x: x.created)]

    def task(self, task_id: str) -> TaskView | None:
        with self._lock:
            t = self._tasks.get(task_id)
            return self._view(t) if t else None

    def wait(self, task_id: str, timeout: float = 30.0) -> TaskView | None:
        """Block until the task reaches a final state (tests and scripts; never call from the UI thread)."""
        end = time.time() + timeout
        while time.time() < end:
            v = self.task(task_id)
            if v is None or v.state in FINISHED:
                return v
            time.sleep(0.02)
        return self.task(task_id)

    def shutdown(self, wait: bool = True) -> None:
        """Stop workers; running downloads are paused (their .part files are kept for next time)."""
        self._stop.set()
        with self._lock:
            for t in self._tasks.values():
                if t.state == RUNNING:
                    t.want = "pause"
                self._events[t.id].set()
            self._wake.notify_all()
        if wait:
            for w in self._workers:
                w.join(timeout=5)

    # ---------------------------------------------------------------- internals
    def _view(self, t: _Task) -> TaskView:
        now = time.time()
        speed = 0.0
        if t.state == RUNNING and len(t.samples) >= 2:
            recent = [s for s in t.samples if now - s[0] <= 4.0] or list(t.samples)[-2:]
            dt = recent[-1][0] - recent[0][0]
            speed = max(0.0, (recent[-1][1] - recent[0][1]) / dt) if dt > 0 else 0.0
        eta = ((t.total_bytes - t.done_bytes) / speed) if speed > 0 and t.total_bytes > t.done_bytes else None
        return TaskView(t.id, t.plan.label, t.state, t.done_bytes, t.total_bytes, speed, eta, t.files_done,
                        len(t.plan.items), t.current, t.error, str(t.dest_dir), t.created, t.finished, list(t.notes), t.plan)

    def _emit(self, t: _Task, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_emit.get(t.id, 0) < 0.1:
            return
        self._last_emit[t.id] = now
        try:
            self.on_change(self.task(t.id) or self._view(t))
        except Exception:
            log.exception("download on_change callback failed")

    def _spawn_workers(self) -> None:
        self._workers = [w for w in self._workers if w.is_alive()]
        while len(self._workers) < self.max_concurrent and not self._stop.is_set():
            w = threading.Thread(target=self._worker, name=f"download-{len(self._workers)}", daemon=True)
            w.start()
            self._workers.append(w)

    def _worker(self) -> None:
        while not self._stop.is_set():
            with self._wake:
                while not self._queue and not self._stop.is_set():
                    self._wake.wait(timeout=1.0)      # idle workers just wait (cheap daemon threads, no exit race)
                if self._stop.is_set():
                    return
                task_id = self._queue.popleft()
                t = self._tasks.get(task_id)
                if not t or t.state != QUEUED:
                    continue
                t.state, t.error = RUNNING, ""
            self._emit(t, force=True)
            self._run(t)

    def _run(self, t: _Task) -> None:
        try:
            self._check_space(t)
            t.dest_dir.mkdir(parents=True, exist_ok=True)
            t.file_base = 0
            t.done_bytes = 0
            t.files_done = 0
            for item in t.plan.items:
                self._download_item(t, item)
                t.files_done += 1
                t.file_base = t.done_bytes
            with self._lock:
                t.state, t.finished, t.current = DONE, time.time(), ""
        except _Stop:
            with self._lock:
                if t.want == "cancel":
                    t.state, t.finished = CANCELLED, time.time()
                    self._cleanup_partials(t)
                else:                                  # pause, or the application is shutting down: keep the .part files
                    t.state = PAUSED
                t.want = ""
        except DownloadError as exc:
            log.error("Download failed (%s): %s", t.plan.label, exc)
            with self._lock:
                t.state, t.error, t.finished = FAILED, str(exc), time.time()
        except OSError as exc:
            log.error("Download failed (%s): %s", t.plan.label, exc)
            with self._lock:
                t.state, t.error, t.finished = FAILED, f"File system error: {exc}", time.time()
        except Exception as exc:                                        # never let a worker die silently
            log.exception("Unexpected download error")
            with self._lock:
                t.state, t.error, t.finished = FAILED, f"Unexpected error: {exc}", time.time()
        self._emit(t, force=True)
        if t.state in FINISHED:
            self._record_history(t)
        if t.state == DONE and t.on_complete:
            try:
                t.on_complete(self.task(t.id))
            except Exception as exc:
                log.exception("on_complete hook failed")
                with self._lock:
                    t.notes.append(f"Downloaded, but the follow-up step failed: {exc}")
                self._emit(t, force=True)

    def _check_space(self, t: _Task) -> None:
        need = 0
        for it in t.plan.items:
            dest = self._dest(t, it)
            have = dest.stat().st_size if dest.is_file() else 0
            part = Path(str(dest) + ".part")
            have = max(have, part.stat().st_size if part.is_file() else 0)
            need += max(0, (it.size or 0) - have)
        probe = t.dest_dir
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        free = shutil.disk_usage(probe).free
        if need and free < need * 1.05 + (16 << 20):
            raise DownloadError(f"Not enough disk space: {need / 1e6:.0f} MB needed, {free / 1e6:.0f} MB free on "
                                f"{probe.drive or probe}.")

    def _dest(self, t: _Task, item) -> Path:
        rel = Path(item.rel_path.replace("\\", "/"))
        if rel.is_absolute() or ".." in rel.parts or not item.rel_path.strip():
            raise DownloadError(f"Refusing an unsafe file path from the listing: {item.rel_path!r}")
        dest = (t.dest_dir / rel)
        root = t.dest_dir.resolve()
        if root not in dest.resolve().parents:
            raise DownloadError(f"Refusing a path outside the download folder: {item.rel_path!r}")
        return dest

    def _check_url(self, plan: DownloadPlan, url: str) -> None:
        u = urlparse(url)
        if plan.allowed_hosts:
            if u.scheme != "https" or (u.hostname or "").lower() not in {h.lower() for h in plan.allowed_hosts}:
                raise DownloadError(f"Refusing to download from {u.hostname or url!r}: it is outside the provider's hosts")
        elif u.scheme not in ("http", "https"):
            raise DownloadError(f"Unsupported URL scheme in {url!r}")

    def _cleanup_partials(self, t: _Task) -> None:
        for it in t.plan.items:
            try:
                Path(str(self._dest(t, it)) + ".part").unlink(missing_ok=True)
            except (OSError, DownloadError):
                pass

    # ---- one file -----------------------------------------------------------------
    def _download_item(self, t: _Task, item) -> None:
        dest = self._dest(t, item)
        self._check_url(t.plan, item.url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        t.current = Path(item.rel_path).name
        if dest.is_file() and (item.size is None or dest.stat().st_size == item.size):
            if not item.md5 or self._md5(dest) == item.md5.lower():
                t.done_bytes += dest.stat().st_size                      # already complete: nothing to fetch
                return
            dest.unlink()
        part = Path(str(dest) + ".part")
        attempts = 0
        fresh_retry = False
        while True:
            try:
                self._fetch(t, item, part)
                self._verify(item, part)
                os.replace(part, dest)
                return
            except _Stop:
                raise
            except TransientError as exc:
                attempts += 1
                if attempts > self.retries:
                    raise DownloadError(f"{t.current}: {exc} (gave up after {self.retries} retries)") from exc
                delay = self.backoff[min(attempts - 1, len(self.backoff) - 1)]
                log.warning("Retrying %s in %.1fs: %s", t.current, delay, exc)
                with self._lock:
                    t.notes.append(f"Retrying {t.current} ({attempts}/{self.retries}): {exc}")
                    t.notes = t.notes[-5:]
                self._interruptible_sleep(t, delay)
            except DownloadError as exc:
                if "checksum" in str(exc) and not fresh_retry:
                    fresh_retry = True                                   # one clean re-download before giving up
                    part.unlink(missing_ok=True)
                    t.done_bytes = t.file_base
                    continue
                part.unlink(missing_ok=True) if "checksum" in str(exc) or "size" in str(exc) else None
                raise

    def _interruptible_sleep(self, t: _Task, seconds: float) -> None:
        ev = self._events[t.id]
        if ev.wait(timeout=seconds) or self._stop.is_set():
            raise _Stop()

    def _open(self, req):
        if self._opener:
            return self._opener(req, timeout=self.timeout)
        return urllib.request.build_opener(_SafeRedirect(req_allowed(req))).open(req, timeout=self.timeout)

    def _fetch(self, t: _Task, item, part: Path) -> None:
        have = part.stat().st_size if part.is_file() else 0
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
        if have:
            headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(item.url, headers=headers)
        req._fb_allowed = t.plan.allowed_hosts                            # read by the redirect guard
        try:
            resp = self._open(req)
        except urllib.error.HTTPError as e:
            if e.code == 416 and have:                                    # asked past the end: the part may be whole
                if item.size is not None and have == item.size:
                    return
                part.unlink(missing_ok=True)
                t.done_bytes = t.file_base
                raise TransientError("server rejected the resume range; restarting this file")
            if e.code in (429, 500, 502, 503, 504):
                raise TransientError(f"server busy (HTTP {e.code})") from e
            if e.code == 404:
                raise DownloadError(f"{t.current}: not found on the server (404)") from e
            raise DownloadError(f"{t.current}: HTTP {e.code} {getattr(e, 'reason', '')}".strip()) from e
        except DownloadError:
            raise
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
            raise TransientError(f"connection problem ({getattr(e, 'reason', e)})") from e
        with resp:
            status = getattr(resp, "status", None) or resp.getcode()
            mode = "ab"
            if have and status != 206:                                    # server ignored Range: start over
                mode, have = "wb", 0
                t.done_bytes = t.file_base
            t.done_bytes = t.file_base + have
            with open(part, mode) as out:
                while True:
                    ev = self._events[t.id]
                    if ev.is_set() or self._stop.is_set():
                        out.flush()
                        raise _Stop()
                    try:
                        chunk = resp.read(CHUNK)
                    except (socket.timeout, TimeoutError, ConnectionError, OSError, urllib.error.URLError) as e:
                        out.flush()
                        raise TransientError(f"connection lost ({e})") from e
                    if not chunk:
                        break
                    out.write(chunk)
                    t.done_bytes += len(chunk)
                    t.samples.append((time.time(), t.done_bytes))
                    self._emit(t)

    def _verify(self, item, part: Path) -> None:
        size = part.stat().st_size
        if item.size is not None and size != item.size:
            if size < item.size:
                raise TransientError(f"incomplete download ({size} of {item.size} bytes)")
            raise DownloadError(f"size mismatch: expected {item.size} bytes, got {size}")
        if item.md5 and self._md5(part) != item.md5.lower():
            raise DownloadError("checksum mismatch: the downloaded file is corrupt")

    @staticmethod
    def _md5(path: Path) -> str:
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    # ---- history -----------------------------------------------------------------------
    def _record_history(self, t: _Task) -> None:
        if not self.history_file:
            return
        entry = {"id": t.id, "label": t.plan.label, "provider": t.plan.provider, "provider_id": t.plan.provider_id,
                 "state": t.state, "bytes": t.done_bytes, "error": t.error, "finished": t.finished,
                 "dest": str(t.dest_dir)}
        try:
            data = json.loads(self.history_file.read_text(encoding="utf-8")) if self.history_file.is_file() else []
            data = (data + [entry])[-200:]
            self.history_file.parent.mkdir(parents=True, exist_ok=True)
            self.history_file.write_text(json.dumps(data, indent=1), encoding="utf-8")
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Could not update download history: %s", exc)

    def history(self) -> list[dict]:
        try:
            return json.loads(self.history_file.read_text(encoding="utf-8")) if self.history_file and self.history_file.is_file() else []
        except (OSError, json.JSONDecodeError):
            return []


def req_allowed(req) -> tuple:
    return getattr(req, "_fb_allowed", ())
