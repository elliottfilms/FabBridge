# Releasing FabBridge through GitHub Releases

FabBridge installs read `https://api.github.com/repos/<owner>/<repo>/releases`. The repository must be **public** (the app sends no
GitHub credentials, so a private repository's releases and assets cannot be read or downloaded).

## One-time
1. Create the GitHub repository (public) and push this project to it.
2. On each machine: FabBridge > Settings > Updates & Sync > *Update source* = `owner/repo` (or the repository URL), choose the channel,
   Save. No other setup; Windows and Linux use the same release.

## Each release
1. Raise `__version__` in `src/fabbridge/__init__.py` (and `version` in `pyproject.toml`).
2. Build the package:

       python tools/make_release.py --out dist --base-url https://github.com/<owner>/<repo>/releases/download/v<version> --notes-file notes.md

   This writes `dist/fabbridge-<version>-any.zip` (the application only: no settings, no library, no Qt). `manifest.json` is not
   needed for GitHub.
3. On GitHub: Releases > Draft a new release. Tag `v<version>`. Title and notes = what changed. For a beta tick *Set as a pre-release*
   (the Beta channel); for stable leave it unticked. Optional line in the notes: `min_supported: 0.2.0` makes older installs show the
   update as mandatory. Attach `fabbridge-<version>-any.zip` and publish. GitHub records the file's SHA-256 (`digest`); FabBridge refuses
   to install an asset that has none or whose download does not match it.
4. Machines pick it up on their next start (if "Check on startup" is on) or via *Check for updates*.

Dependencies (PySide6) are not part of the release; a release that needs a newer Qt must say so in its notes and the machines need
`install.bat` / `install.sh` run again with the new wheels.
