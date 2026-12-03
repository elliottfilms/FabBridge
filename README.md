# FabBridge

A standalone asset browser in the style of Quixel Bridge, with a Houdini 21/22 Solaris integration (USD components,
MaterialX for Karma, HDRI dome lights). Providers: **Poly Haven** (full browse + download) and **Fab** (discovery +
hand-off, because Fab has no download API).

## Status
| Area | State |
|---|---|
| Interface: sidebar (Discover / My Assets / Collections / Categories / Providers), toolbar search + provider/category/sort filters, grid / compact / list views with a thumbnail-size slider, adaptive info panel, collapsible download manager, segmented status bar, separate diagnostics window | Built, screenshot-reviewed on Windows, covered by UI tests |
| **Poly Haven** provider (official API): models, materials (1K–8K), HDRIs (EXR/HDR); caching, attribution, real downloads with resume / retry / verification | Built; verified live (real downloads of a material, an HDRI and a model, including through the UI) |
| Download manager: parallel queue, pause / resume / cancel / retry, speed and ETA, md5 + size verification, disk-space check, host allow-list | Built, tested on real sockets |
| Provider architecture (`AssetProvider`, `FabProvider`, `PolyHavenProvider`), provider-prefixed ids, provider-independent SQLite library | Built |
| **Fab**: public listing search / link lookup, preview, metadata, hand-off (open listing → download folder watcher → link to listing) | Built. Unofficial public endpoints; no login; **no Fab downloads** (not possible, see `documentation/epic-account-report.md`) |
| **Epic Games sign-in** (OAuth 2.0 + PKCE in your browser, tokens in Windows Credential Manager) | Built and tested against a local fake server. Epic requires the *app* to be registered once in the Developer Portal (one client for FabBridge, set in `backend/auth/epic.py` `BUILTIN_CLIENT_ID`); until then the dialog says sign-in is not enabled and nothing pretends. Epic account / Fab access / Fab library / Fab downloads are shown as separate capabilities; only the first can ever be verified |
| Houdini: authenticated local socket, session picker, import queue, retry; USD component import with MaterialX, texture-role detection, colour management; HDRI → dome light; Solaris Asset Gallery | Built; tested in Houdini 21.0.596 and 22.0.466 with Karma CPU/XPU renders |
| Settings dialog (General, Library, Providers, Downloads, Houdini, Colour Management) | Built; every control is real and persisted |
| Real **Fab** asset end-to-end | Not done: needs a Fab download from your own account. Real Poly Haven assets were used instead |

## Workflow (current behaviour)
* **Houdini shelf → FabBridge**: checks whether the app is running (published `bridge.json` + live process + handshake greeting),
  raises its window if so, otherwise launches it detached; this Houdini session connects by itself (keeps retrying until the
  app is up, follows the app to a new port after a restart) and is marked as the active session. No Connect button needed.
  The bridge port is not fixed: the app takes the next free one and publishes it in `%APPDATA%\FabBridgeridge.json`.
* **Download → Import in one place**: pick a size, press Download; the card shows `queued → downloading → processing →
  downloaded` and the same info panel offers *Import into Houdini* the moment it lands (no trip to My Library). Optional
  *Import into Houdini when the download finishes* (checkbox next to Download, also in Settings) is off by default.
  Card states: available, queued, downloading, processing, failed, downloaded (ready to import), importing, imported,
  import failed, missing local files.
* **Best format for Houdini, automatically**: USD > FBX > Alembic > OBJ > glTF/GLB. `.blend`, `.uasset` and other
  application project formats are never chosen or treated as geometry; if nothing usable is offered, nothing is downloaded
  silently and the panel says why. *Choose the format myself* shows every format. The panel states what was selected and why.
* **Fab / Quixel Megascans**: Providers → *Quixel Megascans* uses Fab's own `sellers=<sellerId>` filter (id observed on live
  listings), not a text search; *Other publishers* excludes it; *More from this publisher* filters any publisher. Format
  filter (Houdini-ready, FBX, USD, glTF, textures) and sort (relevance, recently added, alphabetical) are sent to Fab where
  Fab supports them. Every Fab listing shows Houdini relevance derived from its format codes: ready / texture set / not
  importable (e.g. Unreal-only) / unknown. Fab itself still cannot be downloaded from (see the Epic report).
* **Imports are one node**: SOP geometry = one `fab_<name>` Geometry object; Solaris geometry and USD components = one
  `fab_<name>` LOP subnet with everything inside; importing the same asset again replaces that node (add the option
  `duplicate` for a second copy). Every import is confirmed by Houdini, preflight-checked, and recorded (request id, files,
  format, session, mode, stages, error) in Diagnostics → recent imports and `%APPDATA%\FabBridge\imports.jsonl`.

