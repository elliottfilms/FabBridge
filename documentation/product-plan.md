# FabBridge – audit and milestone plan (2026-12-03)

Written before changing anything for the "master evolution" brief. "Verified" means exercised for real (real Fab/Chrome, real
Houdini 22 / hython); "tested" means automated tests only; "not started" means no code.

## 1. What exists (audit)

| Area | State | Evidence |
|---|---|---|
| Desktop framework | PySide6 (Qt 6.8.3), Python 3.10+; `src/fabbridge/{application,backend,database,native_host}` | code |
| Providers | `AssetProvider` interface; Poly Haven (official API) and Fab (public listing endpoints) are independent classes | code, tests |
| Fab download | Chrome MV3 extension + native-messaging host; reads the real download panel (format x quality x filename x size), user picks, exactly that file downloads, several assets in parallel | verified on the user's real Chrome/Fab (Beach Rock, Tundra Rocky Ground); parallel path tested against a mock page in Edge |
| Fab owned library | extension reads fab.com library list (851 assets on the dev account), cached in `fab_library.json`, "Fab Library" view | endpoint verified live; app-side sync **not yet verified** (waiting for a real run) |
| Quality selection | Per-asset format + quality combos in the info panel; options read dynamically from Fab's panel; filename/size/availability shown; Houdini-aware defaults (`fab_meta.default_option`) | verified live |
| Default quality preference, "remember my choice", per-asset override | **not implemented** (only Poly Haven resolution has a default) | |
| Format choice | USD > FBX > Alembic > OBJ > glTF ranking; Unreal/ZBrush/Additional excluded for Houdini | code, tests |
| Houdini import | Targets: Solaris component (USD + MaterialX), Solaris geometry, `/obj` geometry, HDRI dome. Version 21 and 22 verified in hython. Import scale 0.01 for FBX/OBJ added 2026-12-02 | hython tests |
| SOP-context import container | **not implemented** (obj and stage only) | |
| FX import (collision proxy etc.) | **not implemented** | |
| Textures | roles base colour, roughness, metallic, normal, displacement, opacity, emissive, packed ORM; AO/specular reported as unused; **no subsurface/translucency role**; unknown maps listed as "role not recognised" | code |
| Quixel foliage textures | reported broken by the user; **not yet reproduced** – needs a real downloaded foliage asset | open |
| Quixel collections (several assets in one listing) | reported importing one object; **not reproduced** – needs a real collection | open |
| Library | SQLite + per-asset `asset.json`; verify/missing/recover exist; delete keeps or removes files | tests |
| Relink, change library location, duplicates, metadata backup | partly (missing-files view); relocation UI/backup **not implemented** | |
| App updates | **none** | |
| Settings export/import, portable data | **none** | |
| Chrome integration on Linux | **not available** (registry based). Linux path = download in a browser + "Add zip" / folder watcher | |
| Installers | Windows: new `install.ps1`/`install.bat` (offline wheels); Linux: `packaging/linux/install.sh` | install tested (Windows venv), Linux dry-run only |
| UI | Three-region layout, design system, compact download manager, dark title bar | screenshot-reviewed offscreen |

Known technical debt: `main_window.py` is 1.7k lines and orchestrates too much (downloads, Fab library, views); the Chrome
extension keeps its state in `chrome.storage.session` behind a serial queue (fixed a lost-update bug on 2026-12-02).

## 2. Milestones

* **M1 Stability, architecture, updates** – release manifest + update manager (check, platform pick, verify, stage, apply, rollback),
  portable settings export/import (stable ids, no absolute paths), library-path portability. Verify the Fab Library sync for real.
* **M2 Download & library** – default quality preference + remembered choice, quality selector in the download flow, collection-aware
  listing (needs a real collection sample), library verify/relocate/relink/duplicates/backup.
* **M3 Houdini import** – SOP-context container, consistent destination chooser, foliage textures (reproduce with a real asset first),
  subsurface/AO handling, UDIM and portable texture paths.
* **M4 FX** – collision proxies (convex hull, VDB SDF, poly-reduce), presets, packed/low-res variants.
* **M5 UI polish** – collection overview, import dialog, settings consistency.
* **M6 Validation** – home Windows, university Windows, university Linux; updates and settings round trip across them.

Each milestone ends with: implemented / files / tested / passed / failed / incomplete.
