# Sets DeskPulse as the wallpaper in Lively Wallpaper, installing Lively first if needed.
# The DeskPulse setup runs this after installing; "-Remove" takes the wallpaper out again on uninstall.
# Keep this file ASCII-only (Windows PowerShell 5.1 reads BOM-less files as ANSI).
param([switch]$Remove)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
$App = Split-Path -Parent $MyInvocation.MyCommand.Path
$Wp  = Join-Path $env:LOCALAPPDATA 'Lively Wallpaper\Library\wallpapers\deskpulse'

function Find-Lively {
    foreach ($p in "$env:ProgramFiles\Lively Wallpaper\Lively.exe", "$env:LOCALAPPDATA\Programs\Lively Wallpaper\Lively.exe") {
        if (Test-Path $p) { return $p }
    }
    return $null
}

$Lively = Find-Lively

if ($Remove) {
    if (Test-Path $Wp) {
        if ($Lively -and (Get-Process Lively -ErrorAction SilentlyContinue)) { & $Lively closewp --monitor -1 2>$null; Start-Sleep -Seconds 2 }
        Remove-Item $Wp -Recurse -Force -ErrorAction SilentlyContinue
    }
    exit 0
}

if (-not $Lively -and -not (Get-AppxPackage -Name '*LivelyWallpaper*' -ErrorAction SilentlyContinue)) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install -e --id rocksdanister.LivelyWallpaper --silent --accept-package-agreements --accept-source-agreements | Out-Null
        $Lively = Find-Lively
    }
}

if (-not $Lively) {
    # Lively from the Microsoft Store, or no winget: the user adds the wallpaper by hand (see README)
    exit 2
}

New-Item -ItemType Directory -Force $Wp | Out-Null
Copy-Item (Join-Path $App 'lively\*') $Wp -Recurse -Force
if (-not (Get-Process Lively -ErrorAction SilentlyContinue)) { Start-Process $Lively; Start-Sleep -Seconds 12 }
& $Lively setwp --file $Wp
exit 0
