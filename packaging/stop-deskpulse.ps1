# Stops a running DeskPulse (the exe, or the pythonw server.py of an older script install).
# Used by the DeskPulse setup before it replaces files. Keep this file ASCII-only.
Get-Process DeskPulse -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'server\.py' -and $_.CommandLine -match 'DeskPulse' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500
