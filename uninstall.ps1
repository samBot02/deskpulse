# DeskPulse uninstaller. Run by double-clicking uninstall.bat.
$ErrorActionPreference = 'Continue'
$AppName = 'DeskPulse'
$Dest    = Join-Path $env:LOCALAPPDATA "Programs\$AppName"
$DataDir = Join-Path $env:APPDATA $AppName

Write-Host "`n  Uninstalling DeskPulse`n" -ForegroundColor Magenta

# stop it
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'server\.py' -and $_.CommandLine -like "*$AppName*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Host "  Stopped DeskPulse"

# start at sign-in, and shortcuts
schtasks.exe /Delete /TN $AppName /F 2>$null | Out-Null
Remove-Item (Join-Path ([Environment]::GetFolderPath('Startup')) "$AppName.lnk") -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) "$AppName.lnk") -ErrorAction SilentlyContinue
Write-Host "  Removed the sign-in task and the Start menu shortcut"

# wallpaper in Lively's library
$wp = Join-Path $env:LOCALAPPDATA 'Lively Wallpaper\Library\wallpapers\deskpulse'
if (Test-Path $wp) {
    $lively = @("$env:ProgramFiles\Lively Wallpaper\Lively.exe", "$env:LOCALAPPDATA\Programs\Lively Wallpaper\Lively.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($lively -and (Get-Process Lively -ErrorAction SilentlyContinue)) { & $lively closewp --monitor -1 2>$null; Start-Sleep -Seconds 2 }
    Remove-Item $wp -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "  Removed the wallpaper from Lively (Lively itself stays installed; remove it in Settings > Apps if you like)"
}

# personal data
$ans = Read-Host "`n  Also delete your DeskPulse settings, to-do list and saved Gmail password? (y/N)"
if ($ans -match '^[yY]') {
    Remove-Item $DataDir -Recurse -Force -ErrorAction SilentlyContinue
    cmdkey /delete:DeskPulse:gmail 2>$null | Out-Null
    cmdkey /delete:UnreadWallpaper:gmail 2>$null | Out-Null
    Write-Host "  Deleted your settings and Gmail password"
} else {
    Write-Host "  Kept your settings in $DataDir"
}

Write-Host "`n  DeskPulse has been uninstalled.`n" -ForegroundColor Green
Read-Host "  Press Enter to close" | Out-Null

# program files (this script may be running from there, so delete them just after it exits)
if (Test-Path $Dest) {
    Start-Process cmd.exe -ArgumentList "/c timeout /t 3 /nobreak >nul & rmdir /s /q `"$Dest`"" -WindowStyle Hidden
}
