@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Автотесты: открывают видео и фото без окон на экране и проверяют поведение плеера.
".venv\Scripts\python.exe" -m pip show pytest >nul 2>&1 || ".venv\Scripts\python.exe" -m pip install pytest
".venv\Scripts\python.exe" -m pip show pytest-xdist >nul 2>&1 || ".venv\Scripts\python.exe" -m pip install pytest-xdist
".venv\Scripts\python.exe" -m pytest tests -q -n auto --maxprocesses=8 --dist worksteal
pause
