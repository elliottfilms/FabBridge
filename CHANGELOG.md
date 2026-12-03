# Changelog

## 0.2.4

Each item is one commit. "Test by hand" lists what to click in a real Houdini; the automated tests are named too.

### Issue 2: Quixel library showed "no assets"
- The Quixel/Megascans section filters on the seller and publisher as well as the provider, shows counts next to every sidebar
  section, and has **Rescan library** (re-checks that downloaded files still exist and re-reads the library).
- Test by hand: open *My Assets > Quixel* with downloaded Megascans in the library: they are listed and the count matches;
  move one asset's folder away, press *Rescan library*, it moves to *Missing Files*; move it back, rescan, it returns.
- Automated: `tests/test_ui.py` `QuixelLibraryView`.

### Issue 6: assets with the same name collided
- Every import is keyed by the asset id: node `fab_<name>_<id>`, USD prim `/assets/<safe_name>_<id>`, unique node names,
  and the display name is stored only as the attribute `quixel:displayName`. Importing the same asset a second time makes a new instance.
- Test by hand: import two different assets that share a name (e.g. two "Rock"), then import one of them again: three separate
  nodes, no prim is overwritten.
- Automated: `tests/hython/test_names.py`.

### Issue 5: Import button came back wrongly / never after deleting in Solaris
- The Houdini side keeps `{asset id: node paths}` and attaches a *BeingDeleted* callback to exactly those nodes (no polling),
  rescans only the children of /stage and /obj on hip load/clear/merge, and tells the app. The Import button returns when the
  asset has no nodes left (and no other connected Houdini has it). Setting: *Track scene state* (on by default).
- Test by hand: import an asset, delete its node in Solaris: the button becomes *Import* within a moment; undo the delete
  (Ctrl+Z) and import again; open a different hip file: all assets go back to *Import*.
- Automated: `tests/hython/test_scene_state.py`, `tests/test_ui.py` `ImportButtonFollowsTheScene`.

### Issue 1: one quality dialog for a batch of downloads
- Right-click > *Download N selected* asks for quality once (with a per-asset override), picks the nearest lower quality when an
  asset lacks it (flagged in the summary), reuses the choice next time, and ends with a downloaded / skipped / failed summary.
  Fab assets pick their option through the extension without extra prompts.
- Test by hand: select 3-4 assets from different providers, *Download N selected*, choose 2K; one asset that only offers 4K+ must
  say so in the summary; cancel the batch mid-way and check that unfinished assets are reported as cancelled.
- Automated: `tests/test_batch.py`, `tests/test_browser_downloads.py`, `tests/test_ui.py` `BatchDownloadFlow`.

### Issue 3: multi-select import in one undo step
- Right-click > *Import selected (N) into Houdini* sends ONE request. Houdini imports every asset inside a single
  `hou.undos.group("Import Quixel assets")`, so one Ctrl+Z removes the batch; the new Solaris nodes are laid out in a row and,
  by default, connected to one Merge LOP (`quixel_assets`, display/render flags set). Setting: *Merge batch imports*.
  A failing asset is reported on its own and does not stop the others; assets that are not downloaded are skipped and listed.
- Test by hand: select 3 downloaded assets, *Import selected*: one Merge LOP with 3 inputs; Ctrl+Z once removes all of them;
  include one undownloaded asset: it is listed as skipped; turn off *Merge batch imports*, import again: no Merge LOP.
- Automated: `tests/hython/test_batch.py`, `tests/test_bridge.py` (batch messages), `tests/test_ui.py` `HoudiniWiringTests`.
- Not done: queueing undownloaded assets to download-then-import automatically (they are skipped with a message instead).

### Issue 4: Megaplants USD renders flat (diagnostic only so far)
- New `fabbridge_houdini/usd/diagnose.py` reports the default prim, whether every Material is inside it, every `material:binding`
  (all-purpose, `full`, `preview`) and whether its target exists, every texture's authored path / resolved path / exists (UDIM
  tiles looked up on disk), the surface shader type, and opacity / translucency inputs, then lists the problems it infers.
- Right-click > **Validate asset** runs it in the connected Houdini and shows the report; a USD-reference import now runs it
  too and adds "Check found N problem(s) ..." to the import message and the log. From a shell:
  `hython -m fabbridge_houdini.usd.diagnose <file.usd>` (with `houdini/scripts/python` on `PYTHONPATH`).
- Test by hand: import a Megaplant, then right-click it > Validate asset; send the report (Details button) so the fix can be
  chosen from real findings.
- Automated: `tests/hython/test_diagnose.py`, `tests/test_bridge.py` (validate round trip).
- NOT fixed yet: no Megaplant with textures was available on the development PC, so the actual cause of the flat colour is
  unconfirmed and no speculative repair (re-rooting materials, rebuilding MaterialX from textures, opacity/translucency) was shipped.
  Only a real report tells which of those applies.

## 0.2.5 (Part 3: quality of life, first batch)
Each feature is one commit; "Test by hand" says how to check it.

### Fuzzy search
- Search matches name, tags, category, publisher, description and the asset id; every typed word must match; typos are tolerated
  ("grnite" finds granite); name hits rank above description hits. Debounced as-you-type filtering already existed.
- Test by hand: in My Assets type `grnite`, then an asset id, then a tag: matching assets appear, best match first.
- Automated: `tests/test_search.py`.

### Units and scale
- Verified in Houdini 22: neither the File SOP nor the Reference LOP converts a USD's `metersPerUnit`, so a centimetre asset came in
  100x too big. Imports now read the file's `metersPerUnit` (USD) or assume centimetres (FBX/OBJ) and scale to the scene's unit with a
  Transform LOP (`unit_scale`) or the SOP scale. New setting **Scene units** (default metres); an explicit *import scale* in Import
  options still wins for FBX/OBJ.
