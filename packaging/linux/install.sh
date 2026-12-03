#!/bin/sh
# FabBridge installer for Linux (RHEL / Rocky / Alma and other distributions). POSIX sh, no root needed.
#
#   packaging/linux/install.sh                       create .venv, install dependencies, add menu entry + `fabbridge`
#   packaging/linux/install.sh --houdini 21.0        ... and install the Houdini package for that version
#   packaging/linux/install.sh --browser chrome      ... and register the browser extension's native-messaging host (chrome|chromium|edge|firefox,
#                                                       repeatable; per-user manifests only, see INSTALL.txt for loading the extension)
#   packaging/linux/install.sh --dry-run             print what would happen, change nothing
#   packaging/linux/install.sh --uninstall           remove the menu entry and command (keeps .venv and your library)
#
# Options: --python PATH (interpreter to build the venv with)   --no-venv (reuse an existing .venv)
#          --no-desktop (skip the menu entry / command)         --houdini VER (repeatable)   --browser NAME (repeatable)
#
# Nothing here touches your asset library, other Houdini packages, or anything outside:
#   ./.venv, ~/.local/bin/fabbridge, $XDG_DATA_HOME/applications/fabbridge.desktop, and (only if asked)
#   <houdini prefs>/packages/fabbridge.json, and (only if asked) the browser's per-user NativeMessagingHosts/com.fabbridge.host.json.
set -eu

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
DRY=0
UNINSTALL=0
NO_VENV=0
NO_DESKTOP=0
PYTHON=""
HOUDINI_VERSIONS=""
BROWSERS=""

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        --uninstall) UNINSTALL=1 ;;
        --no-venv) NO_VENV=1 ;;
        --no-desktop) NO_DESKTOP=1 ;;
        --python) shift; PYTHON="${1:?--python needs a path}" ;;
        --houdini) shift; HOUDINI_VERSIONS="$HOUDINI_VERSIONS ${1:?--houdini needs a version, e.g. 21.0}" ;;
        --browser) shift; BROWSERS="$BROWSERS ${1:?--browser needs a name: chrome, chromium, edge or firefox}" ;;
        -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
    esac
    shift
done

BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
WRAPPER="${BIN_DIR}/fabbridge"
DESKTOP="${APPS_DIR}/fabbridge.desktop"
VENV_PY="${ROOT}/.venv/bin/python"

say() { printf '%s\n' "$*"; }
run() {
    if [ "$DRY" = 1 ]; then say "[dry-run] $*"; else "$@"; fi
}

if [ "$UNINSTALL" = 1 ]; then
    run rm -f "$WRAPPER" "$DESKTOP"
    for v in $HOUDINI_VERSIONS; do
        run "$VENV_PY" "$ROOT/houdini/package/install_package.py" --houdini "$v" --remove
    done
    for b in $BROWSERS; do
        run env PYTHONPATH="$ROOT/src" "$VENV_PY" -m fabbridge.native_host.install --remove --browser "$b"
    done
    say "Removed the menu entry and the fabbridge command. ${ROOT}/.venv and your library were left alone."
    exit 0
fi

# ---- Python environment -------------------------------------------------------------------------------------------
if [ "$NO_VENV" = 0 ]; then
    if [ -z "$PYTHON" ]; then
        for cand in python3.11 python3.12 python3.10 python3; do
            if command -v "$cand" >/dev/null 2>&1; then PYTHON=$cand; break; fi
        done
    fi
    if [ -z "$PYTHON" ]; then                 # no system Python 3.10+? Houdini ships one (hfs*/python/bin)
        for cand in /opt/hfs22*/python/bin/python3 /opt/hfs21*/python/bin/python3 /opt/hfs*/python/bin/python3; do
            if [ -x "$cand" ] && "$cand" -c 'import sys, venv; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
                PYTHON=$cand; say "Using Houdini's Python: $PYTHON"; break
            fi
        done
    fi
    [ -n "$PYTHON" ] || { say "error: no Python 3.10+ found; install python3.11 (e.g. 'sudo dnf install python3.11'), or pass --python (Houdini's own works: /opt/hfsXX/python/bin/python3)" >&2; exit 1; }
    if [ "$DRY" = 0 ]; then
        "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
            || { say "error: $PYTHON is older than 3.10" >&2; exit 1; }
    fi
    run "$PYTHON" -m venv "$ROOT/.venv"
    if [ -d "$ROOT/wheels" ] && ls "$ROOT"/wheels/*.whl >/dev/null 2>&1; then
        say "Installing from the bundled wheels (no internet needed)"
        run "$VENV_PY" -m pip install --no-index --find-links "$ROOT/wheels" -r "$ROOT/requirements.txt"
    else
        run "$VENV_PY" -m pip install --upgrade pip
        run "$VENV_PY" -m pip install -r "$ROOT/requirements.txt"
    fi
else
    say "Reusing the existing environment at $ROOT/.venv"
fi

# ---- `fabbridge` command and application-menu entry -----------------------------------------------------------------
if [ "$NO_DESKTOP" = 0 ]; then
    if [ "$DRY" = 1 ]; then
        say "[dry-run] write $WRAPPER  (runs $VENV_PY $ROOT/FabBridge.pyw)"
        say "[dry-run] write $DESKTOP  (icon $ROOT/src/fabbridge/resources/fabbridge.png)"
    else
        mkdir -p "$BIN_DIR" "$APPS_DIR"
        cat > "$WRAPPER" <<EOF
#!/bin/sh
exec "$VENV_PY" "$ROOT/FabBridge.pyw" "\$@"
EOF
        chmod 755 "$WRAPPER"
        cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=FabBridge
Comment=Fab asset library for Houdini
Exec=$WRAPPER
Icon=$ROOT/src/fabbridge/resources/fabbridge.png
Terminal=false
Categories=Graphics;3DGraphics;
StartupNotify=false
EOF
        chmod 644 "$DESKTOP"
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
        fi
        say "Installed: $WRAPPER and $DESKTOP"
        case ":$PATH:" in
            *":$BIN_DIR:"*) ;;
            *) say "note: $BIN_DIR is not on your PATH; add it to run 'fabbridge' from a terminal." ;;
        esac
    fi
fi

# ---- Houdini package (opt-in) -------------------------------------------------------------------------------------------
for v in $HOUDINI_VERSIONS; do
    run "$VENV_PY" "$ROOT/houdini/package/install_package.py" --houdini "$v"
done

# ---- Browser extension native-messaging host (opt-in) ------------------------------------------------------------------------
for b in $BROWSERS; do
    run env PYTHONPATH="$ROOT/src" "$VENV_PY" -m fabbridge.native_host.install --browser "$b"
    run env PYTHONPATH="$ROOT/src" "$VENV_PY" -m fabbridge.backend.browser_integration --stage "$b"
done

# ---- Qt platform libraries: a warning, never an error ---------------------------------------------------------------------
if [ "$DRY" = 0 ] && command -v ldconfig >/dev/null 2>&1; then
    if ! ldconfig -p 2>/dev/null | grep -q 'libxcb-cursor'; then
        say "warning: libxcb-cursor not found. Qt 6.5+ needs it on X11/XWayland:"
        say "           RHEL/Rocky/Alma: sudo dnf install xcb-util-cursor libxkbcommon-x11 mesa-libGL fontconfig"
        say "           If the window still does not appear, try:  QT_QPA_PLATFORM=xcb fabbridge"
    fi
fi
say "Done. Launch it from your application menu, or run: fabbridge"
