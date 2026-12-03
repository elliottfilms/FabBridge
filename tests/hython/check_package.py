"""Runs INSIDE Houdini with the FabBridge package loaded via HOUDINI_PACKAGE_DIR (no sys.path tricks).

    set HOUDINI_PACKAGE_DIR=<dir containing fabbridge.json from install_package.py>
    hython tests/hython/check_package.py
"""
import sys

import hou

problems = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg, flush=True)
    if not cond:
        problems.append(msg)


import os
check(bool(os.environ.get("FABBRIDGE_HOUDINI")), "FABBRIDGE_HOUDINI env set by package")
try:
    import fabbridge_houdini
    from fabbridge_houdini import client, importer, protocol, session
    check(True, f"import fabbridge_houdini {fabbridge_houdini.__version__} from {os.path.dirname(fabbridge_houdini.__file__)}")
except ImportError as e:
    check(False, f"import fabbridge_houdini: {e}")

shelf = hou.shelves.shelves().get("fabbridge")
check(shelf is not None, "shelf 'fabbridge' registered")
if shelf:
    names = [t.name() for t in shelf.tools()]
    check(names == ["fabbridge_launch", "fabbridge_connect", "fabbridge_disconnect"], f"shelf tools {names}")
tools = hou.shelves.tools()
check({"fabbridge_launch", "fabbridge_connect", "fabbridge_disconnect"} <= set(tools), "tools registered")
if "fabbridge_launch" in tools:
    t = tools["fabbridge_launch"]
    check(t.icon() == "FABBRIDGE_launch", f"launch tool icon {t.icon()!r}")
    check(os.path.isfile(os.path.join(os.environ.get("FABBRIDGE_HOUDINI", ""), "config", "Icons", "FABBRIDGE_launch.png")),
          "launch tool icon file ships in the package")
    try:
        compile(t.script(), "shelf:launch", "exec")
        from fabbridge_houdini import launcher
        cmd = launcher.find_command()
        check(os.path.exists(cmd[0]) and os.path.exists(cmd[-1]), f"launcher finds the app: {cmd}")
    except Exception as e:
        check(False, f"launch tool: {e!r}")

ifaces = hou.pypanel.interfaces()
check("fabbridge" in ifaces, "python panel interface 'fabbridge' registered")
if "fabbridge" in ifaces:
    src = ifaces["fabbridge"].script()
    check("FabBridgePanel" in src, "panel script references FabBridgePanel")

try:
    from fabbridge_houdini import panel_ui                      # needs PySide6 shipped with Houdini
    check(hasattr(panel_ui, "FabBridgePanel"), "panel_ui imports under Houdini's PySide6")
except Exception as e:
    check(False, f"panel_ui import: {e}")

# the shelf script must run without error and start/stop a connection thread
if "fabbridge_connect" in tools:
    try:
        exec(compile(tools["fabbridge_connect"].script(), "shelf:connect", "exec"), {})
        check(session._client is not None, "connect tool created a client")
        exec(compile(tools["fabbridge_disconnect"].script(), "shelf:disconnect", "exec"), {})
        check(session._client is None, "disconnect tool cleared it")
    except Exception as e:
        check(False, f"shelf scripts: {e!r}")

print("RESULT", "FAILED" if problems else "PASSED", flush=True)
hou.exit(1 if problems else 0)