- Test by hand: import a Megaplant/Quixel USD: a 2 m tree is about 2 m tall in a metre scene; set Scene units to centimetres in
  Settings and import again: no scaling is applied and the message does not say "scaled".
- Automated: `tests/hython/test_units.py`.

### Colour management (OCIO)
- New `fabbridge_houdini/ocio.py`: the three logical spaces (colour maps = sRGB texture, data maps = Raw, linear EXR/HDR colour) are resolved
  to names the active `$OCIO` config really has (names and aliases, case-insensitive), so ACES 1.x, the studio config and Houdini's own
  ACES 2.0 configs all work. Settings has a mapping table (three fields) that overrides this; if the config has no match the logical name is
  used and a warning is logged. If `$OCIO` is not set the import message says so (Houdini's built-in names are used then, as before).
  Colour maps stay `srgb_texture`-class and data maps stay raw, so roughness/normal/AO/displacement/opacity/metalness are never transformed.
- Verified against Houdini 22's shipped `cg-config` and `houdini-config` (ACES 2.0): all three resolve.
- Test by hand: set `OCIO` to your studio ACES config, import a Quixel asset with textures, open the Material Library: base colour images use
  your sRGB-texture name and roughness/normal use your raw name; unset `OCIO` and import again: the message warns about `$OCIO`.
- Automated: `tests/test_ocio.py`.

### Shortcuts and right-click copy actions
- Right-click: **Copy asset ID**, **Copy USD path** (the component Houdini wrote, else the asset's own USD), **Open folder** (was "Reveal in library").
  Keyboard: Enter = import/open (already), **Ctrl+D** = download the current asset with the chosen quality, **F** = favourite, **Delete** = remove
  (asks first: remove from library only / delete files), Ctrl+F = search (already). F and Delete are ignored while a text box has focus.
- Test by hand: click an asset, press F (heart toggles), click the search box and type "f" (nothing toggles); press Delete on a downloaded asset
  (confirmation appears); right-click > Copy asset ID and paste somewhere.
- Automated: `tests/test_ui.py` `ShortcutsAndCopyActions`.

### Recently imported / Recently downloaded
- Two new lists under DOWNLOADS (newest first, latest 50). Downloaded uses the existing added time; imported uses a new `imported_at` column
  (additive migration; set whenever an import succeeds, so older libraries start empty).
- Test by hand: import an asset, open *Recently Imported*: it is first. Download another: *Recently Downloaded* lists it first.
- Automated: `tests/test_ui.py` `ImportButtonFollowsTheScene.test_recent_views_...`.

### Filters: Show and Resolution
- Two combos next to Sort: **Show** (all, downloaded, not downloaded, in this scene, free, paid, owned) and **Resolution** (1K-8K). They filter the
  cards already loaded (nothing is re-fetched; clearing the filter brings every card back). Assets that do not say which resolutions they offer
  are kept. Type, category, provider and format filters already existed. "Paid" excludes assets you already own; Poly Haven counts as free.
- Not covered: biome/region (no provider sends it), and "in this scene" follows the Import status that the scene tracking maintains.
- Test by hand: in My Library set Show to *Downloaded* and then *In this scene*; set Resolution to 4K on Poly Haven Discover.
- Automated: `tests/test_view_filter.py`, `tests/test_ui.py` `ShortcutsAndCopyActions.test_show_filter_...`.

### Status bar: last error
- The status bar already showed connection, queue/activity and library size on disk. New: the **last logged error** (from FabBridge or the Houdini side)
  appears as a warning button; click it to open Diagnostics and the log.
- Test by hand: cause a failure (e.g. import an asset whose files were moved): a "⚠ ..." button appears at the bottom right; click it.
- Automated: `tests/test_ui.py` `ShortcutsAndCopyActions.test_last_error_...`.

### Farm-portable paths
- Setting **Paths written into scenes**: absolute (default, unchanged), environment variable (`$QUIXEL_LIB/...`, name configurable), or relative to `$HIP` /
  `$JOB`. Applies to every library file path the importer puts on a node (Reference LOP, File SOP, MaterialX image nodes); paths outside the library
  stay absolute. In variable mode Houdini sets the variable for the session if it is missing and logs a reminder to put it in `houdini.env` / the farm
  job environment; Houdini expands it when it cooks, so Karma on the farm only needs the variable.
- Limit: USD component files FabBridge writes into the library (`converted/...usd`) still record the paths Houdini expanded when it saved them; only the
  nodes in the hip file are variable-based. "Collect / localise" (next item) is the way to hand over a self-contained scene.
- Test by hand: set the mode to environment variable, import a textured asset, open an image node in the Material Library: the file reads
  `$QUIXEL_LIB/...`; set `QUIXEL_LIB` on another machine pointing at the same library and open the hip file there.
- Automated: `tests/hython/test_paths.py`.

### Collect / localise
- New shelf tool **Collect assets** (`fabbridge_houdini.collect.collect()`): asks first (shows how many files and MB), then copies every library file used by
  FabBridge nodes to `$HIP/fabbridge_assets/<same layout as the library>` and repaths those parameters to `$HIP/...`, as one undo step. USD files are copied
  with their folder (components keep textures beside them), UDIM tiles are all copied, identical existing copies are reused, only FabBridge-created nodes
  are touched, locked or animated parameters are left alone and reported. The scene must be saved first. Needs scenes imported with this version
  (nodes remember the library root); older scenes: `collect.collect(root="<library path>")` in the Python shell.
- Test by hand: save a scene with a Quixel asset, press *Collect assets*, confirm; rename your library folder and reopen the hip: textures still load.
- Automated: `tests/hython/test_collect.py`.
