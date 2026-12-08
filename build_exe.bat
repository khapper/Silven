@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\build_exe.ps1"
if %errorlevel%==0 explorer "dist\Silven"
pause
