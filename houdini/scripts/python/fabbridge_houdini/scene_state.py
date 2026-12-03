"""Which FabBridge assets are in the current Houdini scene, cheaply.

Every node an import creates carries user data ``fabbridge_asset`` (the asset id) and ``fabbridge_options``. We remember
``{asset id: {node paths}}`` in memory and hook ``BeingDeleted`` on exactly those nodes, so a deletion is noticed the moment
it happens; nothing polls and nothing walks the stage on a timer. The scene is scanned once when a hip file is loaded or
cleared (only the children of /stage and /obj, looking for the tag).

The desktop app is told the full ``{asset id: node count}`` snapshot whenever it changes (``scene_state`` message); it
turns an asset's button back to "Import" when the asset has disappeared. ``shutdown()`` removes every callback.
"""
from __future__ import annotations

import logging
import threading

log = logging.getLogger("fabbridge_houdini")

TAG = "fabbridge_asset"
OPTIONS_TAG = "fabbridge_options"

_lock = threading.RLock()
_nodes: dict[str, set[str]] = {}            # asset id -> node paths currently in the scene
_hooked: dict[str, object] = {}              # node path -> the node we attached a callback to
_hip_cb = None
_publisher = None                            # callable(dict) -> None, set by the session once connected


def snapshot() -> dict[str, int]:
    """Pure data, safe to read from any thread (no ``hou`` calls)."""
    with _lock:
        return {uid: len(paths) for uid, paths in _nodes.items() if paths}


def set_publisher(fn) -> None:
    global _publisher
    _publisher = fn


def _publish() -> None:
    fn = _publisher
    if fn is not None:
        try:
            fn({"type": "scene_state", "assets": snapshot()})
        except Exception:
            log.debug("could not publish the scene state", exc_info=True)


def tag(node, asset_id: str, options: dict | None = None) -> None:
    """Mark a node an import created and start watching it. Main thread."""
    import json
    node.setUserData(TAG, str(asset_id))
    if options:
        keep = {k: options[k] for k in ("target", "max_resolution", "lods", "duplicate") if k in options}
        node.setUserData(OPTIONS_TAG, json.dumps(keep))
    _attach(node, str(asset_id))
    _publish()


def _attach(node, asset_id: str) -> None:
    import hou
    path = node.path()
    with _lock:
        _nodes.setdefault(asset_id, set()).add(path)
        if path in _hooked:
            return
        _hooked[path] = node
    try:
        node.addEventCallback((hou.nodeEventType.BeingDeleted,), _on_deleted)
    except hou.Error:
        log.debug("could not watch %s", path, exc_info=True)


def _on_deleted(node=None, event_type=None, **kw) -> None:
    try:
        path = node.path()
        uid = node.userData(TAG)
    except Exception:                                     # the node is already half gone
        return
    with _lock:
        _hooked.pop(path, None)
        for u in ([uid] if uid else list(_nodes)):
            if u in _nodes:
                _nodes[u].discard(path)
                if not _nodes[u]:
                    del _nodes[u]
    _publish()


def rescan() -> None:
    """Forget everything and look once at the top-level nodes of /stage and /obj for our tag (hip load / new scene)."""
    import hou
    _unhook_all()
    with _lock:
        _nodes.clear()
    for parent in ("/stage", "/obj"):
        root = hou.node(parent)
        for n in (root.children() if root else ()):
            uid = n.userData(TAG)
            if uid:
                _attach(n, uid)
    _publish()


def _unhook_all() -> None:
    import hou
    with _lock:
        nodes, _hooked_copy = list(_hooked.values()), dict(_hooked)
        _hooked.clear()
    for n in nodes:
        try:
            n.removeEventCallback((hou.nodeEventType.BeingDeleted,), _on_deleted)
        except Exception:                                # already deleted: nothing to remove
            pass


def _on_hip_event(event_type) -> None:
    import hou
    if event_type in (hou.hipFileEventType.AfterLoad, hou.hipFileEventType.AfterClear, hou.hipFileEventType.AfterMerge):
        rescan()


def start() -> None:
    """Hook hip load / clear, scan the current scene once. Safe to call repeatedly."""
    global _hip_cb
    import hou
    if _hip_cb is None:
        _hip_cb = _on_hip_event
        hou.hipFile.addEventCallback(_hip_cb)
    rescan()


def shutdown() -> None:
    """Remove every callback (no dangling callbacks may outlive the connection)."""
    global _hip_cb, _publisher
    try:
        import hou
        if _hip_cb is not None:
            hou.hipFile.removeEventCallback(_hip_cb)
        _unhook_all()
    except Exception:
        log.debug("scene_state shutdown", exc_info=True)
    _hip_cb = None
    _publisher = None
    with _lock:
        _nodes.clear()
