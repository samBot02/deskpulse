# DeskPulse

A live, interactive Windows wallpaper. A small local Python server provides the data and pages, and [Lively Wallpaper](https://github.com/rocksdanister/lively) shows the page as the desktop background. Public repo: https://github.com/samBot02/deskpulse

## Layout
- `server.py`: the whole backend. It's an HTTP server on `127.0.0.1:8765` with background pollers for Gmail (IMAP), weather (Open-Meteo), calendar (iCal), system stats (ctypes) and media (winrt). It serves `web/`, `/settings`, `/api/state` and the POST `/api/*` actions.
- `credstore.py`: Windows Credential Manager wrapper (ctypes). The Gmail app password lives under the target `DeskPulse:gmail` and migrates automatically from the old name `UnreadWallpaper:gmail`.
- `web/index.html`: the wallpaper, a single file with inline CSS and JS and no build step. It polls `/api/state` every 3 s and reloads itself when its own file changes (`page_version`).
- `web/settings.html`: the settings page. It opens in the user's normal browser, because typing inside the wallpaper is unreliable.
- `lively/`: a tiny Lively project whose `index.html` waits for the server, then redirects to it.
- `packaging/`: the Inno Setup script for `DeskPulse-Setup.exe` (per-user, no admin), plus `setup-lively.ps1` (sets the wallpaper, `-Remove` on uninstall) and `stop-deskpulse.ps1`. `.github/workflows/build.yml` builds the exe with PyInstaller, self-tests it (`DeskPulse.exe --self-test`) and publishes a release on a `v*` tag that matches `VERSION`. When frozen, `HERE` is PyInstaller's `_MEIPASS`. This is the main way users install.
- `install.ps1` / `install.bat` (install from source), `uninstall.ps1` / `uninstall.bat`: the installer and uninstaller. Keep them ASCII-only, because Windows PowerShell 5.1 reads BOM-less files as ANSI.

## Where things live on a user's PC
- App: `%LOCALAPPDATA%\Programs\DeskPulse` (a copy made by the installer)
- User data: `%APPDATA%\DeskPulse\config.json` and `notes.txt`. Never in the repo folder. Both are gitignored.
- Startup: a Task Scheduler task named `DeskPulse` that runs `DeskPulse.exe --at-sign-in` at the user's sign-in (`set_autostart` in `server.py`; the installers call `--autostart on|off`). If Windows refuses the task, a `DeskPulse.lnk` in the Startup folder is used instead. The Start menu shortcut passes `--open-settings`.
- Lively: `%LOCALAPPDATA%\Lively Wallpaper` (`WallpaperLayout.json`, `logs\`). If the wallpaper page hasn't loaded 1, 3 or 10 minutes after start-up, `watch_wallpaper` asks Lively to show it again (Lively skips it when the screen isn't ready at boot).

## Working on it
- The running wallpaper uses the **installed copy**, not this folder. After editing, copy the changed files to `%LOCALAPPDATA%\Programs\DeskPulse`, then restart the server. To restart, stop the `pythonw.exe` whose command line contains `server.py` and start `pythonw "%LOCALAPPDATA%\Programs\DeskPulse\server.py"`. Changes to `web/index.html` alone need no restart, because the wallpaper reloads itself.
- Dev run from source: `start.bat`, or `pythonw server.py --open-settings`. It needs `pip install -r requirements.txt`.
- Run `python -m unittest` before committing. The tests use a temp data folder and run on Linux too (Windows-only parts are guarded by `IS_WINDOWS`), and GitHub Actions runs them on Windows and Linux.
- Errors and problems are logged to `%APPDATA%\DeskPulse\deskpulse.log` (rotating, about 0.5 MB).
- Test in the browser at `http://127.0.0.1:8765/` and `/settings`. The desktop is about 1536×864 CSS px, so check layouts at that size.
- Don't press media controls, mark emails read or similar while testing on the owner's machine without asking, because they act on real accounts and playback. If a test changes settings, restore them afterwards.

## Security rules (keep these)
- Bind to `127.0.0.1` only. `_host_ok()` rejects any Host header other than `127.0.0.1:port` or `localhost:port` (DNS-rebinding protection).
- Never add `Access-Control-Allow-Origin`.
- Every POST must carry the `X-Wallpaper: 1` header and a JSON content type, and be on the path allow-list in `do_POST`. Validate all input server-side (see `save_settings`, `clean_layout`).
- Gmail and calendar actions only work on items currently shown on the wallpaper (`_preview`, `_event`). URLs opened with `os.startfile` are always built by the server, never taken from the request.
- Never write the app password to a file. Never commit `config.json`, `notes.txt`, emails, calendar URLs (`private-…`) or other personal data. Scan before pushing.

## Config keys (`config.json`)
`name`, `gmail{address,query,previews}`, `weather{city,place,latitude,longitude,units}`, `calendar{ical_urls,days_ahead}`, `countdowns[{label,date,time?}]`, `widgets{clock,quote,weather,countdown,gmail,calendar,media,todo,system}`, `look{theme,clock,seconds,aurora,particles,size,forecast}`, `layout` (3 column lists of card keys), `port`, `poll_seconds`, `check_updates` (GitHub releases check every 12 h; result in `state["update"]`). Defaults live in `DEFAULT_CONFIG`; `load_config()` merges dicts one level deep.

## Commits
Make small, descriptive commits on `main` and push to `origin`. Update `README.md` when a feature changes something users see.
