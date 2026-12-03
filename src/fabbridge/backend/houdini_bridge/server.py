"""Desktop-side server that Houdini sessions connect to.

* Binds 127.0.0.1 only. Every connection must pass the mutual HMAC handshake.
* Any number of sessions may be connected; the caller chooses which one gets an import.
* Each import is a *job* with a state: queued -> sent -> done | failed. A job whose
  session disconnects before answering is failed with a clear message, never left hanging.
* Callbacks run on server threads; GUI code must hop to its own thread (Qt signals).
"""
from __future__ import annotations

import logging
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from ... import protocol as P

log = logging.getLogger(__name__)


class BridgeError(Exception):
    pass


@dataclass
class Session:
    id: str
    name: str
    hip: str = ""
    houdini: str = ""
    pid: int = 0
    connected_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    role: str = "houdini"            # "houdini" | "browser" (the Chrome extension, through its native-messaging host)
    browser: str = ""                # for role "browser": "chrome" | "edge" | ..., as the extension reports itself
    assets: dict = field(default_factory=dict)      # asset id -> node count, as this session last reported its scene
    active_at: float = 0.0          # when the user last said "this is the Houdini I am working in" (shelf click)
    conn: socket.socket | None = field(default=None, repr=False)
    send_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "hip": self.hip, "houdini": self.houdini, "pid": self.pid,
                "active_at": self.active_at}


@dataclass
class Job:
    id: str
    session_id: str
    asset_id: int | None
    label: str
    state: str = "queued"           # queued | sent | done | failed
    message: str = ""
    nodes: list = field(default_factory=list)
    usd: str = ""                    # USD component Houdini wrote (component imports)
    gallery: str = ""                # Asset Gallery item id, if registered
    diagnostics: dict = field(default_factory=dict)   # what Houdini reports it did (stages, mode, timing)


