"""One FabBridge connection per Houdini process. Used by the shelf tools and the Python Panel."""
from __future__ import annotations

import collections
import os
import threading
import time
import uuid

from . import protocol as P
from .client import BridgeClient

SESSION_ID = uuid.uuid4().hex
history: collections.deque = collections.deque(maxlen=50)   # (timestamp, ok, message)
_client: BridgeClient | None = None
_lock = threading.Lock()
_listeners: list = []


def _info() -> dict:
    import hou
    try:
        hip = hou.hipFile.path()
    except hou.Error:
        hip = ""
    return {"id": SESSION_ID, "name": f"Houdini {hou.applicationVersionString()} · {os.path.basename(hip) or 'untitled'}",
            "hip": hip, "houdini": hou.applicationVersionString(), "pid": os.getpid()}


def _run_on_main(fn):
    import hou
    if hou.isUIAvailable():
        import hdefereval
        return hdefereval.executeInMainThreadWithResult(fn)
    return fn()


def _handle(msg: dict) -> dict:
    """Validate, import, and answer with a structured result: ok/message/nodes plus a ``diagnostics`` record of what
    Houdini actually did (stages passed, mode, timing, node paths). Success is only reported from here."""
    import traceback
    from . import importer
    t0 = time.time()
    asset, options = msg.get("asset") or {}, msg.get("options") or {}
    stages = [{"stage": "request received", "ok": True, "detail": f"id {msg.get('job_id')}"}]
    try:
        import hou
        version = hou.applicationVersionString()
    except Exception:
        version = ""
    stages += importer.validate_request(asset, options)
    bad = [s for s in stages if not s["ok"]]
    if bad:
        result = {"ok": False, "nodes": [], "message": "Houdini rejected the request: " + "; ".join(
            f"{s['stage']} ({s['detail']})" for s in bad)}
    else:
        try:
            result = importer.run_import(asset, options)
            stages.append({"stage": "nodes built", "ok": bool(result.get("ok")),
                           "detail": ", ".join(result.get("nodes", [])[:3]) or result.get("message", "")[:120]})
        except Exception as exc:                               # a bug in the importer must come back as a reply, not a hang
            stages.append({"stage": "nodes built", "ok": False, "detail": f"{type(exc).__name__}: {exc}"})
            result = {"ok": False, "nodes": [], "message": f"Import crashed in Houdini: {type(exc).__name__}: {exc}"}
            result["traceback"] = traceback.format_exc()[-1500:]
    result["diagnostics"] = {"houdini": version, "mode": options.get("target", "obj"), "elapsed": round(time.time() - t0, 2),
                             "stages": stages, "nodes": list(result.get("nodes", [])), "usd": result.get("usd", ""),
                             "traceback": result.get("traceback", "")}
    history.appendleft((time.time(), result["ok"], result["message"]))
    _emit()
    return result


def _emit():
    for fn in list(_listeners):
        try:
            fn()
        except Exception:
            pass


def add_listener(fn) -> None:
    _listeners.append(fn)


def remove_listener(fn) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def connect(port: int | None = None, run_on_main=None, token_dir: str | None = None, **kw) -> BridgeClient:
    """Start (or return) this session's connection. Safe to call repeatedly. The port comes from FABBRIDGE_PORT if set,
    otherwise from the running app's bridge.json (the app picks a free port and publishes it)."""
    global _client
    with _lock:
        if _client is None:
            env = os.environ.get("FABBRIDGE_PORT")
            port = port or (int(env) if env else None)
            _client = BridgeClient(_info, _handle, run_on_main or _run_on_main, port=port, token_dir=token_dir,
                                   on_status=lambda s, m: _emit(), on_connect=_publish_scene, **kw)
            _start_scene_tracking(_client)
        _client.start()
        return _client


def _publish_scene() -> None:
    from . import scene_state
    c = _client
    if c is not None:
        c.send_event({"type": "scene_state", "assets": scene_state.snapshot()})


def _start_scene_tracking(client) -> None:
    """Remember which imported assets are in this scene (callbacks on exactly those nodes; see scene_state)."""
    try:
        from . import scene_state
        scene_state.set_publisher(client.send_event)
        scene_state.start()
    except Exception:
        import logging
        logging.getLogger("fabbridge_houdini").debug("scene tracking unavailable", exc_info=True)


def activate(raise_window: bool = False) -> None:
    """Mark this Houdini as the session the user is working in (the app preselects it)."""
    c = _client or connect()
    c.activate(raise_window)


def disconnect() -> None:
    global _client
    with _lock:
        c, _client = _client, None
    if c:
        c.stop()
    try:
        from . import scene_state
        scene_state.shutdown()                       # no callback may outlive the connection
    except Exception:
        pass
    _emit()


def status() -> tuple[str, str]:
    c = _client
    return (c.status, c.message) if c else ("disconnected", "Not connected")
