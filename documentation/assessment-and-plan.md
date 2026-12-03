# Assessment, Epic/Fab report and plan (Stage 1)

## 1. Current architecture (inspected, not assumed)

| Layer | What exists | State |
|---|---|---|
| `backend/asset_manager` | Library (per-asset folder + `asset.json`, SQLite index, duplicate/missing detection, crash recovery), texture-role classifier | solid, tested |
| `backend/ingest` | download-folder watcher, zip extraction (zip-slip safe), Fab Launcher socket receiver (payload schema still unverified) | solid, tested |
| `backend/fab_connector` | unofficial **public** Fab search + listing client (no login) | works live; fragile by nature |
| `backend/houdini_bridge` + `houdini/` | authenticated local socket protocol, multi-session, USD component builder, MaterialX/Karma emitter, Asset Gallery, launcher | tested in Houdini 21 + 22, incl. Karma CPU/XPU renders |
| `application/` | PySide6 window (3 panes), Discover page, detail panel, activity queue, options dialog | functional but a **utility-grade UI**: small fixed cards, one flat sidebar, no provider concept, no real download manager, no settings, no account section |

**Limitations to fix:** providers are not an abstraction (Fab is hard-wired into Discover); no HTTP downloader at all (acquisition is manual by design for Fab); card/thumbnail size fixed; no list view; no settings UI; status text is technical; no diagnostics window.

**Kept as is:** library format, Houdini bridge, component/MaterialX/gallery code, tests. The redesign changes presentation and adds providers; it does not replace these.

## 2. Epic / Fab: what is and is not possible (research, with confidence)

| Question | Finding | Source / confidence |
|---|---|---|
| Official Fab API for third parties | **None documented.** Fab docs list the website, Fab-in-Launcher, UE/UEFN integrations and publisher/buyer guides only. | read; high confidence it is undocumented (cannot prove none exists) |
| Official Fab export hook | Launcher "Custom (socket port)" / "Custom (disk location)" export targets send asset metadata/files to a local port or folder. Windows/Mac only. | read; **payload format still unverified** |
| Epic OAuth for third parties | Epic Account Services offers OAuth2 sign-in, but needs a client registered in the Epic Developer Portal, and its scopes (identity/basic profile, friends, presence) are **not documented to include Fab library or purchases**. | the Epic auth doc pages returned **empty** to my fetcher, so endpoint/scope/PKCE details are **UNVERIFIED**; no source I read grants Fab access |
| fab-downloader (Fobal) | Python, GPL-3.0, uses "the launcher's private endpoints" via a pasted authorization code (Windows DPAPI session file). Self-described as unofficial, may break, user responsible for Epic's terms. | README read; endpoint list (docs/how-it-works.md) not read |
| Safest approach | (1) **Handoff**: open the Fab listing, user acquires/downloads in the official UI, FabBridge detects files and links them to the listing. (2) Optional **Epic sign-in for identity only**, via a client the user registers themselves, with tokens in Windows Credential Manager. (3) Direct library/download access via private launcher endpoints is **not built**: fragile, GPL-3.0 code, ToS-sensitive. | recommendation |

## 3. Poly Haven (verified against the live API and its OpenAPI spec)

Keyless v1 endpoints: `/types`, `/assets?type=`, `/info/{id}`, `/files/{id}`, `/categories/{type}`, `/search`.
Files tree: maps by resolution then format (jpg/png/exr), containers `blend/gltf/fbx/usd/mtlx` with `include` dependency maps, HDRIs `hdri -> res -> hdr|exr`; every file has `url`, `md5`, `size`.
Rules: unique User-Agent required; a visible "Powered by Poly Haven" credit is required when showing its content through the API; assets are CC0; no scraping of the website; API may change without notice (so: tolerant parsing, local cache).

## 4. Plan and status

1. Restore a consistent state, finish Phase 6 leftovers: **done** (129 tests, stable).
2. Provider architecture + normalised model, Poly Haven provider: next.
3. Download manager (queue, pause/resume via HTTP Range, retry, speed/ETA, md5 verify).
4. UI redesign (toolbar, grouped sidebar, large responsive grid, adaptive detail panel, bottom downloads, account, settings, diagnostics).
5. Epic account connection (identity-only OAuth, Credential Manager) + Fab handoff states.
6. Houdini: Poly Haven model / material / HDRI (dome light) import, Karma verification.
7. Test, polish, report.

Anything not finished at the end of a working session is listed in the README status table as **not built**.