class HoudiniBridgeServer:
    def __init__(self, port: int, token: str, on_sessions: Callable[[list[dict]], None] | None = None,
                 on_job: Callable[[Job], None] | None = None, heartbeat_timeout: float = 30.0,
                 handshake_timeout: float = 5.0, host: str = "127.0.0.1", job_timeout: float = 900.0,
                 on_raise: Callable[[], None] | None = None,
                 on_browser: Callable[[dict], None] | None = None,
                 on_scene: Callable[[str, dict, dict], None] | None = None,
                 on_validate: Callable[[dict], None] | None = None):
        self.on_scene = on_scene or (lambda sid, before, after: None)
        self.on_validate = on_validate or (lambda m: None)
        self.on_browser = on_browser or (lambda m: None)
        self._browsers: dict[str, Session] = {}
        self.job_timeout = job_timeout
        self.on_raise = on_raise or (lambda: None)
        self.host, self.port, self.token = host, port, token
        self.on_sessions = on_sessions or (lambda s: None)
        self.on_job = on_job or (lambda j: None)
        self.heartbeat_timeout = heartbeat_timeout
        self.handshake_timeout = handshake_timeout
        self._sessions: dict[str, Session] = {}
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._notify_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # -- lifecycle --------------------------------------------------------
    def start(self) -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((self.host, self.port))
        except OSError:
            s.close()
            raise
        s.listen(16)
        s.settimeout(0.5)
        self._sock, self.port = s, s.getsockname()[1]
        self._stop.clear()
        t = threading.Thread(target=self._accept_loop, name="houdini-accept", daemon=True)
        t.start()
        self._threads.append(t)
        log.info("Houdini bridge listening on %s:%d", self.host, self.port)
        return self.port

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            sessions = list(self._sessions.values()) + list(self._browsers.values())
        for s in sessions:
            self._close(s.conn)
        if self._sock:
            self._sock.close()
            self._sock = None
        for t in self._threads:
            t.join(timeout=2)

    def start_on_any_port(self, preferred: int, tries: int = 8) -> int:
        """Listen on the preferred port, else the next few, else any free port. The chosen port is published in
        bridge.json by the caller so Houdini never has to guess."""
        last: OSError | None = None
        for p in [preferred + i for i in range(tries)] if preferred else []:
            try:
                self.port = p
                return self.start()
            except OSError as exc:
                last = exc
                log.info("Port %s unavailable (%s); trying the next", p, exc.strerror or exc)
        self.port = 0
        try:
            return self.start()
        except OSError as exc:
            raise last or exc

    # -- browser (Chrome extension) link ------------------------------------------
    BROWSER_TYPES = {"ping", "listing", "page_state", "download_started", "download_complete", "download_failed", "progress",
                     "needs_user", "hello_browser", "hello", "login_state", "options", "options_failed", "panel_dump", "library_page", "library_done", "library_failed"}

    def browser_connected(self, browser: str | None = None) -> bool:
        with self._lock:
            return any(browser is None or s.browser == browser for s in self._browsers.values())

    def browser_links(self) -> list[dict]:
        with self._lock:
            return [{"id": s.id, "browser": s.browser, "name": s.name, "since": s.connected_at, "last_seen": s.last_seen}
                    for s in self._browsers.values()]

    def send_browser(self, msg: dict, browser: str | None = None) -> bool:
        """Send to the newest connected browser link (of the given browser, when one is named: no silent use of another
        browser). False if none."""
        with self._lock:
            sess = max((s for s in self._browsers.values() if browser is None or s.browser == browser),
                       key=lambda s: s.connected_at, default=None)
        if sess is None:
            return False
        try:
            self._send(sess, msg)
            return True
        except (OSError, P.ProtocolError):
            return False

    # -- public API -------------------------------------------------------
    def sessions(self) -> list[dict]:
        with self._lock:
            return [s.public() for s in sorted(self._sessions.values(), key=lambda s: s.connected_at)]

    def assets_elsewhere(self, session_id: str) -> set:
        """Asset ids that the OTHER connected Houdini sessions report as present in their scenes."""
        with self._lock:
            return {k for s in self._sessions.values() if s.id != session_id for k in s.assets}

    def job(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def send_validate(self, session_id: str, request_id: str, path: str) -> bool:
        """Ask a Houdini session to run the USD diagnostic on ``path`` (answered with a ``validate_result`` message)."""
        with self._lock:
            sess = self._sessions.get(session_id)
        if sess is None:
            return False
        try:
            self._send(sess, {"type": "validate", "request_id": request_id, "path": path})
            return True
        except (OSError, P.ProtocolError):
            return False

    def send_batch(self, session_id: str, items: list[dict], merge: bool = True) -> None:
        """Send the held import messages (from ``send_import(hold=...)``) as ONE request: Houdini imports them inside a single
        undo group, merges the new LOP nodes by default and answers each asset with its own ``import_result``."""
        with self._lock:
            sess = self._sessions.get(session_id)
        try:
            if sess is None:
                raise BridgeError("That Houdini session is no longer connected.")
            self._send(sess, {"type": "import_batch", "items": items, "merge": bool(merge)})
        except (OSError, P.ProtocolError, BridgeError) as exc:
            for it in items:
                job = self.job(str(it.get("job_id")))
                if job and job.state not in ("done", "failed"):
                    self._finish(job, "failed", f"Could not send to Houdini: {exc}")

    def send_import(self, session_id: str, asset: dict, options: dict | None = None,
                    asset_id: int | None = None, request_id: str | None = None, hold: list | None = None) -> Job:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                raise BridgeError("That Houdini session is no longer connected.")
            job = Job(request_id or uuid.uuid4().hex[:12], session_id, asset_id, asset.get("name", "asset"))
            self._jobs[job.id] = job
        self._notify(job)
        # Mark "sent" BEFORE writing: a fast Houdini can answer before sendall() returns, and its
        # result must not be overwritten by a late "sent".
        job.state = "sent"
        self._notify(job)
        msg = {"type": "import", "job_id": job.id, "asset": asset, "options": options or {}}
        if hold is not None:                                  # part of a batch: the caller sends them together
            hold.append(msg)
            return job
        try:
            self._send(sess, msg)
        except (OSError, P.ProtocolError) as exc:
            self._finish(job, "failed", f"Could not send to Houdini: {exc}")
        return job

    # -- internals --------------------------------------------------------
    def _notify(self, job: Job) -> None:
        try:
            self.on_job(job)
        except Exception:
            log.exception("job callback failed")

    def _finish(self, job: Job, state: str, message: str, nodes: list | None = None, usd: str = "",
                gallery: str = "", diagnostics: dict | None = None) -> None:
        job.state, job.message, job.nodes, job.usd, job.gallery = state, message, nodes or [], usd, gallery
        job.diagnostics = diagnostics or {}
        self._notify(job)

    def _changed(self) -> None:
        # Snapshot AND delivery under one lock, so listeners receive snapshots in the order the
        # state changed (otherwise a stale list from a slower thread could overwrite a newer one).
        with self._notify_lock:
            try:
                self.on_sessions(self.sessions())
            except Exception:
                log.exception("sessions callback failed")

    @staticmethod
    def _close(conn) -> None:
        if conn:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass

    def _send(self, sess: Session, msg: dict) -> None:
        data = P.encode(msg)
        with sess.send_lock:
            sess.conn.sendall(data)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._serve, args=(conn, addr), name="houdini-conn", daemon=True)
            t.start()
            self._threads = [x for x in self._threads if x.is_alive()] + [t]

    def _read_one(self, conn, reader, deadline: float) -> dict | None:
        """Read one message, or None on timeout/EOF. Extra messages stay in ``reader.pending``."""
        if reader.pending:
            return reader.pending.pop(0)
        while time.monotonic() < deadline:
            conn.settimeout(max(0.05, min(1.0, deadline - time.monotonic())))
            try:
                data = conn.recv(65536)
            except socket.timeout:
                continue
            if not data:
                return None
            msgs = reader.feed(data)
            if msgs:
                reader.pending.extend(msgs[1:])
                return msgs[0]
        return None

    def _serve(self, conn: socket.socket, addr) -> None:
        reader = P.FrameReader()
        sess: Session | None = None
        try:
            nonce = P.new_nonce()
            conn.sendall(P.encode({"type": "challenge", "nonce": nonce, "protocol": P.PROTOCOL_VERSION}))
            hello = self._read_one(conn, reader, time.monotonic() + self.handshake_timeout)
            if not hello or hello.get("type") != "hello":
                log.debug("Connection from %s closed without a hello (a probe, or something else on the port)", addr)
                return
            if not P.check_proof(self.token, nonce, "client", hello.get("proof")):
                log.warning("Houdini connection from %s rejected: bad proof (wrong token?)", addr)
                try:
                    conn.sendall(P.encode({"type": "error", "message": "authentication failed"}))
                except OSError:
                    pass
                return
            info = hello.get("session") if isinstance(hello.get("session"), dict) else {}
            sid = str(info.get("id") or uuid.uuid4().hex)[:64]
            sess = Session(sid, str(info.get("name") or "Houdini")[:120], str(info.get("hip") or "")[:500],
                           str(info.get("houdini") or "")[:40], int(info.get("pid") or 0), conn=conn)
            conn.sendall(P.encode({"type": "welcome", "protocol": P.PROTOCOL_VERSION,
                                   "proof": P.proof(self.token, str(hello.get("nonce", "")), "server")}))
            if info.get("role") == "browser":
                sess.role = "browser"
                with self._lock:
                    self._browsers[sid] = sess
                self._emit_browser({"type": "_connected", "name": sess.name})
                log.info("Browser link connected: %s", sess.name)
                self._read_loop(conn, reader, sess)
                return
            with self._lock:
                old = self._sessions.get(sid)
                self._sessions[sid] = sess
            if old and old.conn is not conn:
                self._close(old.conn)      # same session reconnecting: newest connection wins
            self._changed()
            log.info("Houdini session connected: %s", sess.name)
            self._read_loop(conn, reader, sess)
        except (OSError, P.ProtocolError) as exc:
            log.info("Houdini connection ended: %s", exc)
        finally:
            self._close(conn)
            if sess and sess.role == "browser":
                with self._lock:
                    if self._browsers.get(sess.id) is sess:
                        del self._browsers[sess.id]
                self._emit_browser({"type": "_disconnected"})
                sess = None
            if sess:
                with self._lock:
                    current = self._sessions.get(sess.id)
                    if current is sess:
                        del self._sessions[sess.id]
                        orphaned = [j for j in self._jobs.values() if j.session_id == sess.id and j.state in ("queued", "sent")]
                    else:
                        orphaned = []
                for j in orphaned:
                    self._finish(j, "failed", "Houdini disconnected before finishing this import.")
                if current is sess:
                    self._changed()
                    log.info("Houdini session disconnected: %s", sess.name)
                else:
                    log.info("Houdini session %s: old connection closed (replaced by a newer one)", sess.name)

    def _read_loop(self, conn, reader, sess: Session) -> None:
        while not self._stop.is_set():
            msgs, reader.pending = reader.pending, []
            if not msgs:
                conn.settimeout(1.0)
                try:
                    data = conn.recv(65536)
                except socket.timeout:
                    quiet = time.time() - sess.last_seen
                    with self._lock:
                        busy = any(j.session_id == sess.id and j.state in ("queued", "sent") for j in self._jobs.values())
                    # An import in flight gets a much longer leash: Houdini's main thread may be busy cooking.
                    if quiet > (self.job_timeout if busy else self.heartbeat_timeout):
                        log.warning("Houdini session %s timed out after %.0fs of silence%s", sess.name, quiet,
                                    " during an import" if busy else "")
                        return
                    continue
                if not data:
                    log.info("Houdini session %s closed its connection", sess.name)
                    return
                msgs = reader.feed(data)
            for m in msgs:
                sess.last_seen = time.time()
                self._handle(sess, m)

    def _emit_browser(self, msg: dict) -> None:
        try:
            self.on_browser(msg)
        except Exception:
            log.exception("browser callback failed")

    def _handle(self, sess: Session, m: dict) -> None:
        t = m["type"]
        if sess.role == "browser":
            if t == "ping":
                try:
                    self._send(sess, {"type": "pong"})
                except OSError:
                    pass
            elif t in self.BROWSER_TYPES:
                if t == "hello":
                    sess.browser = str(m.get("browser") or "")[:20].lower()
                self._emit_browser(dict(m, _browser=sess.browser))
            else:
                log.debug("ignoring browser message type %r", t)
            return
        if t == "ping":
            hip = str(m.get("hip") or "")[:500]
            if hip != sess.hip:
                sess.hip = hip
                self._changed()
            try:
                self._send(sess, {"type": "pong"})
            except OSError:
                pass
        elif t == "activate":                      # the shelf tool was clicked in this session
            sess.active_at = time.time()
            self._changed()
        elif t == "raise":                         # ...and the user wants the app window in front
            sess.active_at = time.time()
            self._changed()
            try:
                self.on_raise()
            except Exception:
                log.exception("raise callback failed")
        elif t == "validate_result":
            try:
                self.on_validate({"request_id": str(m.get("request_id") or ""), "ok": bool(m.get("ok")), "text": str(m.get("text") or "")[:60000],
                                  "problems": [str(p) for p in (m.get("problems") or [])][:100], "session": sess.id})
            except Exception:
                log.exception("validate callback failed")
        elif t == "scene_state":                   # which imported assets are in this Houdini scene right now
            raw = m.get("assets")
            new = {}
            if isinstance(raw, dict):
                for k, v in list(raw.items())[:5000]:
                    if isinstance(k, str) and len(k) <= 300 and isinstance(v, int) and v > 0:
                        new[k] = v
            before, sess.assets = sess.assets, new
            try:
                self.on_scene(sess.id, before, new)
            except Exception:
                log.exception("scene callback failed")
        elif t == "import_result":
            with self._lock:
                job = self._jobs.get(str(m.get("job_id")))
            if job and job.session_id == sess.id:
                ok = bool(m.get("ok"))
                nodes = m.get("nodes") if isinstance(m.get("nodes"), list) else []
                self._finish(job, "done" if ok else "failed", str(m.get("message") or ""), [str(n) for n in nodes],
                             str(m.get("usd") or ""), str(m.get("gallery") or ""),
                             m.get("diagnostics") if isinstance(m.get("diagnostics"), dict) else {})
        else:
            log.debug("ignoring message type %r", t)
