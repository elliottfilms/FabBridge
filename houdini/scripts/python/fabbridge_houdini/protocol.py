"""FabBridge <-> Houdini wire protocol. STANDARD LIBRARY ONLY.

This file exists twice and the two copies must stay byte-identical:
``src/fabbridge/protocol.py`` (desktop app) and
``houdini/scripts/python/fabbridge_houdini/protocol.py`` (Houdini package).
tests/test_bridge.py fails if they drift.

Framing   : 4-byte big-endian length, then UTF-8 JSON object. Max 16 MiB.
Transport : TCP on 127.0.0.1. Houdini sessions connect OUT to the app, so no
            Houdini session "owns" a port and any number can be connected.
Handshake : server -> {"type":"challenge","nonce":S}
            client -> {"type":"hello","protocol":1,"nonce":C,"proof":HMAC(token,S|"client"),"session":{...}}
            server -> {"type":"welcome","protocol":1,"proof":HMAC(token,C|"server")}
            The shared token lives in a file only the user can read, so neither side
            will talk to a stranger who merely found the port.
Messages  : ping/pong (ping carries the current hip path), import, import_result, activate (this is the session the
            user is working in), raise (bring the app window to the front).
Endpoint  : the app writes bridge.json (port, pid) next to the token; the port is not fixed.
"""
from __future__ import annotations

import hmac
import hashlib
import json
import os
import secrets
import struct
import sys
from pathlib import Path

PROTOCOL_VERSION = 1
MAX_FRAME = 16 << 20
DEFAULT_PORT = 13292
HEADER = struct.Struct(">I")


class ProtocolError(Exception):
    pass


def encode(msg: dict) -> bytes:
    body = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_FRAME:
        raise ProtocolError(f"message of {len(body)} bytes exceeds the {MAX_FRAME} byte limit")
    return HEADER.pack(len(body)) + body


class FrameReader:
    """Incremental decoder: feed() raw bytes, get back complete messages."""

    def __init__(self):
        self._buf = bytearray()
        self.pending: list[dict] = []   # messages decoded but not yet consumed by the caller

    def feed(self, data: bytes) -> list[dict]:
        self._buf += data
        out = []
        while True:
            if len(self._buf) < HEADER.size:
                break
            (n,) = HEADER.unpack_from(self._buf)
            if n > MAX_FRAME:
                raise ProtocolError(f"frame of {n} bytes exceeds the {MAX_FRAME} byte limit")
            if len(self._buf) < HEADER.size + n:
                break
            body = bytes(self._buf[HEADER.size:HEADER.size + n])
            del self._buf[:HEADER.size + n]
            try:
                msg = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProtocolError(f"invalid JSON frame: {exc}") from exc
            if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
                raise ProtocolError("frame is not an object with a string 'type'")
            out.append(msg)
        return out


# -- shared-secret authentication ------------------------------------------
def config_dir() -> Path:
    """Same location the desktop app uses; override with FABBRIDGE_CONFIG_DIR."""
    env = os.environ.get("FABBRIDGE_CONFIG_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "FabBridge"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "FabBridge"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "FabBridge"


def token_path(directory: str | Path | None = None) -> Path:
    return Path(directory) / "bridge_token" if directory else config_dir() / "bridge_token"


def ensure_token(directory: str | Path | None = None) -> str:
    """Create the shared token on first use (app side). Owner-only permissions where supported."""
    p = token_path(directory)
    if p.exists():
        t = p.read_text(encoding="ascii").strip()
        if len(t) >= 32:
            return t
    p.parent.mkdir(parents=True, exist_ok=True)
    t = secrets.token_hex(32)
    tmp = p.with_suffix(".tmp")                              # atomic: a Houdini reading right now never sees half a token
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(t)
    os.replace(tmp, p)
    return t


def read_token(directory: str | Path | None = None) -> str | None:
    """Read the token (Houdini side); None if FabBridge has never been run."""
    try:
        t = token_path(directory).read_text(encoding="ascii").strip()
    except OSError:
        return None
    return t if len(t) >= 32 else None


def endpoint_path(directory: str | Path | None = None) -> Path:
    return (Path(directory) if directory else config_dir()) / "bridge.json"


def write_endpoint(port: int, directory: str | Path | None = None) -> None:
    """App side: say where the bridge is listening (the port is not fixed: the preferred one may be taken)."""
    p = endpoint_path(directory)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"host": "127.0.0.1", "port": int(port), "pid": os.getpid(), "protocol": PROTOCOL_VERSION}),
                   encoding="utf-8")
    os.replace(tmp, p)                                    # atomic: a reader never sees half a file


def read_endpoint(directory: str | Path | None = None) -> dict | None:
    """Houdini side: the running app's endpoint, or None if there is none / it is unreadable."""
    try:
        d = json.loads(endpoint_path(directory).read_text(encoding="utf-8"))
        return d if isinstance(d.get("port"), int) and 0 < d["port"] < 65536 else None
    except (OSError, ValueError, AttributeError):
        return None


def clear_endpoint(directory: str | Path | None = None) -> None:
    """App side on shutdown: remove the file, but only if it is ours (a newer instance may have rewritten it)."""
    e = read_endpoint(directory)
    if e and e.get("pid") == os.getpid():
        try:
            endpoint_path(directory).unlink()
        except OSError:
            pass


def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if sys.platform == "win32":
        import ctypes
        _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _k32.OpenProcess.restype = ctypes.c_void_p
        _k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        _k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        _k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = _k32.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = _k32.GetExitCodeProcess(h, ctypes.byref(code))
        _k32.CloseHandle(h)
        return bool(ok) and code.value == 259                                # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def new_nonce() -> str:
    return secrets.token_hex(16)


def proof(token: str, nonce: str, role: str) -> str:
    return hmac.new(token.encode("ascii"), f"{nonce}|{role}".encode("utf-8"), hashlib.sha256).hexdigest()


def check_proof(token: str, nonce: str, role: str, given: object) -> bool:
    return isinstance(given, str) and hmac.compare_digest(proof(token, nonce, role), given)
