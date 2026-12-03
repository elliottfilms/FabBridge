"""Import diagnostics: one record per import request, from the click to Houdini's confirmation.

A record carries the request id (the bridge job id), the asset, provider, files, chosen format, Houdini session,
import mode, the stages that were passed (preflight, sent, Houdini's own stages) and the final outcome or error.
Records are kept in memory for the Diagnostics window and appended as JSON lines to ``imports.jsonl`` next to
the settings, so a failure can be reconstructed afterwards.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class ImportRecord:
    request_id: str
    asset_id: int | None
    asset_uid: str
    name: str
    provider: str
    local_path: str
    mode: str
    formats: list = field(default_factory=list)
    session_id: str = ""
    session_name: str = ""
    started: float = field(default_factory=time.time)
    finished: float | None = None
    state: str = "preflight"                 # preflight | sent | done | failed
    stages: list = field(default_factory=list)       # [{"stage": str, "ok": bool, "detail": str}]
    houdini: dict = field(default_factory=dict)      # diagnostics returned by Houdini
    error: str = ""

    def stage(self, name: str, ok: bool, detail: str = "") -> None:
        self.stages.append({"stage": name, "ok": ok, "detail": detail})

    def summary(self) -> str:
        t = time.strftime("%H:%M:%S", time.localtime(self.started))
        took = f" in {self.finished - self.started:.1f}s" if self.finished else ""
        head = f"[{t}] {self.request_id} {self.name} ({self.provider or 'local'}) mode={self.mode} -> {self.state}{took}"
        lines = [head]
        if self.session_name:
            lines.append(f"    session: {self.session_name}")
        if self.formats:
            lines.append(f"    formats: {', '.join(self.formats)}")
        for s in self.stages:
            lines.append(f"    {'ok  ' if s['ok'] else 'FAIL'} {s['stage']}" + (f": {s['detail']}" if s["detail"] else ""))
        for s in self.houdini.get("stages", []):
            lines.append(f"    {'ok  ' if s.get('ok') else 'FAIL'} houdini/{s.get('stage')}" + (f": {s['detail']}" if s.get("detail") else ""))
        if self.error:
            lines.append(f"    error: {self.error}")
        return "\n".join(lines)


class ImportLog:
    def __init__(self, path: str | Path | None = None, keep: int = 200):
        self.path = Path(path) if path else None
        self.records: deque[ImportRecord] = deque(maxlen=keep)
        self._by_id: dict[str, ImportRecord] = {}
        self._lock = threading.Lock()

    def add(self, rec: ImportRecord) -> ImportRecord:
        with self._lock:
            self.records.appendleft(rec)
            self._by_id[rec.request_id] = rec
            while len(self._by_id) > 400:
                self._by_id.pop(next(iter(self._by_id)))
        return rec

    def get(self, request_id: str) -> ImportRecord | None:
        return self._by_id.get(request_id)

    def finish(self, request_id: str, ok: bool, message: str, houdini: dict | None = None) -> ImportRecord | None:
        rec = self._by_id.get(request_id)
        if rec is None:
            return None
        rec.state = "done" if ok else "failed"
        rec.finished = time.time()
        rec.houdini = houdini or {}
        if not ok:
            rec.error = message
        self._write(rec)
        return rec

    def _write(self, rec: ImportRecord) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock, open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")
        except OSError as exc:
            log.warning("Could not write the import log: %s", exc)

    def text(self, limit: int = 25) -> str:
        with self._lock:
            recs = list(self.records)[:limit]
        return "\n\n".join(r.summary() for r in recs) or "(no imports yet)"
