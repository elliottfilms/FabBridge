"""Import several assets as ONE undoable step, and tie them together in Solaris.

``run_batch`` runs every import inside a single ``hou.undos.group("Import Quixel assets")`` so one Ctrl+Z removes the
whole batch, then (by default) wires the new LOP nodes into one Merge LOP and lays them out in a tidy row above it.
Main thread only (the caller hands it to Houdini's main thread). A failed asset does not stop the others.
"""
from __future__ import annotations

import logging

log = logging.getLogger("fabbridge_houdini")

UNDO_LABEL = "Import Quixel assets"
MERGE_NAME = "quixel_assets"
SPACING_X, SPACING_Y = 3.0, 2.5


def lop_nodes(hou, paths) -> list:
    """The nodes among ``paths`` that live directly in /stage (the only ones a Merge LOP can take)."""
    out = []
    for p in paths:
        n = hou.node(p)
        if n is not None and n.parent() == hou.node("/stage"):
            out.append(n)
    return out


def tidy_and_merge(hou, nodes: list, merge: bool = True):
    """Lay ``nodes`` out in a row and (when ``merge``) connect them to a new Merge LOP below. Returns the merge node or None.
    With fewer than two nodes there is nothing to merge; the node is only positioned."""
    if not nodes:
        return None
    x0, y0 = nodes[0].position()[0], nodes[0].position()[1]
    for i, n in enumerate(nodes):
        n.setPosition(hou.Vector2(x0 + i * SPACING_X, y0))
    if not merge or len(nodes) < 2:
        return None
    stage = nodes[0].parent()
    m = stage.createNode("merge")
    m.setName(MERGE_NAME, unique_name=True)
    for i, n in enumerate(nodes):
        m.setInput(i, n)
    m.setPosition(hou.Vector2(x0 + (len(nodes) - 1) * SPACING_X / 2, y0 - SPACING_Y))
    m.setDisplayFlag(True)
    try:
        m.setRenderFlag(True)
    except Exception:                                        # not every LOP type has the flag
        pass
    return m


def run_batch(items: list[dict], merge: bool, run_one, emit=None) -> dict:
    """``items``: the import messages. ``run_one(item) -> result dict`` imports one asset. ``emit(item, result)`` is called
    right after each asset so the app's progress is live. Returns {'results': [...], 'merge': path or ''}."""
    import hou
    results, nodes = [], []
    with hou.undos.group(UNDO_LABEL):
        for item in items:
            try:
                res = run_one(item) or {}
            except Exception as exc:                          # one broken asset must not take down the rest
                log.exception("batch import: %s crashed", (item.get("asset") or {}).get("name"))
                res = {"ok": False, "nodes": [], "message": f"Import crashed in Houdini: {type(exc).__name__}: {exc}"}
            results.append(res)
            if res.get("ok"):
                nodes += lop_nodes(hou, res.get("nodes") or [])
            if emit is not None:
                try:
                    emit(item, res)
                except Exception:
                    log.debug("batch progress could not be sent", exc_info=True)
        mnode = None
        try:
            mnode = tidy_and_merge(hou, nodes, merge)
        except hou.Error:
            log.warning("batch import: could not merge or lay out the nodes", exc_info=True)
        if nodes:
            nodes[-1].setSelected(True, clear_all_selected=True)
            for n in nodes[:-1]:
                n.setSelected(True)
    return {"results": results, "merge": mnode.path() if mnode is not None else ""}
