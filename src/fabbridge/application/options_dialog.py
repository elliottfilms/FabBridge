"""Advanced import options. Everything here has a sensible default; the one-click import never needs this."""
from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel,
                               QVBoxLayout)

DEFAULTS = {
    "target": "component",          # component | stage | obj
    "max_resolution": None,         # None = best textures
    "displacement": True,
    "displacement_scale": 0.01,
    "import_scale": 0.01,           # FBX / OBJ files are in centimetres, Houdini in metres
    "lods": "all",                  # all | best
    "material_variants": True,
    "gallery": False,               # add components to the FabBridge Asset Gallery catalog
}
TARGETS = [("Solaris component (USD + MaterialX)", "component"), ("Solaris geometry only", "stage"),
           ("Geometry in /obj", "obj")]
RESOLUTIONS = [("Best textures", None), ("Up to 4K", 4096), ("Up to 2K", 2048), ("Up to 1K", 1024)]


def merged(saved: dict | None) -> dict:
    """Saved defaults over the built-in ones; unknown keys are dropped, wrong types fall back."""
    out = dict(DEFAULTS)
    for k, v in (saved or {}).items():
        if k in DEFAULTS and (v is None or isinstance(v, type(DEFAULTS[k])) or k == "max_resolution"):
            out[k] = v
    if out["target"] not in {t for _, t in TARGETS}:
        out["target"] = DEFAULTS["target"]
    if out["lods"] not in ("all", "best"):
        out["lods"] = "all"
    if out["max_resolution"] not in {r for _, r in RESOLUTIONS}:
        out["max_resolution"] = None
    return out


class ImportOptionsDialog(QDialog):
    def __init__(self, current: dict, gallery_path: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import options")
        self.setMinimumWidth(460)
        cur = merged(current)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.target = QComboBox()
        for label, v in TARGETS:
            self.target.addItem(label, v)
        self.res = QComboBox()
        for label, v in RESOLUTIONS:
            self.res.addItem(label, v)
        self.disp = QCheckBox("Include the displacement map")
        self.scale = QDoubleSpinBox(decimals=4, minimum=0.0001, maximum=10.0, singleStep=0.005)
        self.scale.setToolTip("Height in scene units. The real physical height is not in the files, so this is a "
                              "default you tune per asset (also editable on the displacement node in Houdini).")
        self.imp_scale = QDoubleSpinBox(decimals=4, minimum=0.0001, maximum=100.0, singleStep=0.001)
        self.imp_scale.setToolTip("Applied to FBX and OBJ geometry (Quixel / Fab files are in centimetres, Houdini works in metres, "
                                  "so 0.01 gives real-world size). glTF and USD are already in metres and are not scaled.")
        self.lods = QComboBox()
        self.lods.addItem("All LODs as variants", "all")
        self.lods.addItem("Best LOD only", "best")
        self.variants = QCheckBox("Texture-resolution material variants (when several resolutions exist)")
        self.gallery = QCheckBox("Add components to the FabBridge Asset Gallery")
        self.gallery.setToolTip("Writes a catalog file inside your library; nothing in your Houdini preferences changes.")
        form.addRow("Default target", self.target)
        form.addRow("Textures", self.res)
        form.addRow(self.disp)
        form.addRow("Displacement scale", self.scale)
        form.addRow("Import scale (FBX / OBJ)", self.imp_scale)
        form.addRow("LODs", self.lods)
        form.addRow(self.variants)
        form.addRow(self.gallery)
        lay.addLayout(form)
        if gallery_path:
            hint = QLabel(f"Catalog file: {gallery_path}\nTo browse it in Solaris, add it once as a data source in the "
                          "Asset Catalog pane.", objectName="muted", wordWrap=True)
            lay.addWidget(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.RestoreDefaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(lambda: self._load(DEFAULTS))
        lay.addWidget(buttons)
        self._load(cur)

    def _load(self, d: dict) -> None:
        self.target.setCurrentIndex(max(0, self.target.findData(d["target"])))
        self.res.setCurrentIndex(max(0, self.res.findData(d["max_resolution"])))
        self.disp.setChecked(bool(d["displacement"]))
        self.scale.setValue(float(d["displacement_scale"]))
        self.imp_scale.setValue(float(d["import_scale"]))
        self.lods.setCurrentIndex(max(0, self.lods.findData(d["lods"])))
        self.variants.setChecked(bool(d["material_variants"]))
        self.gallery.setChecked(bool(d["gallery"]))

    def values(self) -> dict:
        return {"target": self.target.currentData(), "max_resolution": self.res.currentData(),
                "displacement": self.disp.isChecked(), "displacement_scale": round(self.scale.value(), 4), "import_scale": round(self.imp_scale.value(), 4),
                "lods": self.lods.currentData(), "material_variants": self.variants.isChecked(),
                "gallery": self.gallery.isChecked()}
