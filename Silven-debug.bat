@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Запуск с консолью: видно ошибки Python.
".venv\Scripts\python.exe" -m silven --debug %*
pause
