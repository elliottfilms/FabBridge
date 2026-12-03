# Removes FabBridge shortcuts, Houdini packages and the .venv. Your settings (%APPDATA%\FabBridge) and asset library are kept
# unless you add -DeleteSettings (the library folder is never deleted by this script).
param([string]$Dir = "", [switch]$DeleteSettings, [switch]$KeepVenv)
$ErrorActionPreference = "Continue"
$root = if ($Dir) { $Dir } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
$pkg = Join-Path $root "houdini\package\install_package.py"
foreach ($l in @((Join-Path ([Environment]::GetFolderPath("Desktop")) "FabBridge.lnk"), (Join-Path ([Environment]::GetFolderPath("Programs")) "FabBridge.lnk"))) {
    Remove-Item $l -ErrorAction SilentlyContinue
}
if ((Test-Path $venvPy) -and (Test-Path $pkg)) {
    foreach ($v in (& $venvPy $pkg --versions)) { & $venvPy $pkg --houdini $v --remove --no-query }
}
if (-not $KeepVenv) { Remove-Item (Join-Path $root ".venv") -Recurse -Force -ErrorAction SilentlyContinue }
if ($DeleteSettings) { Remove-Item (Join-Path $env:APPDATA "FabBridge") -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host "FabBridge removed from the shortcuts, Houdini and .venv. Program files in $root and your library were left in place."
