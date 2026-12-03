# FabBridge Phase 1: Feasibility and Architecture

Status: research only. No application code yet. Every claim is tagged **[verified]** (read from a source this session), **[reported]** (second-hand, e.g. from library source read via docs.rs), or **[unverified]**.

## 1. Findings

### 1.1 Reference repositories and licences

| Repo | Licence | Consequence |
|---|---|---|
| bdvoid/Quixel_H21 | **No licence file** [verified: LICENSE 404 on main and master; none in README]. It is a modification of Quixel's Houdini plugin v4.6. | Default copyright applies. **Do not copy its code.** Study the architecture and reimplement from scratch. Ask the author for a licence if reuse is wanted. |
| Quixel/MegascansPlugin | **Unknown.** The URL returned 404 [verified]. | Treat as unusable until a real URL and licence are found. |
| egs-api-rs (Rust crate, github.com/AchetaGames/egs-api-rs) | MIT [reported, docs.rs page] | Usable as reference or backend. It is Rust, so a Python app would need bindings or a subprocess. |

### 1.2 What Quixel_H21 does (architecture only) [verified from source reads]
- Listener: QThread, TCP on `localhost:13290`, retries on address-in-use, so only one Houdini owns the port. This is the "first session owns it" problem you want to avoid.
- Framing: none. It reads until the client closes, then `decode("ascii")`, which fails on non-ASCII asset names. FabBridge should use length-prefixed UTF-8 JSON.
- Payload: a list of asset dicts with `type`, `meshList`, `lodList`, `activeLOD`, `tags`, `categories`.
- A second file-queue bridge (`inbox/*.json` and `outbox/<id>.json`) is described in its README; its handler code was not found [unverified].
- USD: builds LOP nodes (componentgeometry, componentmaterial, componentoutput, and others). The **USD path imports only the active LOD**; the lodList loop is in the non-USD path only, and `createVariants` is a stub. The README claims for USD LOD variants, material variants and MaterialX are **not supported by the code read**. MaterialX and RAT/EXR conversion were in files I did not read [unverified].
- Conclusion: it is a useful sketch, not a finished reference. LOD variants, material variants and the ACEScg handling will be new work.
- It sends analytics (MSAnalytics) on non-macOS [data sent unverified]. FabBridge must not do this.

### 1.3 Fab access: there is no public API [verified for docs, reported for endpoints]
Epic's Fab docs describe only the Launcher workflow. Fab in Launcher is **Windows and Mac only** [verified]. The docs say nothing about scripting or automating downloads. They say Launcher use falls under the Epic Terms of Service [verified].

Unofficial endpoints (from the egs-api source) [reported, not documented by Epic, may change without notice]:
- Public, no auth: `GET fab.com/i/listings/search`, `/i/listings/{uid}`, `/i/listings/{uid}/asset-formats/unreal-engine`, prices, reviews, taxonomy (licences, format groups, tags).
- Needs auth or a Fab session: `GET /i/library/entitlements/search` (the user's library, with filters for listing_types, asset_formats and so on), `/i/listings/{uid}/asset-formats`, `/i/listings/{uid}/ownership`, `/p/egl/listings/{id}/asset-formats/{fmt}/files/{file}/download-info`, `POST /i/listings/{uid}/add-to-library`.
- `POST /e/artifacts/{id}/manifest` and `GET /e/accounts/{acct}/ue/library` are Unreal-Engine-asset paths and are not relevant to FBX/USD/glTF downloads.
- **Not verified:** exact auth headers and cookies, response schemas, how the account id is obtained, how download-info maps to an actual file or CDN URL, and whether the download-info endpoint serves non-Unreal formats the way the Launcher does.
- The community "fab-downloader" project was not found (forum link 404) [unverified].

### 1.4 Authentication
- The egs-api approach uses the **Epic Launcher's own OAuth client ID** and a copy-paste `authorizationCode` flow [reported]. That is impersonating Epic's first-party client. It may breach the Terms of Service and may be revoked. **I recommend FabBridge not ship this by default.**
- No official third-party OAuth for Fab buyers was found.
- Legitimate options, in order of preference below.

## 2. Acquisition options, ranked

| # | Option | Official? | Linux? | Gives you | Risk |
|---|---|---|---|---|---|
| A | **Launcher "Custom (socket port)" export target**: the Launcher posts asset metadata and file paths as JSON to a local TCP port you choose (1024 to 65536) [verified from docs]. FabBridge listens on that port and ingests. | **Yes, documented** | **No** (Windows/Mac only) | Real downloaded files, with user's own login, no credential handling | Payload schema must be captured from a real export [unverified]. Needs a Windows or Mac machine. |
| B | **Launcher "Custom (disk location)" export** plus a folder watcher. | Yes, documented | No | Same files, simpler | Less metadata |
| C | **Browser-assisted:** user downloads from fab.com in their own browser (any OS), FabBridge watches the download folder and the user pastes or drags the listing URL. Public listing endpoints fill in metadata and previews. | Uses only the public website and public JSON | **Yes** | Linux works. Metadata and previews need no login | Manual download click per asset; public JSON endpoints still undocumented |
| D | **Direct authenticated download via unofficial endpoints** (egs-api style) as an optional, off-by-default backend plugin. | **No** | Yes | Full automation: library listing, one-click download | ToS risk, breakage, token handling. Needs your explicit decision |

Public search and listing metadata (browse and preview inside FabBridge) fall under C's metadata source. That part is low-risk and plausible to build first.

## 3. Conflict in the brief to resolve
The header says primary OS is **Windows 11, Linux later**; section 12 says **Linux first**. Option A only works on Windows/Mac, option C works everywhere. Decision needed on where development and testing happen (this machine is Windows 11).

## 4. Proposed architecture (unchanged from your layout, with these decisions)
- Python 3.11 plus PySide6 for the app. Houdini side uses Houdini's own bundled Python and PySide6 and only the standard library for sockets, so the two sides share no install.
- **Acquisition behind an interface** (`AcquisitionSource`): `LauncherSocketSource` (A), `FolderWatchSource` (B/C), `UnofficialFabSource` (D, optional plugin). The catalogue, library and Houdini code never depend on which one is in use.
- **Protocol FabBridge to Houdini:** TCP on 127.0.0.1, configurable port, 4-byte length prefix plus UTF-8 JSON. Houdini sessions **connect out to** FabBridge (so no port ownership fight), register with `{session_id, hip_path, houdini_version, pid}`, send heartbeats, and the user picks the target session. Reconnect with backoff.
- SQLite for the index; one `asset.json` per asset directory as the portable source of truth; originals never modified (converted textures go to a sibling `converted/` directory).
- Houdini package: `fabbridge.json` package file, shelf tool, Python Panel, LOP builders in `usd/`, a renderer-neutral material description in `materialx/` with a Karma emitter first.
- Texture classification: filename tokens to semantic role to colour space (colour roles: sRGB-in, data roles: raw). ACEScg handled by the OCIO config at render time, not by baking.

## 5. Open risks
1. Fab endpoints and Launcher payloads are unofficial or undocumented and may change.
2. Option D carries terms-of-service risk.
3. Fab assets vary widely; many listings are Unreal-only and have no FBX/USD/glTF.
4. USD LOD and material variants need original implementation.
5. Karma XPU and OCIO behaviour (ACES 2.x) must be tested in Houdini; none of this has been run.

## 6. Proposed next step (Phase 2)
Build the PySide6 shell, SQLite schema, library indexer and Houdini socket protocol with a test harness, plus a real end-to-end capture of one Launcher export payload (option A) or one manually downloaded asset (option C).
