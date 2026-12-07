# DeskPulse installer for Windows 10/11.
# Run by double-clicking install.bat (or: powershell -ExecutionPolicy Bypass -File install.ps1)
#
# What it does:
#   1. Makes sure Python 3.10+ is installed (installs Python 3.12 with winget if not)
#   2. Installs the Python packages DeskPulse needs (calendar + now-playing support)
#   3. Copies DeskPulse to %LOCALAPPDATA%\Programs\DeskPulse
#   4. Adds DeskPulse to the Start menu, starts it as soon as you sign in (a Task Scheduler task), and lets
#      your phone through Windows Firewall on home (private) networks, for the phone link
#   5. Installs Lively Wallpaper (free, open source) if needed and sets DeskPulse as your wallpaper
#   6. Opens the settings page so you can connect Gmail, Google Calendar and your city

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Src      = $PSScriptRoot
$AppName  = 'DeskPulse'
$Dest     = Join-Path $env:LOCALAPPDATA "Programs\$AppName"
$DataDir  = Join-Path $env:APPDATA $AppName
$Port     = 8765

function Step($t)  { Write-Host "`n==> $t" -ForegroundColor Cyan }
function Ok($t)    { Write-Host "    $t" -ForegroundColor Green }
function Warn($t)  { Write-Host "    $t" -ForegroundColor Yellow }
function Have-Winget { [bool](Get-Command winget -ErrorAction SilentlyContinue) }

Write-Host ""
Write-Host "  DeskPulse installer" -ForegroundColor Magenta
Write-Host "  A live wallpaper with Gmail, Google Calendar, weather, music, to-dos and more."

# ---------------------------------------------------------------- 1. Python
Step "Checking Python"
function Find-Python {
    $cands = @()
    foreach ($cmd in 'py', 'python') {
        $c = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($c -and $c.Source -notlike '*WindowsApps*') { $cands += $c.Source }
    }
    $cands += Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue |
              Sort-Object FullName -Descending | ForEach-Object FullName
    foreach ($exe in $cands) {
        try {
            $pyArgs = if ($exe -like '*\py.exe') { @('-3', '-c') } else { @('-c') }
            $out = & $exe @pyArgs 'import sys; print(sys.executable); print(sys.version_info >= (3, 10))' 2>$null
            if ($LASTEXITCODE -eq 0 -and $out[-1] -eq 'True') { return $out[0] }
        } catch {}
    }
    return $null
}
$Python = Find-Python
if (-not $Python) {
    if (-not (Have-Winget)) { throw "Python 3.10+ is needed. Install it from https://www.python.org/downloads/ (tick 'Add to PATH'), then run this installer again." }
    Warn "Python not found - installing Python 3.12 (this can take a few minutes)..."
    winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Null
    $Python = Find-Python
    if (-not $Python) { throw "Python was installed but can't be found yet. Close this window and run the installer again." }
}
$PythonW = Join-Path (Split-Path $Python) 'pythonw.exe'
Ok "Using $Python"

# ---------------------------------------------------------------- 2. packages
Step "Installing Python packages"
& $Python -m pip install --user --quiet --disable-pip-version-check --no-warn-script-location -r (Join-Path $Src 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw "pip couldn't install the packages. Check your internet connection and try again." }
Ok "Done"

# ---------------------------------------------------------------- 3. copy app
Step "Installing DeskPulse to $Dest"
# stop a running copy so its files can be replaced
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'server\.py' -and ($_.CommandLine -like "*$Dest*" -or $_.CommandLine -like "*$Src*") } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500
if ((Resolve-Path $Src).Path -ne $Dest) {
    New-Item -ItemType Directory -Force $Dest | Out-Null
    foreach ($item in 'server.py', 'credstore.py', 'phone.py', 'requirements.txt', 'uninstall.ps1', 'uninstall.bat', 'web', 'lively', 'LICENSE', 'README.md') {
        $p = Join-Path $Src $item
        if (Test-Path $p) { Copy-Item $p $Dest -Recurse -Force }
    }
}
# settings from an older copy that kept them next to server.py
New-Item -ItemType Directory -Force $DataDir | Out-Null
foreach ($f in 'config.json', 'notes.txt') {
    $old = Join-Path $Src $f; $new = Join-Path $DataDir $f
    if ((Test-Path $old) -and -not (Test-Path $new)) { Move-Item $old $new; Ok "Moved your existing $f to $DataDir" }
}
Ok "Done"

