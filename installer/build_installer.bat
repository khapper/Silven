@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist "..\dist\Silven\Silven.exe" (
    echo [ERROR] dist\Silven\Silven.exe not found. Run build_exe.bat first!
    pause
    exit /b 1
)

set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"

if "%ISCC%"=="" (
    echo [ERROR] Inno Setup 6 ^(ISCC.exe^) not found.
    echo Install it from https://jrsoftware.org/isdl.php and run this script again.
    pause
    exit /b 1
)

"%ISCC%" "Silven.iss"
if %errorlevel%==0 (
    for %%F in ("..\dist\Silven-Setup-*.exe") do icacls "%%~fF" /setintegritylevel Medium >nul 2>&1
    echo.
    echo [OK] Installer built in dist\
    explorer "..\dist"
)
pause