## Why the Import button was unreliable (found in the real log, fixed, tested)
1. **UI crash before sending** for assets with environment maps (`TypeError` in the info panel, dozens in `fabbridge.log`):
   the import status refresh ran first and aborted the click. Fixed; a display error can no longer stop an import.
2. **Session dropped mid-import**: the heartbeat was sent from the same thread that waited for Houdini's main thread, so an
   import longer than 30 s made the app declare Houdini dead and fail a job that then finished. Heartbeats now have their
   own thread and an import in flight gets a 15-minute leash.
3. Stale session / half-written token / busy port: the port is now dynamic and published, the token is written atomically,
   a vanished session is reported before sending.

## Launch (Windows 11)
* Double-click the **FabBridge** shortcut (Desktop / Start menu) or run `FabBridge.pyw` with the venv's `pythonw.exe`.
  It is windowless; logs go to `%APPDATA%\FabBridge\fabbridge.log` (also reachable from the Diagnostics button).
  Launching it again brings the running window to the front.
* From Houdini 21/22: the **FabBridge** shelf has *FabBridge* (launch), *Connect* and *Disconnect*.

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
set PYTHONPATH=src
.venv\Scripts\python -m fabbridge --demo        synthetic library (no setup)
.venv\Scripts\python -m fabbridge               your real library
```

## Fab downloads through Chrome (extension + native host)
Fab has no download API, so FabBridge uses **your own signed-in browser**: three parts.
`FabBridge app  <->  native-messaging host (src/fabbridge/native_host)  <->  Chrome extension (chrome-extension/)`.
FabBridge never asks for or stores your Epic password, cookies or tokens: Chrome does the download in your session; the
extension only reports listing facts, progress and the finished file's path (no URLs with tokens, no page contents).

**Set up once (Windows 11, Chrome is the default browser):**
1. FabBridge > Settings > **Browser Integration** > *Install Chrome Integration*. It finds Chrome, registers the native-messaging host
   for Chrome only (Edge is optional and untouched unless chosen), verifies every link (registry value, manifest, allowed extension id,
   launcher, python + host.py), copies the extension to `%APPDATA%\FabBridge\chrome-extension`, puts that path on the clipboard and opens
   `chrome://extensions`. No admin rights.
2. Chrome does not let any program add an extension without you: switch on **Developer mode**, **Load unpacked**, choose that folder.
   The page shows **Connected** only once the extension has said hello to FabBridge; until then nothing is claimed as verified.
   The extension id is fixed by the key in its manifest (`glhpfimgogebmdfebmgpjljjnhoepppn`); the host accepts only that id.
   Controls: Connect (starts Chrome without a window), Test Connection (round trip + Fab login check in an inactive tab),
   Repair (rewrite files, re-register, fresh extension copy), Disconnect (unregister the host). Fab requests go only to the selected browser;
   there is no silent fall-back to Edge.
3. Sign in to Fab in Chrome as usual.

**Use:** select a Quixel Megascans asset in FabBridge, press **Download in Chrome**. FabBridge opens the listing in Chrome; the extension
reports what the page offers; FabBridge picks the best Houdini format (USD > FBX > Alembic > OBJ > USDZ > glTF; texture set for
materials; never Blender/Unreal/ZBrush) and the extension presses Fab's own Download button and chooses that format in Fab's
own dialog; Chrome downloads; the extension reports the finished path; FabBridge verifies it (exists, not empty, zip intact),
extracts and registers it, links it to the Fab listing, and the same panel offers **Import into Houdini**.

**Free assets you do not own yet:** FabBridge asks first ("This free asset isn't in your Fab library. Would you like to add it?"). Only on
your yes does the extension press Fab's own *Add to My Library*, and only when three things agree: the page shows the exact word
"Free" with no discount markers and no buy button, Fab's own catalogue lists price 0 and not discounted, and the button reads
exactly "Add to (My) Library". It then waits for Fab to show the asset as added (a license question is left to you: the Fab tab
comes forward), and carries on with the download. Assets already in your library are never asked about.

