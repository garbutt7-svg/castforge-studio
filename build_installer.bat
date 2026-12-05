@echo off
REM Builds installer\CastForge-Setup-<version>.exe  (installs Python/PyInstaller/Inno Setup/FFmpeg if missing)
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_installer.ps1"
echo.
pause
