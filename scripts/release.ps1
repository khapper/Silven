param(
    [ValidateSet("patch", "minor", "major", "keep")]
    [string]$Bump = "patch",
    [switch]$BuildOnly
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
$Ruff = Join-Path $Root ".venv\Scripts\ruff.exe"
$Pyright = Join-Path $Root ".venv\Scripts\basedpyright.exe"

Write-Host "=== [1/5] Running ruff, basedpyright, and fast tests ===" -ForegroundColor Cyan
if (-not (Test-Path $Py)) { throw "python.exe not found in .venv\Scripts: $Py" }
if (-not (Test-Path $Ruff)) { throw "ruff.exe not found in .venv\Scripts: $Ruff" }
if (-not (Test-Path $Pyright)) { throw "basedpyright.exe not found in .venv\Scripts: $Pyright" }

& $Ruff check silven --select F,E9
if ($LASTEXITCODE -ne 0) { throw "ruff failed" }
& $Pyright --level error
if ($LASTEXITCODE -ne 0) { throw "basedpyright failed" }
& $Py -m pytest tests -q -m "not slow" -n auto --maxprocesses=4 --dist worksteal
if ($LASTEXITCODE -ne 0) { throw "pytest failed" }
Write-Host "Checks passed: ruff (F,E9), basedpyright, fast pytest" -ForegroundColor Green

$InitPath = Join-Path $Root "silven\__init__.py"
$IssPath = Join-Path $Root "installer\Silven.iss"
$VerInfoPath = Join-Path $Root "scripts\version_info.txt"
$VersionBackups = @{}
foreach ($p in @($InitPath, $IssPath, $VerInfoPath)) {
    if (Test-Path $p) {
        $VersionBackups[$p] = [System.IO.File]::ReadAllBytes($p)
    }
}

try {
    Write-Host "`n=== [2/5] Bumping version ($Bump) ===" -ForegroundColor Cyan
    $InitText = Get-Content $InitPath -Raw -Encoding UTF8
    if ($InitText -notmatch '__version__\s*=\s*"(\d+)\.(\d+)\.(\d+)"') {
        throw "Could not parse __version__ in silven/__init__.py"
    }
    [int]$maj = $Matches[1]
    [int]$min = $Matches[2]
    [int]$pat = $Matches[3]
    switch ($Bump) {
        "patch" { $pat++ }
        "minor" { $min++; $pat = 0 }
        "major" { $maj++; $min = 0; $pat = 0 }
        "keep"  { }
    }
    $NewVer = "$maj.$min.$pat"
    $NewInit = [regex]::Replace($InitText, '__version__\s*=\s*"\d+\.\d+\.\d+"', "__version__ = `"$NewVer`"")
    [System.IO.File]::WriteAllText($InitPath, $NewInit, (New-Object System.Text.UTF8Encoding($false)))

    $IssText = Get-Content $IssPath -Raw -Encoding UTF8
    $NewIss = [regex]::Replace($IssText, '#define MyAppVersion "\d+\.\d+\.\d+"', "#define MyAppVersion `"$NewVer`"")
    [System.IO.File]::WriteAllText($IssPath, $NewIss, (New-Object System.Text.UTF8Encoding($false)))

    if (Test-Path $VerInfoPath) {
        $VerText = Get-Content $VerInfoPath -Raw -Encoding UTF8
        $VerText = [regex]::Replace($VerText, 'filevers=\(\d+,\s*\d+,\s*\d+,\s*\d+\)', "filevers=($maj, $min, $pat, 0)")
        $VerText = [regex]::Replace($VerText, 'prodvers=\(\d+,\s*\d+,\s*\d+,\s*\d+\)', "prodvers=($maj, $min, $pat, 0)")
        $VerText = [regex]::Replace($VerText, "StringStruct\('FileVersion',\s*'[^']+'\)", "StringStruct('FileVersion', '$NewVer')")
        $VerText = [regex]::Replace($VerText, "StringStruct\('ProductVersion',\s*'[^']+'\)", "StringStruct('ProductVersion', '$NewVer')")
        [System.IO.File]::WriteAllText($VerInfoPath, $VerText, (New-Object System.Text.UTF8Encoding($false)))
    }
    Write-Host "Version set to $NewVer" -ForegroundColor Green

    Write-Host "`n=== [3/5] Building dist\Silven\Silven.exe ===" -ForegroundColor Cyan
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "scripts\build_exe.ps1")
    if ($LASTEXITCODE -ne 0) { throw "build_exe.ps1 failed" }

    Write-Host "`n=== [4/5] Building dist\Silven-Setup-$NewVer.exe ===" -ForegroundColor Cyan
    $Iscc = @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LocalAppData\Programs\Inno Setup 6\ISCC.exe"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1

    if (-not $Iscc) {
        throw "Inno Setup 6 (ISCC.exe) not found. Install from https://jrsoftware.org/isdl.php"
    }
    & $Iscc "/DMyAppVersion=$NewVer" $IssPath
    if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed" }

    $SetupExe = Join-Path $Root "dist\Silven-Setup-$NewVer.exe"
    if (-not (Test-Path $SetupExe)) {
        throw "Expected installer not found: $SetupExe"
    }
    & icacls $SetupExe /setintegritylevel Medium | Out-Null
} catch {
    if ($Bump -ne "keep") {
        foreach ($entry in $VersionBackups.GetEnumerator()) {
            [System.IO.File]::WriteAllBytes($entry.Key, $entry.Value)
        }
        Write-Host "Build failed — reverted version files to previous values." -ForegroundColor Yellow
    }
    throw
}
if ($BuildOnly) {
    Write-Host "Installer: $SetupExe" -ForegroundColor Yellow
    return
}

Write-Host "`n=== [5/5] Installing Silven v$NewVer on this PC ===" -ForegroundColor Cyan
$proc = Start-Process -FilePath $SetupExe -ArgumentList "/SILENT", "/NOCLOSEAPPLICATIONS", "/NORESTART" -Wait -PassThru
if ($proc.ExitCode -ne 0) {
    throw "Installer exited with code $($proc.ExitCode)"
}

Write-Host "`n[OK] Silven v$NewVer built, packaged, and installed!" -ForegroundColor Green
Write-Host "Installer: $SetupExe" -ForegroundColor Yellow
Write-Host "GitHub tag: v$NewVer" -ForegroundColor Yellow
explorer (Join-Path $Root "dist")
