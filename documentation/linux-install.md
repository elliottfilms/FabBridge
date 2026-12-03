FabBridge - Red Hat Enterprise Linux (8 / 9 and Rocky / Alma)
==============================================================
1. Copy this folder to your home directory (e.g. ~/FabBridge). Keep the folder where it is: the launcher points at it.
2. Run:      sh packaging/linux/install.sh
   - No root and no internet needed: Qt/PySide6 6.8.3 (x86_64, manylinux_2_28) is in the "wheels" folder.
   - It needs Python 3.10+. RHEL 8/9 ship 3.6/3.9, so use one of:  sudo dnf install python3.11
     or let it use Houdini's own Python (/opt/hfs*/python/bin/python3, found automatically),
     or pass one:  sh packaging/linux/install.sh --python /opt/hfs22.0.466/python/bin/python3
   - Add the Houdini package at the same time:  sh packaging/linux/install.sh --houdini 21.0   (or 22.0)
   - Preview without changing anything:        sh packaging/linux/install.sh --dry-run
3. Start it from the application menu, or run:  ~/.local/bin/fabbridge   (add ~/.local/bin to PATH if needed)

Qt on Linux needs a few system libraries. If the window does not appear (needs a desktop session, X11 or XWayland):
   sudo dnf install xcb-util-cursor xcb-util-wm xcb-util-image xcb-util-keysyms xcb-util-renderutil libxkbcommon-x11 mesa-libGL fontconfig
   (no sudo? ask the IT admin, or try:  QT_QPA_PLATFORM=xcb fabbridge)

What works on Linux: Poly Haven browse/download, Fab browsing and link lookup, the library, Houdini 21/22 import
(USD + MaterialX, HDRI), and the browser extension for Fab downloads in Chrome, Chromium, Edge and Firefox.

Browser extension (Fab downloads through your own signed-in browser)
   1. Register the native-messaging host (per user, no root):
         sh packaging/linux/install.sh --no-venv --no-desktop --browser chrome      (or: chromium, edge, firefox; repeat for several)
      This also prepares the extension folder under ~/.config/FabBridge/ (chrome-extension/ or firefox-extension/).
      The same buttons exist in FabBridge: Settings > Browser (Install / Repair / Test connection).
   2. Chrome / Chromium / Edge:  open chrome://extensions (edge://extensions), switch on Developer mode, "Load unpacked",
      choose ~/.config/FabBridge/chrome-extension.
   3. Firefox:  open about:debugging#/runtime/this-firefox, "Load Temporary Add-on...", choose
      ~/.config/FabBridge/firefox-extension/manifest.json. A temporary add-on disappears when Firefox closes. To keep it:
      Firefox ESR / Developer Edition / Nightly with xpinstall.signatures.required=false, then open
      ~/.config/FabBridge/fabbridge-firefox.xpi and approve Firefox's prompt. With Firefox closed, this script sets the
      preference for one profile (dry-run first; --list shows profiles; --remove undoes it):
         python3 packaging/linux/firefox_esr_profile.py --dry-run
         python3 packaging/linux/firefox_esr_profile.py
      Or sign the .xpi on addons.mozilla.org (self-distribution).
   Start the browser, then use Download in FabBridge. Settings > Browser shows when the extension is connected.
   Not covered: Snap and Flatpak browsers (they sandbox the NativeMessagingHosts folders).
   Remove:  sh packaging/linux/install.sh --uninstall --browser chrome --browser firefox

Your data: ~/.config/FabBridge (or $XDG_CONFIG_HOME) and ~/FabBridge/Library.
Uninstall: sh packaging/linux/install.sh --uninstall
