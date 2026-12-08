# Установка Silven: виртуальное окружение, зависимости и libmpv.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Find-Python {
    foreach ($cmd in @("py -3", "python")) {
        $exe, $args_ = $cmd.Split(" ", 2)
        if (Get-Command $exe -ErrorAction SilentlyContinue) {
            $ver = & $exe $args_ -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and [version]$ver -ge [version]"3.9") { return ,@($exe, $args_) }
        }
    }
    return $null
}

Write-Host "== Silven: установка ==" -ForegroundColor Cyan

$py = Find-Python
if (-not $py) {
    Write-Host "Не найден Python 3.9+." -ForegroundColor Red
    Write-Host "Установите его: winget install Python.Python.3.12  (или с python.org, с галочкой 'Add to PATH')"
    exit 1
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Создаю виртуальное окружение .venv…"
    if ($py[1]) { & $py[0] $py[1] -m venv .venv } else { & $py[0] -m venv .venv }
}
$venvPy = Join-Path $Root ".venv\Scripts\python.exe"

Write-Host "Ставлю зависимости…"
& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) { Write-Host "pip завершился с ошибкой" -ForegroundColor Red; exit 1 }

& $venvPy scripts\fetch_deps.py
if ($LASTEXITCODE -ne 0) { exit 1 }

Write-Host ""
Write-Host "Готово! Запускайте Silven.bat (или install.bat — установить в систему)" -ForegroundColor Green
