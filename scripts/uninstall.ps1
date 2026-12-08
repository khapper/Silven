# Удаление установленного Silven (папка проекта и настройки в реестре остаются).
$Name = "Silven"
$Programs = [Environment]::GetFolderPath("Programs")
while (Get-Process -Name $Name -ErrorAction SilentlyContinue) {
    Write-Host "Закройте плеер и нажмите Enter…" -ForegroundColor Yellow
    [void](Read-Host)
}
$Target = Join-Path $env:LOCALAPPDATA "Programs\$Name"
if (Test-Path "$Target\$Name.exe") {
    Start-Process -Wait -FilePath "$Target\$Name.exe" -ArgumentList "--unregister"
}
$lnk = Join-Path $Programs "$Name.lnk"
if (Test-Path $lnk) { Remove-Item -Force $lnk }
$audioLnk = Join-Path $Programs "$Name Audio.lnk"
if (Test-Path $audioLnk) { Remove-Item -Force $audioLnk }

# Удаляем ярлыки режимов на рабочем столе, только если они ведут на удаляемую установку.
$Desktop = [Environment]::GetFolderPath("Desktop")
if ($Desktop -and (Test-Path $Desktop)) {
    $shell = New-Object -ComObject WScript.Shell
    $targetPrefix = $Target.TrimEnd("\") + "\"
    foreach ($modeLabel in @("Video", "Audio", "Photo")) {
        $deskLnk = Join-Path $Desktop "$Name $modeLabel.lnk"
        if (Test-Path $deskLnk) {
            try {
                $sc = $shell.CreateShortcut($deskLnk)
                $tp = [string]$sc.TargetPath
                if ($tp.StartsWith($targetPrefix, [StringComparison]::OrdinalIgnoreCase)) {
                    Remove-Item -Force $deskLnk
                }
            } catch {
                # Не трогаем чужой или повреждённый ярлык
            }
        }
    }
}

if (Test-Path $Target) { Remove-Item -Recurse -Force $Target }
Write-Host "Silven удалён." -ForegroundColor Green
