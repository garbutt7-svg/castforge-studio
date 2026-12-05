@echo off
REM Installs FFmpeg (full build with NVENC/AMF/QSV, ddagrab, RTMPS) using winget.
winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
echo.
echo Done. Close and reopen CastForge Studio so it finds FFmpeg.
pause
