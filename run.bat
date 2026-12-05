@echo off
REM Runs CastForge from source. Needs Python 3.10+ from python.org (Tkinter included).
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw CastForge.pyw) || (start "" pythonw CastForge.pyw)
