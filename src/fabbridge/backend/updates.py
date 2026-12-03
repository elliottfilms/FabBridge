"""Application updates: a release manifest, a safe apply step and rollback. No Qt, no network at import time.

Three things are kept apart (see documentation/product-plan.md):
  A. the application (managed paths below) - replaced by an update,
  B. user settings (config dir) - never touched,
  C. the asset library - never touched (an update only ever writes the managed paths inside the install folder).

Release source: any HTTPS URL that serves either the FabBridge manifest (see ``parse_manifest``) or the GitHub Releases API
list (``parse_github_releases``). Nothing is assumed about hosting; with no source configured the manager says so.
Every download is verified (size and SHA-256) before it is unpacked, unpacking refuses paths that escape the target, and the
files that are replaced are copied to a rollback folder first. A new version must confirm that it started (``confirm_started``);
if it does not confirm within two launches it is rolled back automatically (``maybe_rollback``, called before the UI loads).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sys
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

MANAGED = ("src", "houdini", "chrome-extension", "packaging", "documentation", "tools", "FabBridge.pyw", "requirements.txt", "README.md")
CHANNELS = ("stable", "beta")
MAX_MANIFEST = 2 << 20
MAX_PACKAGE = 512 << 20
BOOT_LIMIT = 2


# ---- versions and platforms --------------------------------------------------------------------------------------------
def parse_version(v: str) -> tuple:
    """A comparable tuple. A pre-release ('1.2.3-beta.2') sorts before its release ('1.2.3')."""
    m = re.match(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-.]?([A-Za-z]+)[.\-]?(\d+)?)?", v or "")
    if not m:
        return (0, 0, 0, 0, "", 0)
    major, minor, patch = (int(x or 0) for x in m.group(1, 2, 3))
    pre, n = m.group(4), int(m.group(5) or 0)
    return (major, minor, patch, 0 if pre else 1, (pre or "").lower(), n)


def platform_key(system: str | None = None, machine: str | None = None) -> str:
    # No platform.system()/machine(): on Windows they start a "ver" process, which must not happen on the UI thread.
    if system is None:
        system = {"win32": "Windows", "darwin": "Darwin"}.get(sys.platform, "Linux")
    if machine is None:
        machine = os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE") or "" if os.name == "nt" else os.uname().machine
    s, m = system.lower(), machine.lower()
    os_name = {"windows": "windows", "linux": "linux", "darwin": "macos"}.get(s, s)
    arch = "arm64" if m in ("arm64", "aarch64") else "x86_64" if m in ("amd64", "x86_64", "x64") else m
    return f"{os_name}-{arch}"


@dataclass
class Release:
    version: str
    channel: str = "stable"
    date: str = ""
    notes: str = ""
    min_supported: str = "0.0.0"
    url: str = ""
    sha256: str = ""
    size: int = 0
    platforms: list = field(default_factory=list)


@dataclass
class UpdateInfo:
    state: str                       # up_to_date | available | not_configured | error | unsupported_platform
    current: str
    release: Release | None = None
    mandatory: bool = False          # the running version is older than min_supported
    message: str = ""

    @property
    def available(self) -> bool:
        return self.state == "available"


# ---- manifests ------------------------------------------------------------------------------------------------------------
def parse_manifest(data: dict, channel: str, plat: str) -> Release | None:
    """FabBridge manifest::
        {"schema": 1, "channels": {"stable": {"version": "0.3.0", "date": "2026-12-10", "notes": "...", "min_supported": "0.2.0",
          "packages": {"any": {"url": "...", "sha256": "...", "size": 123}, "windows-x86_64": {...}}}}}
    A platform-specific package wins over "any"."""
    ch = (data.get("channels") or {}).get(channel)
    if not isinstance(ch, dict) or not ch.get("version"):
        return None
    pk = ch.get("packages") or {}
    p = pk.get(plat) or pk.get("any")
    if not isinstance(p, dict) or not p.get("url"):
        return None
    return Release(str(ch["version"]), channel, str(ch.get("date") or ""), str(ch.get("notes") or ""),
                   str(ch.get("min_supported") or "0.0.0"), str(p["url"]), str(p.get("sha256") or "").lower(),
                   int(p.get("size") or 0), sorted(pk))


def parse_github_releases(data, channel: str, plat: str) -> Release | None:
    """GitHub Releases API list. Pre-releases are the 'beta' channel. The package is the asset whose name contains the platform key
    (or '-any'); its SHA-256 comes from the asset's 'digest' field. A release without a digest is returned with an empty hash and is
    refused at download time rather than installed unverified."""
    if not isinstance(data, list):
        return None
    best = None
    for r in data:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        if channel == "stable" and r.get("prerelease"):
            continue
        ver = str(r.get("tag_name") or "").lstrip("v")
        assets = [a for a in r.get("assets") or [] if isinstance(a, dict) and str(a.get("name", "")).endswith(".zip")]
        a = next((x for x in assets if plat in x["name"]), None) or next((x for x in assets if "-any" in x["name"]), None)
        if not ver or not a:
            continue
        digest = str(a.get("digest") or "")
        sha = digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else ""
        rel = Release(ver, channel, str(r.get("published_at") or "")[:10], str(r.get("body") or ""), "0.0.0",
                      str(a.get("browser_download_url") or ""), sha, int(a.get("size") or 0), [plat])
        m = re.search(r"min[_ -]supported\s*[:=]\s*v?([0-9][\w.\-]*)", rel.notes, re.I)
        if m:
            rel.min_supported = m.group(1)
        if best is None or parse_version(rel.version) > parse_version(best.version):
            best = rel
    return best


# ---- state ------------------------------------------------------------------------------------------------------------------
class UpdateState:
    """Small JSON file in the config dir: pending update bookkeeping, 'remind me later', last check."""
    def __init__(self, path: Path):
        self.path = Path(path)
        self.d: dict = {}
        try:
            self.d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.d = {}

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.d, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            log.warning("Could not save update state: %s", exc)

    def get(self, k, default=None):
        return self.d.get(k, default)

    def set(self, **kw) -> None:
        self.d.update(kw)
        self.save()


def normalize_source(src: str) -> str:
    """'owner/repo' or 'https://github.com/owner/repo[/...]' -> that repository's GitHub Releases API URL; anything else unchanged."""
    src = (src or "").strip()
    m = re.fullmatch(r"([\w.-]+)/([\w.-]+)", src) or re.match(r"https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?(?:releases.*)?$", src)
    return f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}/releases" if m else src


