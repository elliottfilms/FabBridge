"""Chrome native-messaging host for FabBridge. Started by Chrome (never by hand), talks to the extension on stdin/stdout
and to the running FabBridge app over the same authenticated local bridge Houdini uses.

* Chrome side: 4-byte native-endian length + UTF-8 JSON (Chrome's native messaging framing).
* App side: FabBridge's framing and mutual HMAC handshake (src/fabbridge/protocol.py) with the shared token file, so the
  app only talks to a host that can read the user's token, and the host only to a real FabBridge.
* Only a short list of message types is forwarded from the browser, and only what the extension sends: listing facts,
  progress and finished-download paths. The host has no access to cookies or credentials and could not forward any.
* If the app is not running, messages are queued (briefly) and the extension is told; the host keeps retrying.
"""
from __future__ import annotations

import json
import os
import queue
import socket
import struct
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT_SRC = Path(__file__).resolve().parents[2]
if str(ROOT_SRC) not in sys.path:
    sys.path.insert(0, str(ROOT_SRC))

from fabbridge import protocol as P            # noqa: E402

FROM_BROWSER = {"listing", "page_state", "download_started", "download_complete", "download_failed", "progress", "needs_user",
                "ping", "hello", "login_state", "options", "options_failed", "panel_dump", "library_page", "library_done", "library_failed"}
MAX_CHROME_FRAME = 1 << 20


def read_chrome(stream):
    """One message from Chrome, or None at EOF."""
    head = stream.read(4)
    if len(head) < 4:
        return None
    (n,) = struct.unpack("=I", head)
    if n > MAX_CHROME_FRAME:
        raise ValueError(f"message of {n} bytes is too large")
    body = stream.read(n)
    if len(body) < n:
        return None
    return json.loads(body.decode("utf-8"))


def write_chrome(stream, lock: threading.Lock, msg: dict) -> None:
    data = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    with lock:
        stream.write(struct.pack("=I", len(data)) + data)
        stream.flush()


class Host:
    def __init__(self, stdin, stdout, config_dir: str | None = None, retry: float = 1.0):
        self.stdin, self.stdout = stdin, stdout
        self.config_dir = config_dir or os.environ.get("FABBRIDGE_CONFIG_DIR") or None
        self.retry = retry
        self.out_lock = threading.Lock()
        self.pending: queue.Queue = queue.Queue(maxsize=50)       # browser -> app, while the app link is down
        self.sock: socket.socket | None = None
        self.send_lock = threading.Lock()
        self.stop = threading.Event()
        self.up = False

    # -- to Chrome --------------------------------------------------------------------------------------------------
    def tell(self, msg: dict) -> None:
        try:
            write_chrome(self.stdout, self.out_lock, msg)
        except (OSError, ValueError):
            self.stop.set()

    # -- to the app -------------------------------------------------------------------------------------------------
    def to_app(self, msg: dict) -> bool:
        s = self.sock
        if s is None or not self.up:
            return False
        try:
            with self.send_lock:
                s.sendall(P.encode(msg))
            return True
        except OSError:
            return False

    def chrome_loop(self) -> None:
        while not self.stop.is_set():
            try:
                msg = read_chrome(self.stdin)
            except (ValueError, OSError):
                break
            if msg is None:
                break                                              # Chrome closed the port
            if not isinstance(msg, dict) or msg.get("type") not in FROM_BROWSER:
                continue
            if msg["type"] == "ping":
                self.tell({"type": "pong", "app": self.up})
                continue
            if not self.to_app(msg):
                try:
                    self.pending.put_nowait(msg)
                except queue.Full:
                    pass
                self.tell({"type": "app_unavailable"})
        self.stop.set()
        s = self.sock
        if s:
            try:
                s.close()
            except OSError:
                pass

    def connect_once(self) -> None:
        token = P.read_token(self.config_dir)
        ep = P.read_endpoint(self.config_dir)
        if not token or not ep:
            raise OSError("FabBridge is not running (no bridge.json)")
        sock = socket.create_connection((ep.get("host") or "127.0.0.1", ep["port"]), timeout=4)
        reader = P.FrameReader()

        def recv(timeout):
            if reader.pending:
                return reader.pending.pop(0)
            sock.settimeout(timeout)
            data = sock.recv(65536)
            if not data:
                raise OSError("closed")
            msgs = reader.feed(data)
            reader.pending.extend(msgs[1:])
            return msgs[0] if msgs else None
        try:
            ch = recv(4)
            if not ch or ch.get("type") != "challenge":
                raise OSError("not FabBridge")
            nonce = P.new_nonce()
            sock.sendall(P.encode({"type": "hello", "protocol": P.PROTOCOL_VERSION, "nonce": nonce,
                                   "proof": P.proof(token, ch["nonce"], "client"),
                                   "session": {"id": uuid.uuid4().hex, "name": "Chrome extension", "role": "browser",
                                               "pid": os.getpid()}}))
            w = recv(4)
            if not w or w.get("type") != "welcome" or not P.check_proof(token, nonce, "server", w.get("proof")):
                raise OSError("the program on that port could not prove it is FabBridge")
        except Exception:
            sock.close()
            raise
        self.sock, self.up = sock, True
        self.tell({"type": "app_connected"})
        while not self.pending.empty():                          # what the page said while we were connecting
            self.to_app(self.pending.get_nowait())
        last = time.monotonic()
        try:
            while not self.stop.is_set():
                if time.monotonic() - last > 10:
                    self.to_app({"type": "ping"})
                    last = time.monotonic()
                try:
                    m = recv(1.0)
                except socket.timeout:
                    continue
                if m and m.get("type") not in ("pong", "welcome"):
                    self.tell(m)
        finally:
            self.up = False
            self.sock = None
            try:
                sock.close()
            except OSError:
                pass
            self.tell({"type": "app_disconnected"})

    def run(self) -> int:
        t = threading.Thread(target=self.chrome_loop, daemon=True)
        t.start()
        told = False
        while not self.stop.is_set():
            try:
                self.connect_once()
                told = False
            except (OSError, P.ProtocolError):
                if not told:
                    self.tell({"type": "app_unavailable"})
                    told = True
            self.stop.wait(self.retry)
        return 0


def main() -> int:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    sys.stdout = sys.stderr                                        # nothing but framed messages may reach Chrome's pipe
    return Host(stdin, stdout).run()


if __name__ == "__main__":
    raise SystemExit(main())
