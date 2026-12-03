# FabBridge installer for Windows 11. No admin rights; Qt is bundled in .\wheels when present.
#   install.bat                         double-click: install / update, then add the Houdini package for every Houdini found
#   install.ps1 -Houdini 22.0,21.0      only these Houdini versions   (-NoHoudini skips Houdini)
#   install.ps1 -Dir D:\Apps\FabBridge  install somewhere else (default: this folder, or %LOCALAPPDATA%\FabBridge if read-only)
# Updating is safe: only program files are copied; settings (%APPDATA%\FabBridge) and your library are never touched.
param([string[]]$Houdini = @(), [switch]$NoHoudini, [string]$Python = "", [string]$Dir = "", [switch]$Uninstall)
$ErrorActionPreference = "Stop"
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not (Test-Path (Join-Path $src "FabBridge.pyw"))) { $src = Split-Path -Parent (Split-Path -Parent $src) }  # run from packaging\windows
function Say($m) { Write-Host "[FabBridge] $m" }

# -- where the app lives -------------------------------------------------------------------------------------------------
function Test-Writable([string]$d) {
    try { New-Item -ItemType Directory -Force $d | Out-Null; $t = Join-Path $d ".w$PID"; "x" | Set-Content $t; Remove-Item $t; $true } catch { $false }
}
if ($Dir) { $root = $Dir }
elseif (Test-Writable $src) { $root = $src }
else { $root = Join-Path $env:LOCALAPPDATA "FabBridge" }
if (-not (Test-Writable $root)) { throw "Cannot write to $root. Pick a folder you own with -Dir." }
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
$venvPyw = Join-Path $root ".venv\Scripts\pythonw.exe"
$links = @((Join-Path ([Environment]::GetFolderPath("Desktop")) "FabBridge.lnk"), (Join-Path ([Environment]::GetFolderPath("Programs")) "FabBridge.lnk"))
$pkg = Join-Path $root "houdini\package\install_package.py"

if ($Uninstall) { & (Join-Path $root "uninstall.ps1") -Dir $root; return }

# -- copy program files when installing to a different folder (never user data) ------------------------------------------
if ((Resolve-Path $src).Path -ne (Resolve-Path $root).Path) {
    Say "Copying program files to $root"
    foreach ($n in "src", "houdini", "chrome-extension", "documentation", "tools", "packaging", "wheels") {
        if (Test-Path (Join-Path $src $n)) { Copy-Item (Join-Path $src $n) $root -Recurse -Force }
    }
    foreach ($n in "FabBridge.pyw", "requirements.txt", "README.md", "install.ps1", "install.bat", "uninstall.ps1", "INSTALL.txt") {
        if (Test-Path (Join-Path $src $n)) { Copy-Item (Join-Path $src $n) $root -Force }
    }
}

# -- Python 3.10+ --------------------------------------------------------------------------------------------------------
function Test-Python([string]$exe) {
    try { & $exe -c "import sys, venv; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null; return ($LASTEXITCODE -eq 0) } catch { return $false }
}
$py = $null
if (Test-Path $venvPy) { $py = $venvPy }
else {
    $cands = @(); if ($Python) { $cands += $Python }
    $cands += "py", "python", "python3"
    $cands += Get-ChildItem "C:\Program Files\Side Effects Software\Houdini *\python3*\python.exe" -ErrorAction SilentlyContinue |
              Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
    foreach ($c in $cands) {
        $exe = $c
        if ($c -eq "py") { $r = (& py -3 -c "import sys; print(sys.executable)" 2>$null); if ($LASTEXITCODE -ne 0) { continue }; $exe = $r }
        elseif (-not (Get-Command $c -ErrorAction SilentlyContinue) -and -not (Test-Path $c)) { continue }
        if (Test-Python $exe) { $py = $exe; break }
    }
}
if (-not $py) { throw "No Python 3.10+ found. Install Python 3.11 from python.org (tick 'Add to PATH'), or run install.ps1 -Python <path\to\python.exe>." }
Say "Python: $py"
if (-not (Test-Path $venvPy)) { & $py -m venv (Join-Path $root ".venv"); if ($LASTEXITCODE -ne 0) { throw "could not create the virtual environment in $root\.venv" } }

$wheels = Join-Path $root "wheels"
if (Test-Path $wheels) { Say "Installing from the bundled wheels (offline)"; & $venvPy -m pip install --no-index --find-links $wheels -r (Join-Path $root "requirements.txt") }
else { Say "Installing dependencies from PyPI"; & $venvPy -m pip install -r (Join-Path $root "requirements.txt") }
if ($LASTEXITCODE -ne 0) { throw "installing the Python dependencies failed (see the pip output above)" }

# -- shortcuts -----------------------------------------------------------------------------------------------------------
$sh = New-Object -ComObject WScript.Shell
foreach ($l in $links) {
    $s = $sh.CreateShortcut($l)
    $s.TargetPath = $venvPyw
    $s.Arguments = '"' + (Join-Path $root "FabBridge.pyw") + '"'
    $s.WorkingDirectory = $root
    $ico = Join-Path $root "src\fabbridge\resources\fabbridge.ico"; if (Test-Path $ico) { $s.IconLocation = $ico }
    $s.Description = "FabBridge asset library"
    $s.Save()
}
Say "Shortcuts: Desktop and Start menu"

# -- Houdini -------------------------------------------------------------------------------------------------------------
# The package folder comes from Houdini itself (hython -> $HOUDINI_USER_PREF_DIR), so redirected / network / UNC home
# directories work. Both FABBRIDGE_HOUDINI and FABBRIDGE_APP are written. Houdini's install folder is never modified.
$ok = @(); $bad = @()
if (-not $NoHoudini) {
    if ($Houdini.Count -eq 0) {
        $Houdini = & $venvPy $pkg --versions
    }
    foreach ($v in $Houdini) {
        Say "Houdini ${v}: locating preferences (asks Houdini, can take a few seconds)"
        & $venvPy $pkg --houdini $v --app (Join-Path $root "FabBridge.pyw") --force
        if ($LASTEXITCODE -eq 0) { $ok += $v } else { $bad += $v }
    }
}
Say "Installed in $root"
if ($ok.Count)  { Say ("Houdini package installed for: " + ($ok -join ", ") + "  (restart Houdini)") }
if ($bad.Count) { Say ("Houdini package NOT installed for: " + ($bad -join ", ") + ". Start that Houdini once, or run:`n    $venvPy $pkg `"<your houdiniX.Y prefs folder>`" --app `"$root\FabBridge.pyw`"") }
Say "Launch FabBridge from the Desktop or Start menu."
