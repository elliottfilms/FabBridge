"""Houdini-side connection to the FabBridge desktop app. Standard library only; no ``hou`` import here.

Runs a background thread that connects out to FabBridge, authenticates (mutual HMAC),
heartbeats, and reconnects with exponential backoff if the app is closed or restarted.
Import requests are handed to ``run_on_main`` because ``hou`` must only be touched from
Houdini's main thread; inside Houdini that is ``hdefereval.executeInMainThreadWithResult``.
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Callable

from . import protocol as P

log = logging.getLogger("fabbridge_houdini")

DISCONNECTED, CONNECTING, CONNECTED, AUTH_FAILED, NO_TOKEN = (
    "disconnected", "connecting", "connected", "auth_failed", "no_token")


class BridgeClient:
    def __init__(self, session_info: Callable[[], dict], handle_import: Callable[[dict], dict],
                 run_on_main: Callable[[Callable, ], object] | None = None,
                 host: str = "127.0.0.1", port: int | None = None, token_dir: str | None = None,
                 on_status: Callable[[str, str], None] | None = None,
                 ping_interval: float = 10.0, backoff: tuple[float, float] = (1.0, 15.0),
                 on_connect: Callable[[], None] | None = None, handle_batch: Callable | None = None):
        self.session_info = session_info
        self.handle_batch = handle_batch              # (items, merge, run_one, emit) -> dict; default: batch.run_batch (needs hou)
        self.handle_import = handle_import
        self.run_on_main = run_on_main or (lambda fn: fn())
        self.host, self.token_dir = host, token_dir
        self.fixed_port = port                       # None = follow the port the running app published in bridge.json
        self.port = port or P.DEFAULT_PORT
        self._activate = False                        # send "activate" as soon as (and whenever) we are connected
        self.on_status = on_status or (lambda s, m: None)
        self.on_connect = on_connect or (lambda: None)
        self.ping_interval, self.backoff = ping_interval, backoff
        self.status, self.message = DISCONNECTED, ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()

    # -- control ----------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="fabbridge-client", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        s = self._sock
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()
        if self._thread:
            self._thread.join(timeout=3)
        self._set(DISCONNECTED, "Disconnected")

    def _set(self, status: str, message: str = "") -> None:
        if (status, message) != (self.status, self.message):
            self.status, self.message = status, message
            try:
                self.on_status(status, message)
            except Exception:
                log.exception("status callback failed")

    # -- main loop --------------------------------------------------------
    def _run(self) -> None:
        delay = self.backoff[0]
        while not self._stop.is_set():
            token = P.read_token(self.token_dir)
            if token is None:
                self._set(NO_TOKEN, "FabBridge has not been run yet on this machine (no shared token found).")
                self._stop.wait(delay)
                delay = min(delay * 2, self.backoff[1])
                continue
            ep = None if self.fixed_port else P.read_endpoint(self.token_dir)
            if ep:
                self.host, self.port = ep.get("host") or self.host, ep["port"]
            self._set(CONNECTING, f"Connecting to FabBridge on port {self.port}…")
            try:
                self._session(token)
                delay = self.backoff[0]          # a session that got established resets the backoff
            except P.ProtocolError as exc:
                log.warning("FabBridge session ended: protocol error: %s", exc)
                self._set(DISCONNECTED, f"Protocol error: {exc}")
            except OSError as exc:
                log.info("FabBridge session ended: %s", exc)
                if self.status != AUTH_FAILED:
                    self._set(DISCONNECTED, f"FabBridge not reachable ({exc.strerror or exc}); retrying…")
            if self._stop.is_set():
                break
            self._stop.wait(delay)
            delay = min(delay * 2, self.backoff[1])

    def _recv(self, sock, reader, timeout: float):
        if reader.pending:
            return reader.pending.pop(0)
        sock.settimeout(timeout)
        try:
            data = sock.recv(65536)
        except socket.timeout:
            return None
        if not data:
            raise OSError("connection closed by FabBridge")
        msgs = reader.feed(data)
        reader.pending.extend(msgs[1:])
        return msgs[0] if msgs else None

    def _send(self, sock, msg: dict) -> None:
        data = P.encode(msg)
        with self._send_lock:
            sock.sendall(data)         # the socket has a 1 s recv timeout; sendall of these small frames never needs longer

    def _session(self, token: str) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=5)
        self._sock = sock
        reader = P.FrameReader()
        try:
            if self._stop.is_set():      # stop() raced with connecting: don't register a ghost session
                return
            ch = self._recv(sock, reader, 5)
            if not ch or ch.get("type") != "challenge" or not isinstance(ch.get("nonce"), str):
                raise P.ProtocolError("server did not send a challenge (is something else on this port?)")
            cnonce = P.new_nonce()
            self._send(sock, {"type": "hello", "protocol": P.PROTOCOL_VERSION, "nonce": cnonce,
                              "proof": P.proof(token, ch["nonce"], "client"), "session": self.session_info()})
            w = self._recv(sock, reader, 5)
            if w and w.get("type") == "error":
                self._set(AUTH_FAILED, "FabBridge rejected the shared token.")
                raise OSError("authentication failed")
            if not w or w.get("type") != "welcome" or not P.check_proof(token, cnonce, "server", w.get("proof")):
                self._set(AUTH_FAILED, "The program on this port could not prove it is FabBridge; not connecting.")
                raise OSError("server authentication failed")
            self._set(CONNECTED, "Connected to FabBridge")
            if self._activate:
                self._send(sock, {"type": "activate"})
            try:
                self.on_connect()                              # e.g. tell the app which assets are already in this scene
            except Exception:
                log.debug("on_connect callback failed", exc_info=True)
            # Heartbeats come from their own thread: an import runs on Houdini's main thread and can take far longer
            # than the server's heartbeat timeout. Without this the server dropped the session mid-import and
            # reported the job as failed while Houdini carried on and finished it.
            beat_stop = threading.Event()

            def beat():
                while not beat_stop.is_set() and not self._stop.is_set():
                    try:
                        self._send(sock, {"type": "ping", "hip": self._hip()})
                    except OSError:
                        return
                    beat_stop.wait(self.ping_interval)
            hb = threading.Thread(target=beat, name="fabbridge-heartbeat", daemon=True)
            hb.start()
            try:
                while not self._stop.is_set():
                    m = self._recv(sock, reader, 1.0)
                    if m and m["type"] == "import":
                        self._do_import(sock, m)
                    elif m and m["type"] == "import_batch":
                        self._do_batch(sock, m)
                    elif m and m["type"] == "validate":
                        self._do_validate(sock, m)
            finally:
                beat_stop.set()
        finally:
            self._sock = None
            try:
                sock.close()
            except OSError:
                pass
            if self.status == CONNECTED:
                self._set(DISCONNECTED, "Connection to FabBridge lost; retrying…")

    def activate(self, raise_window: bool = False) -> None:
        """Tell the app this is the Houdini session the user is working in (and optionally raise its window).
        Remembered if not connected yet: it is sent the moment the connection is up."""
        self._activate = True
        s = self._sock
        if s is not None and self.status == CONNECTED:
            try:
                self._send(s, {"type": "raise" if raise_window else "activate"})
            except OSError:
                pass

    def send_event(self, msg: dict) -> bool:
        """Best-effort one-way message to the app (any thread). False when not connected."""
        s = self._sock
        if s is None or self.status != CONNECTED:
            return False
        try:
            self._send(s, msg)
            return True
        except OSError:
            return False

    def _hip(self) -> str:
        try:
            return str(self.session_info().get("hip") or "")
        except Exception:
            return ""

    def _do_validate(self, sock, m: dict) -> None:
        """Run the USD diagnostic on a file (reads with pxr only; touches no scene node, so no main-thread hop is needed)."""
        reply = {"type": "validate_result", "request_id": m.get("request_id"), "ok": False, "text": "", "problems": []}
        try:
            from .usd import diagnose
            d = diagnose.diagnose(str(m.get("path") or ""))
            text = diagnose.format_report(d)
            log.info("%s", text)
            reply.update(ok=bool(d["ok"]), text=text, problems=d["problems"])
        except Exception as exc:
            log.exception("validate failed")
            reply["text"] = f"The diagnostic could not run: {type(exc).__name__}: {exc}"
        self._send(sock, reply)

    def _do_batch(self, sock, m: dict) -> None:
        """Several imports as one undo step (see ``batch.run_batch``); each asset's result is sent as soon as it is done."""
        items = [i for i in (m.get("items") or []) if isinstance(i, dict)]

        def emit(item, result):                     # runs on Houdini's main thread; the socket send is thread-safe
            item["_answered"] = True
            self._send(sock, self._reply(item.get("job_id"), result))

        def work():
            fn = self.handle_batch
            if fn is None:
                from .batch import run_batch as fn
            return fn(items, bool(m.get("merge", True)), self.handle_import, emit)
        try:
            self.run_on_main(work)
        except Exception as exc:
            log.exception("batch import failed")
            for item in items:                      # whatever was not answered yet is reported as failed
                if not item.get("_answered"):
                    self._send(sock, self._reply(item.get("job_id"), {"ok": False, "message": f"Batch import crashed: {exc}"}))

    def _do_import(self, sock, m: dict) -> None:
        job_id = m.get("job_id")
        try:
            result = self.run_on_main(lambda: self.handle_import(m)) or {}
        except Exception as exc:                # an import must never kill the connection
            log.exception("import failed")
            result = {"ok": False, "message": f"Import crashed: {exc}", "nodes": []}
        self._send(sock, self._reply(job_id, result))

    @staticmethod
    def _reply(job_id, result: dict) -> dict:
        reply = {"type": "import_result", "job_id": job_id, "ok": bool(result.get("ok")),
                 "message": str(result.get("message", "")), "nodes": list(result.get("nodes", []))}
        for extra in ("usd", "gallery"):                       # optional: where the component was written / catalog item
            if result.get(extra):
                reply[extra] = str(result[extra])
        if isinstance(result.get("diagnostics"), dict):
            reply["diagnostics"] = result["diagnostics"]
        return reply