# ---------------------------------------------------------------- 4. shortcuts
Step "Adding a Start menu shortcut and starting DeskPulse at sign-in"
$ws = New-Object -ComObject WScript.Shell
function New-Shortcut($path, $argsLine, $desc) {
    $s = $ws.CreateShortcut($path)
    $s.TargetPath = $PythonW
    $s.Arguments = $argsLine
    $s.WorkingDirectory = $Dest
    $s.Description = $desc
    $s.IconLocation = "$env:SystemRoot\System32\imageres.dll,186"
    $s.Save()
}
$startup = [Environment]::GetFolderPath('Startup')
$programs = [Environment]::GetFolderPath('Programs')
Remove-Item (Join-Path $startup 'Unread Wallpaper.lnk') -ErrorAction SilentlyContinue   # older version
New-Shortcut (Join-Path $programs "$AppName.lnk") "`"$Dest\server.py`" --open-settings" 'DeskPulse settings'
# Explorer's right-click "Send to" menu: sends the chosen files to your paired phone
New-Shortcut (Join-Path ([Environment]::GetFolderPath('SendTo')) "Phone ($AppName).lnk") "`"$Dest\server.py`" --send-to-phone" 'Send to your phone with DeskPulse'
# a sign-in task starts right away (the Startup folder waits a while); it falls back to a Startup shortcut itself
$auto = Start-Process $PythonW -ArgumentList "`"$Dest\server.py`" --autostart on" -WorkingDirectory $Dest -Wait -PassThru
if ($auto.ExitCode -eq 0) {
    Ok "DeskPulse will start as soon as you sign in. Find 'DeskPulse' in the Start menu to open settings."
} else {
    Warn "Couldn't set DeskPulse to start at sign-in (details in $DataDir\deskpulse.log)."
}

# ---------------------------------------------------------------- firewall (phone link)
# The phone link talks to the KDE Connect app on your phone over your own Wi-Fi (ports 1714-1764).
# Allow that on home/work (private) networks only. Also remove any block rule Windows made for this
# Python if someone clicked Cancel on a firewall prompt before. This needs admin rights once.
Step "Letting your phone reach DeskPulse through Windows Firewall"
if (Get-NetFirewallRule -DisplayName 'DeskPulse phone link*' -ErrorAction SilentlyContinue) {
    Ok "Already allowed"
} else {
    $py = $PythonW.Replace("'", "''")
    $fw = "`$py = '$py'; " +
          "Get-NetFirewallRule -DisplayName 'DeskPulse phone link*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule; " +
          "New-NetFirewallRule -DisplayName 'DeskPulse phone link (TCP)' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 1714-1764 -Profile Private,Domain | Out-Null; " +
          "New-NetFirewallRule -DisplayName 'DeskPulse phone link (UDP)' -Direction Inbound -Action Allow -Protocol UDP -LocalPort 1714-1764 -Profile Private,Domain | Out-Null; " +
          "Get-NetFirewallApplicationFilter -Program `$py -ErrorAction SilentlyContinue | Get-NetFirewallRule | " +
          "Where-Object { `$_.Direction -eq 'Inbound' -and `$_.Action -eq 'Block' } | Remove-NetFirewallRule"
    $enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($fw))
    Warn "Windows will ask for permission once - click Yes. (Skip it if you won't connect a phone.)"
    try {
        Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile', '-EncodedCommand', $enc
    } catch {}
    if (Get-NetFirewallRule -DisplayName 'DeskPulse phone link*' -ErrorAction SilentlyContinue) {
        Ok "Done (home and work networks only)"
    } else {
        Warn "Skipped. You can allow it later in Settings > Phone."
    }
}

# ---------------------------------------------------------------- start it
Step "Starting DeskPulse"
Start-Process $PythonW -ArgumentList "`"$Dest\server.py`"" -WorkingDirectory $Dest
$up = $false
foreach ($i in 1..20) {
    Start-Sleep -Milliseconds 500
    try { Invoke-WebRequest "http://127.0.0.1:$Port/api/state" -UseBasicParsing -TimeoutSec 2 | Out-Null; $up = $true; break } catch {}
}
if ($up) { Ok "Running at http://127.0.0.1:$Port" } else { Warn "DeskPulse didn't answer yet - it may still be starting." }

# ---------------------------------------------------------------- 5. Lively Wallpaper
Step "Setting up Lively Wallpaper"
function Find-Lively {
    foreach ($p in "$env:ProgramFiles\Lively Wallpaper\Lively.exe", "$env:LOCALAPPDATA\Programs\Lively Wallpaper\Lively.exe") {
        if (Test-Path $p) { return $p }
    }
    return $null
}
$Lively = Find-Lively
$storeLively = Get-AppxPackage -Name '*LivelyWallpaper*' -ErrorAction SilentlyContinue
if (-not $Lively -and -not $storeLively) {
    if (Have-Winget) {
        Warn "Installing Lively Wallpaper (free, open source). Windows may ask for permission - click Yes."
        winget install -e --id rocksdanister.LivelyWallpaper --silent --accept-package-agreements --accept-source-agreements | Out-Null
        $Lively = Find-Lively
    }
}
$wpDone = $false
if ($Lively) {
    $lib = Join-Path $env:LOCALAPPDATA 'Lively Wallpaper\Library\wallpapers'
    $wp  = Join-Path $lib 'deskpulse'
    New-Item -ItemType Directory -Force $wp | Out-Null
    Copy-Item (Join-Path $Dest 'lively\*') $wp -Recurse -Force
    if (-not (Get-Process Lively -ErrorAction SilentlyContinue)) { Start-Process $Lively; Start-Sleep -Seconds 12 }
    & $Lively setwp --file $wp
    Start-Sleep -Seconds 3
    $wpDone = $true
    Ok "DeskPulse is now your wallpaper."
} else {
    Warn "Couldn't set the wallpaper automatically."
    Warn "Install Lively Wallpaper (https://www.rocksdanister.com/lively/), click '+ Add wallpaper',"
    Warn "paste http://127.0.0.1:$Port and set it as your wallpaper."
}

# ---------------------------------------------------------------- 6. settings
Step "Opening settings"
Start-Process "http://127.0.0.1:$Port/settings"
Write-Host ""
Write-Host "  All done!" -ForegroundColor Green
Write-Host "  Connect Gmail, Google Calendar, your city and your phone in the settings page that just opened."
Write-Host "  Open it again any time from the gear on the wallpaper, or 'DeskPulse' in the Start menu."
Write-Host "  To uninstall: run uninstall.bat in $Dest"
Write-Host ""