**Never:** Buy, purchase, checkout, add to cart, pay, or a price tier. Paid, discounted ("free" next to a discount), price-unknown and
unavailable listings are refused with "Paid asset — purchase not supported by FabBridge" (or the reason) and nothing is pressed.
Also: one asset at a time (15 s gap between starts), only listings you asked for, nothing whose formats are Unreal/Blender-only.
Everything runs in a background tab and **nothing ever brings Chrome forward by itself**: when you are genuinely needed (sign-in, a license
choice, Chrome's own "allow downloads" prompt, an unrecognised dialog) the extension only reports it, FabBridge explains what is needed in its
download manager, and the row's **Show in Chrome** button is the only thing that activates the tab. If the extension is not connected, FabBridge
starts Chrome *without a window* (`--no-startup-window`) and sends the request when the extension connects (it reconnects at least every 30 s); it
never opens a visible Chrome window on its own. (Chrome's own "Turn off extensions in developer mode" bubble, shown for unpacked extensions
when Chrome starts, takes focus by itself; that is Chrome's, not FabBridge's, and goes away with a packed/store-installed extension.) **Choose downloaded file…** always works as a fallback. The extension's toolbar
popup has **Inspect this Fab page**: it reads the page and shows the state FabBridge would see (state, price, buttons, formats), clicking nothing.

**Fab's terms:** Fab's Terms of Service restrict automated access to the service ("scraping"). This design avoids data extraction and
bulk access: one asset you chose, from your own library, downloaded by your own browser through the page's own button. Whether
that is acceptable under the terms is your call; the terms are at https://www.fab.com/legal. Fab can change its page at any
time: everything that depends on its markup is in `chrome-extension/fabpage.js` (role/aria/text based, with a manual fallback).

**Verified here:** unit tests (state machine, format choice, host framing, security filters); a real browser test
(`tests/test_chrome_e2e.py`: Edge, which still allows unattended extension loading, + the real extension + the real native host +
the real app logic against a local page that mimics Fab's listing layout) including the "not in your library" and "Unreal-only"
cases; and a real Houdini 21 import of the file that arrived that way (`tests/hython/test_library_import.py`). **Not verified:** the
signed-in fab.com page itself (its markup behind login was not visible to me) and loading the extension into branded Chrome,
which refuses unattended loading; see the checklist you can run in minutes: install, load unpacked, press Download in Chrome on a
Megascans asset, and read Settings > Diagnostics / the extension popup if a step stalls.

## Using it
* **Discover** browses Poly Haven; type to search names, tags, publishers and descriptions. Fab is queried only when you
  search (or paste a `fab.com/listings/…` link), because its public search is unofficial.
* Click a card: the info panel shows what is actually known (type-specific fields only). Pick a **resolution/format** from the
  real list the provider returns and press **Download**. Progress, speed and ETA are in the bottom panel; finished assets
  land in `Library/PolyHaven/<Materials|Models|HDRIs>/<name>/source/<size>/` and the card turns *Downloaded*.
  Downloading another size merges into the same asset.
* Right-click a card: favourite, add to collection, download, open source listing, reveal in library, import to Houdini.
  Double-click a downloaded asset to import it into the selected Houdini session.
* **My Assets**: Downloaded, In Progress, Missing Files, Updates (a larger size than any you downloaded is available),
  Favourites. **Collections** can be created, renamed and deleted from the sidebar; an asset can be in several.
* Fab: **Open on Fab**, download/export there, FabBridge sees the file in the watched folder and offers to import and link it.
  *Discovered → Owned (your own note) → Downloaded → Imported → In Houdini*.

## Connect Houdini
```
python houdini/package/install_package.py --list
python houdini/package/install_package.py --houdini 21.0        (or Settings → Houdini)
```
Installs `packages/fabbridge.json` and the shelf into your Houdini preferences folder; nothing is copied into the Houdini install and
other packages are untouched. Then press **Connect** on the FabBridge shelf; pick the session in the info panel and
**Import into Houdini**. Models become USD components (variants for LOD and materials), materials become MaterialX
`mtlx` networks, HDRIs become a dome light (exposure / rotation / intensity). Protocol: TCP 127.0.0.1:13292, HMAC-authenticated.

## Windows notes
* Data: `%APPDATA%\FabBridge` (settings, database, token), cache `%LOCALAPPDATA%\FabBridge\Cache`, library default `~\FabBridge\Library`.
* Epic tokens: Windows Credential Manager, entry `FabBridge/EpicGames` (Control Panel → Credential Manager → Windows Credentials).
* Packaging: `pyproject.toml` defines the `fabbridge` GUI entry point; a PyInstaller build was not made (not requested/approved yet).

## Test
```
set QT_QPA_PLATFORM=offscreen
.venv\Scripts\python -m unittest discover -s tests                         normal suite (~225 tests, stdlib + PySide6)
set FABBRIDGE_LIVE=1 && .venv\Scripts\python -m unittest tests.test_live_polyhaven    optional live Poly Haven checks
"<Houdini>\bin\hython.exe" tests\hython\test_in_houdini.py                 importer + full round trip inside Houdini
```
UI tests use a fake provider backed by a local HTTP server, so the whole real chain (search → variants → download →
verification → library → card state) runs without the network.

## Settings file
`%APPDATA%\FabBridge\settings.json`: `library_dir`, `watch_dir`, ports (`launcher_port` 13291, `houdini_port` 13292),
`view_mode`, `thumb_size`, `max_downloads`, `default_resolution`, `epic_client_id`, `import_defaults`.
