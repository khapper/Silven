# Установка Silven: сборка exe, копирование в %LOCALAPPDATA%\Programs\Silven,
# ярлык в меню «Пуск» и регистрация как видеоплеера. Права администратора не нужны.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Name = "Silven"
$Target = Join-Path $env:LOCALAPPDATA "Programs\$Name"
$Programs = [Environment]::GetFolderPath("Programs")

& (Join-Path $PSScriptRoot "build_exe.ps1")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path "dist\$Name\$Name.exe")) { exit 1 }

# Запущенный плеер держит свои файлы — просим закрыть.
while (Get-Process -Name $Name -ErrorAction SilentlyContinue) {
    Write-Host "Закройте плеер и нажмите Enter…" -ForegroundColor Yellow
    [void](Read-Host)
}

Write-Host "Устанавливаю в $Target…"
New-Item -ItemType Directory -Force $Target | Out-Null
if (Test-Path "$Target\_internal") { Remove-Item -Recurse -Force "$Target\_internal" }
Copy-Item -Force "dist\$Name\$Name.exe" $Target
Copy-Item -Recurse -Force "dist\$Name\_internal" "$Target\_internal"
# Служебную папку прячем: в папке программы виден только Silven.exe
$internal = Get-Item -Force "$Target\_internal"
$internal.Attributes = $internal.Attributes -bor [IO.FileAttributes]::Hidden

$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut((Join-Path $Programs "$Name.lnk"))
$lnk.TargetPath = "$Target\$Name.exe"
$lnk.WorkingDirectory = $Target
$lnk.IconLocation = "$Target\$Name.exe,0"
$lnk.Description = "Видеоплеер Silven"
$lnk.Save()
Write-Host "Ярлык добавлен в меню «Пуск»."

$registration = Start-Process -Wait -PassThru -FilePath "$Target\$Name.exe" -ArgumentList "--register"
if ($registration.ExitCode -ne 0) {
    Write-Host "Files installed, but Windows registration failed. Open Silven Settings to see the registry error." -ForegroundColor Yellow
    exit $registration.ExitCode
}
Write-Host "Silven зарегистрирован в Windows как видеоплеер." -ForegroundColor Green
Write-Host ""
Write-Host "Сейчас откроются «Параметры → Приложения по умолчанию»." -ForegroundColor Cyan
Write-Host "Выберите там Silven и назначьте его для нужных форматов (MP4, MKV, …)."
Start-Process "ms-settings:defaultapps?registeredAppUser=$Name"
