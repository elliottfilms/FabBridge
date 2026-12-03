"""Receiver for the Epic Games Launcher "Custom (socket port)" export target.

Epic's documentation says the Launcher sends JSON asset metadata to a local TCP
port. **The exact payload schema is NOT verified.** So this receiver is in
discovery mode:

* every payload is saved verbatim to the captures directory (so the real schema
  can be inspected and the parser tightened);
* ``extract_assets`` is deliberately tolerant: it only trusts string values that
  point at files or folders that actually exist on disk, and a name from common
  keys if present. It never fabricates fields.

Framing: the Launcher is assumed to connect, send, and close (as Quixel Bridge
did). The receiver reads until EOF, decodes UTF-8, and caps the size.
"""
from __future__ import annotations

import json
import logging
import socketserver
import threading
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

MAX_PAYLOAD = 64 << 20
NAME_KEYS = ("name", "title", "assetName", "asset_name", "listingTitle")


def _walk(obj: Any):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield None, v
            yield from _walk(v)


def extract_assets(payload: Any) -> list[dict]:
    """Return [{'name': str|None, 'paths': [Path,...]}] for each asset-like entry found."""
    items = payload if isinstance(payload, list) else [payload]
    out = []
    for item in items:
        paths: list[Path] = []
        name = None
        for key, val in _walk(item):
            if name is None and key in NAME_KEYS and isinstance(val, str) and val.strip():
                name = val.strip()
            if isinstance(val, str) and len(val) < 1024 and ("/" in val or "\\" in val):
                try:
                    p = Path(val)
                    if p.is_absolute() and p.exists():
                        paths.append(p)
                except (OSError, ValueError):
                    pass
        if paths:
            out.append({"name": name, "paths": paths})
    return out


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        srv: LauncherReceiver = self.server.owner  # type: ignore[attr-defined]
        self.request.settimeout(10)
        chunks, total = [], 0
        try:
            while True:
                b = self.request.recv(65536)
                if not b:
                    break
                total += len(b)
                if total > MAX_PAYLOAD:
                    log.error("Launcher payload exceeds %d bytes; dropped", MAX_PAYLOAD)
                    return
                chunks.append(b)
        except OSError as exc:
            log.warning("Launcher connection error: %s", exc)
        raw = b"".join(chunks)
        if raw:
            srv.handle_raw(raw)


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class LauncherReceiver:
    def __init__(self, port: int, captures_dir: str | Path,
                 on_assets: Callable[[list[dict], Any], None]):
        self.port = port
        self.captures_dir = Path(captures_dir)
        self.on_assets = on_assets
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        """Bind to 127.0.0.1 only. Returns the actual port (useful with port 0)."""
        self._server = _Server(("127.0.0.1", self.port), _Handler)
        self._server.owner = self  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, name="launcher-recv", daemon=True)
        self._thread.start()
        log.info("Listening for Launcher exports on 127.0.0.1:%d", self.port)
        return self.port

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def handle_raw(self, raw: bytes) -> None:
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        cap = self.captures_dir / f"launcher_{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns() % 10**6}.json"
        try:
            cap.write_bytes(raw)
        except OSError as exc:
            log.error("Could not save capture: %s", exc)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            log.error("Launcher payload is not valid UTF-8 JSON (%s); raw saved to %s", exc, cap)
            return
        try:
            self.on_assets(extract_assets(payload), payload)
        except Exception:
            log.exception("Handler failed for Launcher payload (raw saved to %s)", cap)
