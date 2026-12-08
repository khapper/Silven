# Сборка Silven.exe через PyInstaller. Результат: dist\Silven\Silven.exe
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

# PyInstaller не переносит запятую в пути (режет путь к плагинам Qt по ней:
# «Проекты, гайды» → «Проекты/plugins»). Тогда собираем через временный диск
# (subst): та же папка, но путь вида K:\ — без запятых. Файлы никуда не копируются.
$Drive = $null
if ($Root -match ',') {
    $used = (Get-PSDrive -PSProvider FileSystem).Name
    $Drive = @('K','L','M','N','O','P','Q','R','S','T','U','V','W','X','Y','Z') |
        Where-Object { $used -notcontains $_ } | Select-Object -First 1
    if (-not $Drive) { Write-Host "Нет свободной буквы диска для сборки" -ForegroundColor Red; exit 1 }
    subst "${Drive}:" "$Root"
    if ($LASTEXITCODE -ne 0) { Write-Host "Не удалось подключить временный диск" -ForegroundColor Red; exit 1 }
    Set-Location "${Drive}:\"
}

$venvPy = Join-Path (Get-Location).Path ".venv\Scripts\python.exe"  # через временный диск, если он есть
if (-not (Test-Path $venvPy) -or -not (Test-Path "lib\libmpv-2.dll") -or -not (Test-Path "lib\ffmpeg.exe")) {
    Write-Host "Сначала запустите setup.bat (нужны .venv, lib\libmpv-2.dll и lib\ffmpeg.exe)" -ForegroundColor Red
    if ($Drive) { Set-Location $Root; subst "${Drive}:" /D | Out-Null }
    exit 1
}

Write-Host "== Silven: сборка exe ==" -ForegroundColor Cyan
try {
# PyInstaller автоматически подключает сборочный hook пакета winrt-runtime.
& $venvPy -m pip install -r requirements.txt pyinstaller --quiet
if ($LASTEXITCODE -ne 0) { throw "pip" }

# Собираем по Silven.spec как единому источнику конфигурации (без перезаписи .spec).
& $venvPy -m PyInstaller Silven.spec --noconfirm --clean
$code = $LASTEXITCODE
} finally {
    if ($Drive) { Set-Location $Root; subst "${Drive}:" /D | Out-Null }
}
if ($code -ne 0) { Write-Host "Сборка не удалась" -ForegroundColor Red; exit 1 }

# Убираем из сборки то, чем плеер не пользуется: переводы Qt (интерфейс английский),
# QML/Quick, PDF, экранную клавиатуру, программный OpenGL (mpv рисует сам через
# Direct3D), SVG, TLS и лишние платформы/стили/форматы картинок.
# На работу это не влияет: Qt загружает эти модули, только если их попросить.
$qt = "dist\Silven\_internal\PySide6"
$junk = @(
    "$qt\translations",
    "$qt\opengl32sw.dll",
    "$qt\Qt6Qml.dll", "$qt\Qt6QmlMeta.dll", "$qt\Qt6QmlModels.dll", "$qt\Qt6QmlWorkerScript.dll",
    "$qt\Qt6Quick.dll", "$qt\Qt6Pdf.dll", "$qt\Qt6VirtualKeyboard.dll", "$qt\Qt6Svg.dll",
    "$qt\plugins\platforminputcontexts", "$qt\plugins\generic", "$qt\plugins\tls",
    "$qt\plugins\networkinformation", "$qt\plugins\iconengines", "$qt\plugins\styles",
    "$qt\plugins\platforms\qdirect2d.dll", "$qt\plugins\platforms\qminimal.dll",
    "$qt\plugins\platforms\qoffscreen.dll",
    "$qt\plugins\imageformats\qpdf.dll", "$qt\plugins\imageformats\qsvg.dll"
    # Остальные модули картинок (webp, tiff, gif, tga, wbmp, icns) нужны просмотру фото — не трогаем
)
foreach ($p in $junk) { if (Test-Path $p) { Remove-Item -Recurse -Force $p } }
$mb = [math]::Round(((Get-ChildItem -Recurse "dist\Silven" | Measure-Object Length -Sum).Sum) / 1MB)
Write-Host "Размер сборки: $mb МБ"

Write-Host ""
Write-Host "Готово: dist\Silven\Silven.exe" -ForegroundColor Green
