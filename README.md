# FabBridge

**A standalone asset browser for Houdini, in the spirit of Quixel Bridge.** Browse, download and import assets from
**Poly Haven** and **Fab** (including Quixel Megascans) into Houdini 20.5 / 21 / 22 Solaris as USD components with
MaterialX materials for Karma, or as SOP geometry. Windows 11 and Linux.

![FabBridge main window](documentation/images/main_1600x900.png)

## Features
- **Poly Haven**: models, materials (1K-8K) and HDRIs through the official API, with caching, attribution, resume, retry and checksum verification.
- **Fab and Quixel Megascans**: search and filter listings (publisher, format, sort), see the formats and qualities each asset really offers,
  and download several assets in parallel through your own signed-in Chrome. FabBridge never handles Epic credentials.
- **Fab Library**: a view of everything you already own on Fab.
- **Houdini integration**: shelf button, session picker, one-node imports (`fab_<name>`), automatic best-format choice
  (USD > FBX > Alembic > OBJ > glTF), FBX/OBJ scale correction (cm to m), HDRI dome lights, Solaris Asset Gallery.
- **Library**: SQLite plus per-asset metadata, collections, favourites, tags, missing-file detection; downloaded zips are removed after import.
- **Updates and portability**: update checks against GitHub Releases (checksum verified, with rollback) and portable settings export/import.
- **Installers**: Windows 11 (no admin rights, offline wheels, shortcuts, Houdini package) and Linux (`packaging/linux/install.sh`).

## Install

### Windows 11
1. Get the project (clone it or download a release) and double-click **`install.bat`**.
2. It needs Python 3.10+ (Houdini's own Python is used if none is installed), creates a local `.venv`, installs the dependencies,
   adds Desktop and Start menu shortcuts and installs the Houdini package for every Houdini 20.5 / 21 / 22 it finds.
   Houdini's real preferences folder is asked of Houdini itself, so redirected or network (UNC) home folders work.
3. Options: `install.ps1 -Houdini 22.0`, `-NoHoudini`, `-Dir D:\Apps\FabBridge`, `-Python <path>`. Remove with `uninstall.ps1`.
   Updating never touches your settings (`%APPDATA%\FabBridge`) or your library.

### Linux (Red Hat / Rocky / Ubuntu)
```
bash packaging/linux/install.sh
```
Browser integration also works on Linux (Chrome, Chromium, Edge and Firefox): `bash packaging/linux/install.sh --browser chrome` (repeatable), then load the extension; see [documentation/linux-install.md](documentation/linux-install.md). The shelf only appears if your `default.shelf` lists it; see the hand-off notes.

## Fab downloads through Chrome
Fab has no download API, so FabBridge uses **your own signed-in browser**:
`FabBridge app <-> native-messaging host <-> Chrome extension`.

1. FabBridge > Settings > **Browser Integration** > *Install Chrome Integration* (registers the host, copies the extension, opens `chrome://extensions`).
2. In Chrome switch on **Developer mode**, **Load unpacked** and choose the folder shown. The page shows *Connected* once the extension has said hello.
3. Sign in to Fab in Chrome as usual, select an asset in FabBridge and press **Download in Chrome**.

What it does and does not do:
- The extension presses Fab's own Download button and picks the format and quality you chose; Chrome downloads; FabBridge verifies, extracts and links the file.
- Free assets you do not own yet are added to your library **only after you confirm** in FabBridge, and only when the page, Fab's catalogue and the button all agree the asset is free.
- It never buys, adds to cart or pays. Paid, discounted, price-unknown and unavailable listings are refused.
- It runs in a background tab and never brings Chrome forward by itself. No passwords, cookies or tokens are read, sent or stored.
- Fab's Terms of Service restrict automated access. This design downloads one asset you chose, from your own library, through the page's own button; whether that suits you is your call (https://www.fab.com/legal).

## Using it
- **Discover** browses Poly Haven; Fab is queried when you search or paste a `fab.com/listings/...` link.
- Click a card for details, choose a format and quality and press **Download**; the same panel then offers **Import into Houdini**.
- Right-click a card for favourites, collections, the listing, reveal and import. **My Assets** has Downloaded, In Progress, Missing Files, Updates and Favourites.

## Houdini
```
python houdini/package/install_package.py --versions            # installed Houdini versions
python houdini/package/install_package.py --houdini 22.0        # install the package (or Settings > Houdini)
```
This writes `packages/fabbridge.json`, setting both `FABBRIDGE_HOUDINI` and `FABBRIDGE_APP`, into your Houdini preferences folder.
Nothing is copied into Houdini's install folder and other packages are untouched. Press the **FabBridge** shelf button to launch or
connect. The bridge is local only (127.0.0.1, HMAC authenticated).

## Data locations
Settings and database: `%APPDATA%\FabBridge` (Linux `~/.config/FabBridge`); cache `%LOCALAPPDATA%\FabBridge\Cache`;
library default `~\FabBridge\Library`; log `%APPDATA%\FabBridge\fabbridge.log`.

## Development
```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
set PYTHONPATH=src
.venv\Scripts\python -m fabbridge --demo         # synthetic library
set QT_QPA_PLATFORM=offscreen
.venv\Scripts\python -m unittest discover -s tests
"<Houdini>\bin\hython.exe" tests\hython\test_in_houdini.py
```
Layout: `src/fabbridge` (application, backend, providers, native host), `chrome-extension`, `houdini` (package, shelf, importer),
`packaging`, `tools/make_release.py`, `documentation`. The roadmap is in `documentation/product-plan.md`; publishing releases is in
`documentation/releasing.md`.

## Status
Verified against real services: Poly Haven downloads, Fab listings and downloads through Chrome, the Fab owned-library endpoint and Houdini 22
imports. Windows 11 is the primary platform; the Linux (Red Hat 9) install, browser handshake (Chrome 150, Firefox 140 ESR) and Megaplants USD import were verified on a real machine; the real fab.com download flow on Linux is not.

## More documentation
- [Linux install and browser setup (Chrome, Chromium, Edge, Firefox)](documentation/linux-install.md) and the [Red Hat hand-off notes](documentation/linux-handoff.md)
- [Product plan](documentation/product-plan.md), [releasing](documentation/releasing.md)
