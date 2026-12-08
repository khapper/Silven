@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "BUMP=%~1"
if "%BUMP%"=="" set "BUMP=patch"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\release.ps1" -Bump %BUMP%
pause
