@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Fast tests: skip heavy real-ffmpeg encode and stress tests.
".venv\Scripts\python.exe" -m pip show pytest >nul 2>&1 || ".venv\Scripts\python.exe" -m pip install pytest
".venv\Scripts\python.exe" -m pip show pytest-xdist >nul 2>&1 || ".venv\Scripts\python.exe" -m pip install pytest-xdist
".venv\Scripts\python.exe" -m pip show hypothesis >nul 2>&1 || ".venv\Scripts\python.exe" -m pip install hypothesis
if exist ".venv\Scripts\ruff.exe" (
    ".venv\Scripts\ruff.exe" check silven --select F,E9
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
if exist ".venv\Scripts\basedpyright.exe" (
    ".venv\Scripts\basedpyright.exe" --level error
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
".venv\Scripts\python.exe" -m pytest tests -q -m "not slow" -n auto --maxprocesses=8 --dist worksteal
pause
