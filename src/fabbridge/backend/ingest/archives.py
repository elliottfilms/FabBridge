"""Safe archive handling for browser-downloaded Fab packages.

Only ZIP is supported (standard library). Other formats are reported as
unsupported rather than silently skipped. Extraction guards against path
traversal ("zip slip") and symlink entries, and always targets a fresh directory.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

from ..asset_manager.library import MESH_EXTS
from ..asset_manager.textures import IMAGE_EXTS


class ArchiveError(Exception):
    pass


def list_archive(path: Path) -> list[str]:
    path = Path(path)
    if not zipfile.is_zipfile(path):
        raise ArchiveError(f"{path.name}: not a ZIP archive (only .zip is supported)")
    with zipfile.ZipFile(path) as z:
        return [i.filename for i in z.infolist() if not i.is_dir()]


def looks_like_asset(path: Path) -> bool:
    """True if the archive contains at least one mesh or texture file."""
    try:
        names = list_archive(path)
    except (ArchiveError, zipfile.BadZipFile, OSError):
        return False
    exts = {Path(n).suffix.lower() for n in names}
    return bool(exts & (MESH_EXTS | IMAGE_EXTS))


def extract_zip(path: Path, dest: Path, max_bytes: int = 64 << 30) -> Path:
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise ArchiveError(f"destination {dest} is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            if bad:
                raise ArchiveError(f"corrupt archive entry: {bad}")
            if sum(i.file_size for i in z.infolist()) > max_bytes:
                raise ArchiveError("archive uncompressed size exceeds limit")
            for info in z.infolist():
                target = (root / info.filename).resolve()
                if root != target and root not in target.parents:
                    raise ArchiveError(f"unsafe path in archive: {info.filename}")
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ArchiveError(f"symlink entry refused: {info.filename}")
            z.extractall(root)
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"{Path(path).name}: {exc}") from exc
    # If everything sits in one top-level folder, descend into it.
    kids = list(root.iterdir())
    return kids[0] if len(kids) == 1 and kids[0].is_dir() else root
