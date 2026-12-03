@echo off
rem Double-click to install or update FabBridge for the current user (no admin rights needed).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 echo. & echo Installation failed - see the message above.
echo.
pause
