@echo off
rem Starts the RF link monitor on Windows: double-click this file.
rem The first start fetches what is missing, after asking, and makes icons. From then on, use those.

setlocal
title RF link monitor
cd /d "%~dp0"
if not exist pyproject.toml (
    echo Unpack the whole ZIP file first. Then start this from the unpacked folder.
    goto leave
)
set "PATH=%PATH%;%USERPROFILE%\.local\bin;%LOCALAPPDATA%\Microsoft\WinGet\Links"

where uv >nul 2>nul
if not errorlevel 1 goto run
echo The monitor needs uv, a small program that fetches Python and everything else for it.
choice /c yn /m "Download and install uv now"
if errorlevel 2 goto leave
where winget >nul 2>nul
if not errorlevel 1 winget install --id=astral-sh.uv -e --accept-source-agreements --accept-package-agreements
where uv >nul 2>nul
if errorlevel 1 powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
where uv >nul 2>nul
if not errorlevel 1 goto run
echo uv could not be installed. Is this computer on the internet?
goto leave

:run
uv run python -m linkmonitor --starter %*
if errorlevel 1 goto leave
exit /b 0

:leave
pause
exit /b 1
