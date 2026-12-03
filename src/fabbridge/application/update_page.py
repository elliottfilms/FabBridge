"""Settings > Updates & Sync: application updates (check, release notes, install, remind later, roll back) and portable settings
(export / import). Network and file work runs on a worker thread; the page only shows results."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from .. import __version__
from ..backend import portable, updates
from ..backend.updates import UpdateManager

log = logging.getLogger(__name__)
APP_DIR = Path(__file__).resolve().parents[3]


class _Bus(QObject):
    done = Signal(str, object)


class _Task(QRunnable):
    def __init__(self, name, fn, bus):
        super().__init__()
        self.name, self.fn, self.bus = name, fn, bus

    def run(self):
        try:
            res = self.fn()
        except Exception as exc:                       # reported to the user, never swallowed
            log.exception("update task %s failed", self.name)
            res = exc
        self.bus.done.emit(self.name, res)


def manager_for(settings, app_dir: Path = APP_DIR) -> UpdateManager:
    return UpdateManager(app_dir, settings.config_dir, __version__, settings.update_source, settings.update_channel)


class UpdatesPanel(QWidget):
    restart_requested = Signal()

    def __init__(self, ctx, card_builder, stack_builder, parent=None):
        super().__init__(parent)
        self.ctx, self.s = ctx, ctx.settings
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.bus = _Bus()
        self.bus.done.connect(self._done)
        self.info = None
        self._closed = False
        self.source = QLineEdit(self.s.update_source, placeholderText="owner/repo  (GitHub Releases), or a manifest URL")
        self.channel = QComboBox()
        self.channel.addItem("Stable", "stable")
        self.channel.addItem("Beta", "beta")
        self.channel.setCurrentIndex(max(0, self.channel.findData(self.s.update_channel)))
        self.auto = QCheckBox()
        self.auto.setChecked(self.s.update_check_on_startup)
        self.status = QLabel(f"FabBridge {__version__} · {updates.platform_key()}", wordWrap=True)
        self.notes = QPlainTextEdit(readOnly=True)
        self.notes.setFixedHeight(130)
        self.notes.hide()
        self.btn_check = QPushButton("Check for updates")
        self.btn_install = QPushButton("Install update", objectName="primary")
        self.btn_later = QPushButton("Remind me later")
        self.btn_roll = QPushButton("Roll back to previous version")
        for b in (self.btn_install, self.btn_later):
            b.hide()
        self.btn_roll.setVisible(bool(updates.UpdateState(Path(self.s.config_dir) / "update_state.json").get("backup")))
        self.btn_check.clicked.connect(self.check)
        self.btn_install.clicked.connect(self.install)
        self.btn_later.clicked.connect(self.later)
        self.btn_roll.clicked.connect(self.rollback)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        for b in (self.btn_check, self.btn_install, self.btn_later, self.btn_roll):
            h.addWidget(b)
        h.addStretch(1)
        exp, imp = QPushButton("Export settings…"), QPushButton("Import settings…")
        exp.clicked.connect(self.export_settings)
        imp.clicked.connect(self.import_settings)
        row2 = QWidget()
        h2 = QHBoxLayout(row2)
        h2.setContentsMargins(0, 0, 0, 0)
        h2.addWidget(exp)
        h2.addWidget(imp)
        h2.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        lay.addWidget(card_builder([("Update source", "Where FabBridge looks for new releases (HTTPS only).", self.source),
                                    ("Release channel", "Stable releases, or Beta to try changes earlier.", self.channel),
                                    ("Check on startup", "Looks once when FabBridge starts; never installs by itself.", self.auto)]))
        lay.addWidget(self.status)
        lay.addWidget(self.notes)
        lay.addWidget(row)
        lay.addWidget(QLabel("Updates replace the application only. Your settings and your asset library are never touched, and the "
                             "previous version is kept so you can roll back.", objectName="muted", wordWrap=True))
        lay.addWidget(card_builder([("Portable settings", "Preferences, favourites, collections and tags by asset id: no folder paths, "
                                     "nothing machine-specific. Importing never overwrites silently.", row2)]))
        lay.addStretch(1)

    # ---- values for Save
    def values(self) -> dict:
        return {"update_source": self.source.text().strip(), "update_channel": self.channel.currentData(),
                "update_check_on_startup": self.auto.isChecked()}

    def close_panel(self) -> None:
        self._closed = True
        self.pool.waitForDone(3000)

    def _mgr(self) -> UpdateManager:
        self.s.update_source, self.s.update_channel = self.source.text().strip(), self.channel.currentData()
        return manager_for(self.s)

    def _run(self, name, fn) -> None:
        self.pool.start(_Task(name, fn, self.bus))

    # ---- actions
    def check(self) -> None:
        self.status.setText("Checking…")
        m = self._mgr()
        self._run("check", lambda: m.check(force=True))

    def install(self) -> None:
        if not self.info or not self.info.release:
            return
        rel, m = self.info.release, self._mgr()
        self.btn_install.setEnabled(False)
        self.status.setText(f"Downloading {rel.version}…")

        def work():
            tree = m.download(rel)
            m.apply(tree, rel)
            return rel.version
        self._run("install", work)

    def later(self) -> None:
        self._mgr().remind_later(24)
        self.status.setText("OK, I will remind you tomorrow.")
        self.btn_install.hide()
        self.btn_later.hide()

    def rollback(self) -> None:
        m = self._mgr()
        if QMessageBox.question(self, "Roll back", "Return to the previous FabBridge version? Restart afterwards.") != QMessageBox.Yes:
            return
        ok = m.rollback()
        self.status.setText("Rolled back. Restart FabBridge to use the previous version." if ok else "There is no previous version to return to.")
        if ok:
            self.restart_requested.emit()

    def export_settings(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export settings", "fabbridge-settings.json", "FabBridge settings (*.json)")
        if not path:
            return
        bundle = portable.export_bundle(self.s, self.ctx.db, __version__)
        try:
            Path(path).write_text(portable.dumps(bundle), encoding="utf-8")
            self.status.setText(f"Exported {len(bundle['favourites'])} favourites, {len(bundle['collections'])} collections and "
                                f"{len(bundle['tags'])} tagged assets to {path}")
        except OSError as exc:
            QMessageBox.warning(self, "Export failed", str(exc))

    def import_settings(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import settings", "", "FabBridge settings (*.json)")
        if not path:
            return
        try:
            plan = portable.plan_import(json.loads(Path(path).read_text(encoding="utf-8")), self.s, self.ctx.db)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Import failed", str(exc))
            return
        lines = [f"{len(plan.new_favourites)} new favourites, {len(plan.new_collections)} new collections, "
                 f"{sum(map(len, plan.tag_additions.values()))} tags to add."]
        if plan.skipped_unknown_assets:
            lines.append(f"{plan.skipped_unknown_assets} entries refer to assets that are not in this library and are skipped.")
        policy = "keep_local"
        if plan.settings_changes:
            lines.append("\nSettings that differ on this machine:\n" + "\n".join(f"  {k}: {a!r} (here)  vs  {b!r} (file)" for k, (a, b) in plan.settings_changes.items()))
            box = QMessageBox(QMessageBox.Question, "Import settings", "\n".join(lines), parent=self)
            keep, take = box.addButton("Keep my settings", QMessageBox.AcceptRole), box.addButton("Use the file's settings", QMessageBox.DestructiveRole)
            box.addButton(QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() is take:
                policy = "take_incoming"
            elif box.clickedButton() is not keep:
                return
        res = portable.apply_import(plan, self.s, self.ctx.db, policy)
        self.status.setText(f"Imported: {res['favourites_added']} favourites, {res['collections_created']} collections, {res['tags_added']} tags"
                            + (f"; settings updated: {', '.join(res['settings_changed'])}" if res["settings_changed"] else "") + ". Reopen FabBridge to see everything.")

    # ---- results
    def _done(self, name: str, res) -> None:
        if self._closed:
            return
        if isinstance(res, Exception):
            self.status.setText(f"Failed: {res}")
            self.btn_install.setEnabled(True)
            return
        if name == "check":
            self.info = res
            self.status.setText(res.message + (" This version is no longer supported: please update." if res.mandatory else ""))
            rel = res.release if res.available else None
            self.notes.setVisible(bool(rel))
            if rel:
                self.notes.setPlainText(f"{rel.version} · {rel.date or 'undated'} · {rel.channel}\n\n{rel.notes}")
            self.btn_install.setVisible(bool(rel))
            self.btn_install.setEnabled(True)
            self.btn_later.setVisible(bool(rel) and not res.mandatory)
        elif name == "install":
            self.status.setText(f"Version {res} is installed. Restart to start it; if it fails to start twice, FabBridge returns to the previous version by itself.")
            self.btn_install.hide()
            self.btn_later.hide()
            self.btn_roll.show()
            self.restart_requested.emit()
