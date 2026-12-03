"""Background ingestion so the UI never blocks on hashing, copying or extraction."""
from __future__ import annotations

import logging
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ..backend.ingest.archives import ArchiveError, extract_zip
from .context import AppContext

log = logging.getLogger(__name__)


@dataclass
class IngestJob:
    path: Path
    origin: str                       # 'browser' | 'launcher' | 'local'
    name: str | None = None
    fields: dict = field(default_factory=dict)   # listing_url, publisher, ...
    delete_source: bool = False       # remove the .zip once it is safely in the library (downloads, not hand-picked files)


class IngestWorker(QThread):
    asset_added = Signal(dict)        # asset row (may carry 'duplicate': True)
    failed = Signal(str, str)         # job name, human-readable reason
    # Per-job progress for the activity queue: (index in this batch, label[, detail])
    job_started = Signal(int, str)
    job_done = Signal(int, str, str)
    job_failed = Signal(int, str, str)

    def __init__(self, ctx: AppContext, jobs: list[IngestJob], parent=None):
        super().__init__(parent)
        self.ctx, self.jobs = ctx, jobs

    def run(self):
        for idx, job in enumerate(self.jobs):
            label = job.name or job.path.name
            self.job_started.emit(idx, label)
            try:
                asset = self._ingest(job)
                self.asset_added.emit(asset)
                self.job_done.emit(idx, label, "already in the library" if asset.get("duplicate") else "imported")
            except (ArchiveError, OSError, ValueError) as exc:
                log.error("Ingest failed for %s: %s", job.path, exc)
                self.failed.emit(label, str(exc))
                self.job_failed.emit(idx, label, str(exc))
            except Exception as exc:  # keep the worker alive for remaining jobs
                log.exception("Unexpected ingest error for %s", job.path)
                self.failed.emit(label, f"unexpected error: {exc}")
                self.job_failed.emit(idx, label, f"unexpected error: {exc}")

    def _ingest(self, job: IngestJob) -> dict:
        lib = self.ctx.library
        if job.path.is_dir():
            return lib.add_from_directory(job.path, job.name or job.path.name, job.origin, **job.fields)
        if job.path.suffix.lower() == ".zip":
            tmp = Path(self.ctx.settings.temp_dir) / uuid.uuid4().hex
            try:
                extracted = extract_zip(job.path, tmp)
                result = lib.add_from_directory(extracted, job.name or job.path.stem, job.origin,
                                                move=True, **job.fields)
                if job.delete_source and getattr(self.ctx.settings, "delete_archives_after_import", True):
                    try:
                        job.path.unlink()                  # only after a successful import: the library now holds the files
                    except OSError as exc:
                        log.warning("Could not delete %s after import: %s", job.path, exc)
                return result
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        raise ValueError(f"{job.path.name}: only folders and .zip archives can be imported")


# ---------------------------------------------------------------------------------- async helper
from PySide6.QtCore import QObject, QRunnable, QThreadPool


class _CallSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Call(QRunnable):
    def __init__(self, fn, sig: _CallSignals):
        super().__init__()
        self.fn, self.sig = fn, sig
        self.setAutoDelete(True)

    def run(self):
        try:
            result = self.fn()
        except Exception as exc:                       # provider errors carry readable messages; others are logged
            if type(exc).__name__ not in ("ProviderError", "FabError", "AuthError"):
                log.exception("Background call failed")
            self.sig.failed.emit(str(exc) or type(exc).__name__)
            return
        self.sig.done.emit(result)


class AsyncCalls(QObject):
    """Run blocking calls (network, disk scans) on a pool and deliver the result on the GUI thread."""

    def __init__(self, parent=None, threads: int = 6):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(threads)
        self._live: set[_CallSignals] = set()

    def submit(self, fn, ok=None, err=None) -> None:
        sig = _CallSignals()
        self._live.add(sig)

        def finish(handler, value):
            self._live.discard(sig)
            if handler:
                handler(value)
        sig.done.connect(lambda v: finish(ok, v))
        sig.failed.connect(lambda m: finish(err, m))
        self.pool.start(_Call(fn, sig))

    def wait(self, ms: int = 10000) -> bool:
        return self.pool.waitForDone(ms)