def _http_get(url: str, limit: int, timeout: float = 20.0) -> bytes:
    if not url.lower().startswith("https://"):
        raise OSError("update sources must use https")
    req = urllib.request.Request(url, headers={"User-Agent": "FabBridge-updater", "Accept": "application/json, application/octet-stream"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise OSError("the response is larger than allowed")
    return data


# ---- the manager -----------------------------------------------------------------------------------------------------------
class UpdateManager:
    def __init__(self, app_dir: str | Path, data_dir: str | Path, current: str, source: str = "", channel: str = "stable",
                 get: Callable[[str, int], bytes] | None = None, plat: str | None = None):
        self.app_dir, self.data_dir = Path(app_dir), Path(data_dir)
        self.current, self.source = current, normalize_source(source)
        self.channel = channel if channel in CHANNELS else "stable"
        self.get = get or (lambda url, limit: _http_get(url, limit))
        self.plat = plat or platform_key()
        self.state = UpdateState(self.data_dir / "update_state.json")

    # -- check
    def check(self, force: bool = False) -> UpdateInfo:
        if not self.source:
            return UpdateInfo("not_configured", self.current, message="No update source is configured (Settings > Updates).")
        if not force and time.time() < float(self.state.get("remind_until") or 0):
            return UpdateInfo("up_to_date", self.current, message="Update reminder snoozed.")
        try:
            data = json.loads(self.get(self.source, MAX_MANIFEST).decode("utf-8"))
        except (OSError, ValueError) as exc:
            return UpdateInfo("error", self.current, message=f"Could not read the release list: {exc}")
        rel = (parse_github_releases(data, self.channel, self.plat) if isinstance(data, list)
               else parse_manifest(data, self.channel, self.plat))
        self.state.set(last_check=time.time())
        if rel is None:
            return UpdateInfo("unsupported_platform", self.current,
                              message=f"No {self.channel} release is published for {self.plat}.")
        mandatory = parse_version(self.current) < parse_version(rel.min_supported)
        if parse_version(rel.version) > parse_version(self.current):
            return UpdateInfo("available", self.current, rel, mandatory, f"Version {rel.version} is available.")
        return UpdateInfo("up_to_date", self.current, rel, False, "FabBridge is up to date.")

    def remind_later(self, hours: float = 24.0) -> None:
        self.state.set(remind_until=time.time() + hours * 3600)

    # -- download, verify, unpack
    def download(self, rel: Release, progress: Callable[[int, int], None] | None = None) -> Path:
        """Fetch and verify the package; returns the unpacked tree. Raises OSError with a plain message on any problem."""
        if not rel.sha256:
            raise OSError("this release publishes no SHA-256, so it is not installed")
        work = self.data_dir / "updates" / rel.version
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        data = self.get(rel.url, MAX_PACKAGE)
        if progress:
            progress(len(data), len(data))
        if rel.size and len(data) != rel.size:
            raise OSError(f"the download is {len(data)} bytes but the release says {rel.size}")
        if hashlib.sha256(data).hexdigest() != rel.sha256:
            raise OSError("the download does not match its published SHA-256; it was discarded")
        pkg = work / "package.zip"
        pkg.write_bytes(data)
        tree = work / "tree"
        extract_package(pkg, tree)
        return tree

    # -- apply with rollback
    def apply(self, tree: Path, rel: Release) -> Path:
        """Replace the managed paths with the new tree. The old ones go to <data>/rollback/<current> first.
        Returns the rollback folder. Never touches anything outside MANAGED (settings and library are elsewhere)."""
        src_root = tree if (tree / "src" / "fabbridge").is_dir() else next((p for p in tree.iterdir() if (p / "src" / "fabbridge").is_dir()), None)
        if src_root is None:
            raise OSError("the package does not contain src/fabbridge")
        back = self.data_dir / "rollback" / self.current
        shutil.rmtree(back, ignore_errors=True)
        back.mkdir(parents=True)
        done: list[str] = []
        try:
            for name in MANAGED:
                new, cur = src_root / name, self.app_dir / name
                if cur.exists():
                    _move(cur, back / name)
                    done.append(name)
                if new.exists():
                    _copy(new, cur)
        except OSError as exc:
            self._restore(back, done)
            raise OSError(f"applying the update failed and was rolled back: {exc}") from exc
        self.state.set(pending=rel.version, previous=self.current, backup=str(back), boots=0, applied_at=time.time())
        return back

    def _restore(self, back: Path, names=None) -> None:
        for name in names if names is not None else MANAGED:
            old = back / name
            if old.exists():
                target = self.app_dir / name
                _remove(target)
                _move(old, target)

    def rollback(self) -> bool:
        """Manually return to the previous version (the one saved before the last update)."""
        back = Path(self.state.get("backup") or "")
        if not back.is_dir():
            return False
        self._restore(back)
        self.state.set(pending=None, boots=0, rolled_back_from=self.state.get("pending"), backup="")
        return True

    # -- launch verification
    def confirm_started(self) -> None:
        """Called once the new version's window is up: the update is good."""
        if self.state.get("pending"):
            self.state.set(pending=None, boots=0, confirmed=self.current, confirmed_at=time.time())


def maybe_rollback(app_dir: str | Path, data_dir: str | Path, current: str) -> bool:
    """Run first thing in ``main`` (before the UI): a freshly installed version that failed to confirm twice is rolled back."""
    st = UpdateState(Path(data_dir) / "update_state.json")
    pend = st.get("pending")
    if not pend or parse_version(pend) != parse_version(current):
        return False
    boots = int(st.get("boots") or 0) + 1
    st.set(boots=boots)
    if boots > BOOT_LIMIT:
        mgr = UpdateManager(app_dir, data_dir, current)
        ok = mgr.rollback()
        log.error("Version %s did not confirm that it started; rolled back: %s", current, ok)
        return ok
    return False


# ---- helpers --------------------------------------------------------------------------------------------------------------
def extract_package(pkg: Path, dest: Path) -> None:
    root = dest.resolve()
    with zipfile.ZipFile(pkg) as z:
        for info in z.infolist():
            target = (dest / info.filename).resolve()
            if root != target and root not in target.parents:
                raise OSError(f"the package contains an unsafe path: {info.filename}")
        z.extractall(dest)


def _remove(p: Path) -> None:
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    elif p.exists():
        p.unlink()


def _move(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(str(src), str(dst))


def _copy(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    else:
        shutil.copy2(src, dst)


def restart_command(app_dir: Path) -> list[str]:
    """The command that starts the (new) application the same way this process was started."""
    exe = sys.executable
    if os.name == "nt" and exe.lower().endswith("python.exe"):
        pyw = exe[:-10] + "pythonw.exe"
        exe = pyw if Path(pyw).is_file() else exe
    return [exe, str(Path(app_dir) / "FabBridge.pyw")]


def restart_detached(app_dir: Path, delay: float = 3.0) -> None:
    """Start the application again after this process has had time to exit (it holds the single-instance lock until then)."""
    import subprocess
    cmd = restart_command(app_dir)
    code = "import subprocess, sys, time; time.sleep(float(sys.argv[1])); subprocess.Popen(sys.argv[2:], close_fds=True)"
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)} if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen([sys.executable, "-c", code, str(delay), *cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, cwd=str(app_dir), **kw)
