# Phase 5: USD Component Builder, LOD/material variants, MaterialX, colour management

Everything below marked **verified** was observed in Houdini 21.0.596 *and* 22.0.466 (hython) while building
this phase, and is covered by `tests/hython/`. Houdini's node/parameter names change between versions, so these
facts are the ones to re-check first when a new Houdini release breaks something.

## What an import produces

`target = "component"` writes a reusable USD component to `<asset>/converted/usd/<name>/` (never `source/`):

```
fab_<name>.usd     kind=component, assetInfo, variant selections (lod0, best texture set)
geo.usdc           geometry layer       payload.usdc   payload     mtl.usdc   material layer
textures/          copies of the textures actually used (relative ./textures/ paths, UDIM tiles included)
```
Reference `fab_<name>.usd` from any stage; the package is self-contained and relocatable.

Variant sets: `lod` (lod0, lod1, ...; default lod0) and `mtl` (`default`, or `res_1k/2k/4k` when the asset ships
several texture resolutions; default = best, or the best within *Up to 2K* etc.).

## Pipeline

```
payload (app)  ->  materials/spec.py   renderer-NEUTRAL: roles, colour spaces, packed maps, gloss, DX/GL, UDIM
                   materials/karma.py  the ONLY renderer-specific code (MaterialX nodes in a Material Library)
                   usd/component.py    Houdini's own Component Builder nodes in /stage
```
A future `arnold.py`/`redshift.py` consumes the same `MaterialSpec`; nothing else changes.

## Colour management (measured, not assumed)

Colour maps (base colour, emissive) are tagged `srgb_texture`; every other map is tagged `Raw`. No pixel data
is converted or rewritten. `tests/hython/test_render.py` renders with Karma and compares against the user's actual
OCIO config (ACES 2.0 studio config, working space ACEScg):

| | rendered | expected | |
|---|---|---|---|
| colour map, Karma CPU | 0.4199 0.2133 0.0718 | 0.4200 0.2133 0.0718 | match |
| colour map, Karma XPU | 0.4241 0.2153 0.0723 | 0.4200 0.2133 0.0718 | **~1% high** (XPU) |
| `Raw` map, CPU and XPU | 0.7842 0.4707 0.2354 | 0.7843 0.4706 0.2353 | untouched |

EXR/HDR *colour* maps are assumed scene-linear Rec.709 (`lin_rec709`); the import message says so.

## Verified Houdini facts

* `componentgeometry.sourceinput`: 0 internal SOPs, 1 imported files, **2 external SOP network** (`sourcesop`),
  3 referenced files. We use 2 so every LOD is read by the same reader (File SOP, or the glTF SOP).
* `componentgeometryvariants` takes one input per LOD; `variantset = "lod"`. Without
  `componentoutput.setdefaultvariants = 1` the **last** variant becomes the default.
* MaterialX nodes cannot be created in the classic `materialbuilder`; a plain VOP `subnet` is not picked up by the
  Material Library. **Bare** `mtlx*` nodes inside the `materiallibrary` are, via `fillmaterials`.
* The Material Library ignores `matpathprefix` for filled rows, and Component Builder requires materials under
  `/ASSET/`. We set each row's `matpathN` explicitly (`/ASSET/materials/<name>`).
* A mesh binds one material, so a surface and its `mtlxdisplacement` must share one `matpath`; the result is one
  Material prim with both `outputs:mtlx:surface` and `outputs:mtlx:displacement`.
* `reference::2.0`: the per-file `primpath1` (not `primpath`) places the referenced prim.
* Houdini 22 renamed: glTF SOP -> `gltf::2.0` with `gltffile` (21: `gltf`/`filename`); `rop_gltf` `file` ->
  `outputfile`. Alembic and glTF load as packed prims and are unpacked.
* `componentoutput` localises textures into `./textures/` (relative paths); `<UDIM>` patterns survive.

## Known limits (not hidden)

* **AO and specular maps are not applied** (standard_surface has no AO input; baking AO into base colour would
  change the intended look). They are listed in the import message.
* **Several material sets**: all are written, the *first* is bound to the whole asset, the rest are reported as
  "not bound". Meshes carry no names that say which part uses which set.
* **Displacement scale is a default (0.01)**; the physical height isn't in the files. Karma XPU's displacement
  support is limited. Height maps are treated as centred on mid-grey.
* Karma XPU's colour result is ~1% above CPU/OCIO (see table).
* RAT/EXR texture conversion is deliberately not done (no conversion = no risk to appearance); only add it if
  texture load time becomes a problem.
* **Not yet tried with a real Fab asset.** There was none on the machine (the Epic vault's `FabLibrary` holds only
  a listings database), and downloading needs the user's Epic login and licence acceptance.

## Real-world (non-Fab) assets tried

Run end to end (extract -> library -> payload -> Houdini -> Karma render, in a throwaway library; Downloads untouched):

| Asset | Result |
|---|---|
| Sketchfab `wet-floor-sign.zip` (FBX + `uv_diffuse.jpg`, `uv_height.jpg`) | Component built, bound, `srgb_texture`/`Raw` correct; Karma render shows the sign with correct UVs, colours and highlights |
| Poly Haven `marble_cliff_04_2k.mtlx.zip` (texture-only: JPG colour, EXR normal + roughness, PNG displacement) | Was refused as "no geometry" (a real gap, now fixed): imports as a ready-to-assign MaterialX material; Karma render on a UV plane shows colour, relief and varied specular |

Lesson recorded: texture-only assets are first-class (Fab "surface" listings). They become a Material Library LOP
holding `/materials/<name>` (assign with an Assign Material LOP); nothing is written to disk for them yet.
