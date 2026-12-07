# DeskPulse

A live, interactive Windows wallpaper. A small local Python server provides the data and pages, and [Lively Wallpaper](https://github.com/rocksdanister/lively) shows the page as the desktop background.

This repo is the **phone edition** (https://github.com/samBot02/deskpulse-phone): a copy of https://github.com/samBot02/deskpulse with Android phone integration added. The phone side is the stock KDE Connect app; DeskPulse speaks its open protocol. Plan, in stages: 1 pairing, battery, signal, notifications, calls, ring (done); 2 SMS, notification replies, clipboard, files/links (done); 3 phone media, phone as trackpad/remote; 4 screen mirroring and app windows (scrcpy over wireless ADB), photos, files; 5 Do Not Disturb, hotspot join.

## Layout
- `server.py`: the whole backend. It's an HTTP server on `127.0.0.1:8765` with background pollers for Gmail (IMAP), weather (Open-Meteo), calendar (iCal), system stats (ctypes) and media (winrt). It serves `web/`, `/settings`, `/api/state` and the POST `/api/*` actions.
- `phone.py`: the phone link. It runs its own asyncio loop in a thread: UDP discovery on 1716 (plus mDNS via zeroconf), a TCP server on the first free port in 1716-1764, TLS with self-signed certificates pinned at pairing, and KDE Connect packets. It also keeps texts and contacts (in memory), sends and receives files on extra TLS connections (payload ports 1739-1764, one file at a time), and handles clipboard and link packets. No Windows-only code, so it's testable anywhere. `server.py` owns its settings, the "ring this PC" sound, the Windows clipboard watcher (`Clipboard`), the Downloads folder, the Windows network fixes (`phone_*` functions), chunked uploads from the Phone page (`phone_upload`, temp files in `%TEMP%\DeskPulse-outbox`), and Explorer's Send to (`--send-to-phone`, authorised by a random key in `%APPDATA%\DeskPulse\sendto.key` that's rewritten at every start). It serves `/phone`, `/api/phone`, `/api/phone-upload`, `/api/phone-page`, `/api/phone-contacts` and `/api/phone-icon`.
- `tests/`: `python -m unittest discover -s tests -t .` runs the phone link against `tests/fakephone.py`, a pretend phone that plays the Android app's side (TCP client, TLS server, protocol 8).
- `credstore.py`: Windows Credential Manager wrapper (ctypes). The Gmail app password lives under the target `DeskPulse:gmail` and migrates automatically from the old name `UnreadWallpaper:gmail`.
- `web/index.html`: the wallpaper, a single file with inline CSS and JS and no build step. It polls `/api/state` every 3 s and reloads itself when its own file changes (`page_version`).
- `web/settings.html`: the settings page. It opens in the user's normal browser, because typing inside the wallpaper is unreliable.
- `web/phone.html`: the Phone page (`/phone`): texts, notification replies, files and links. Also opens in the normal browser; the wallpaper opens it with `/api/phone` `{action: "open", view}` (`#messages`, `#notifications`, `#files`, `#t=<thread>`, `#n=<notification id>`).
- `lively/`: a tiny Lively project whose `index.html` waits for the server, then redirects to it.
- `install.ps1` / `install.bat`, `uninstall.ps1` / `uninstall.bat`: the installer and uninstaller. Keep them ASCII-only, because Windows PowerShell 5.1 reads BOM-less files as ANSI.

## Where things live on a user's PC
- App: `%LOCALAPPDATA%\Programs\DeskPulse` (a copy made by the installer)
- User data: `%APPDATA%\DeskPulse\config.json` and `notes.txt`. Never in the repo folder. Both are gitignored.
- Phone link: `%APPDATA%\DeskPulse\phone.json` (this PC's device id and the paired phones' certificates), `phone-cert.pem`, and `phone-key.pem` (encrypted; its password is in Credential Manager under `DeskPulse:phone-key`). Firewall rules named `DeskPulse phone link (TCP)` / `(UDP)`, ports 1714-1764, Private and Domain profiles only.
- Startup: a `DeskPulse.lnk` shortcut in the Startup folder and one in the Start menu (the Start menu one passes `--open-settings`)

## Working on it
- The running wallpaper uses the **installed copy**, not this folder. After editing, copy the changed files to `%LOCALAPPDATA%\Programs\DeskPulse`, then restart the server. To restart, stop the `pythonw.exe` whose command line contains `server.py` and start `pythonw "%LOCALAPPDATA%\Programs\DeskPulse\server.py"`. Changes to `web/index.html` alone need no restart, because the wallpaper reloads itself.
- Dev run from source: `start.bat`, or `pythonw server.py --open-settings`. It needs `pip install -r requirements.txt`.
- Test in the browser at `http://127.0.0.1:8765/`, `/settings` and `/phone`. The desktop is about 1536×864 CSS px, so check layouts at that size.
- Don't press media controls, mark emails read or similar while testing on the owner's machine without asking, because they act on real accounts and playback. If a test changes settings, restore them afterwards. The same goes for the phone: don't ring it, dismiss its notifications, send texts or replies, press notification buttons, send it files or unpair it without asking.
- Protocol facts that are easy to get wrong: the side that *accepts* the TCP connection is the TLS *client*. DeskPulse never dials a phone for the main connection: when it hears a phone's UDP identity it answers with its own identity by unicast UDP, and the phone connects. Protocol 8 sends identities again inside TLS, checks the certificate CN equals the device id, and puts a `timestamp` in pair requests; the pairing code is the first 8 hex chars of SHA-256(larger public key DER + smaller + timestamp). Payloads (icons) come over a second TLS connection where the phone is the TLS server.

## Security rules (keep these)
- Bind the HTTP server to `127.0.0.1` only. `_host_ok()` rejects any Host header other than `127.0.0.1:port` or `localhost:port` (DNS-rebinding protection).
- Never add `Access-Control-Allow-Origin`.
- Every POST must carry the `X-Wallpaper: 1` header and a JSON content type, and be on the path allow-list in `do_POST`. Validate all input server-side (see `save_settings`, `clean_layout`).
- Gmail and calendar actions only work on items currently shown on the wallpaper (`_preview`, `_event`). URLs opened with `os.startfile` are always built by the server, never taken from the request.
- The phone link is the only thing that listens on the network, and only when the user turns it on. Keep it that way: unpaired devices may only send `kdeconnect.pair`; everything else is dropped until the user accepts in Settings. A paired device whose certificate doesn't match the saved one is disconnected. Phone actions from the pages only touch items the phone sent (notification ids in the current list, known device ids). Text from the phone is shown with `esc()`, icons are served only if they are PNG/JPEG/GIF, and notification, text and contact contents stay in memory, never in files or logs (the log may say a file arrived, not its name). Files from the phone get `safe_filename()` names in Downloads, are never overwritten, and types in `RISKY_EXT` are only shown in Explorer, never opened. Links from the phone are opened only if `web_url()` accepts them (http/https). Files go to the phone only on a payload port whose TLS client shows the pinned certificate from the phone's address. `send_paths` (local file paths) needs the Send to key.
- Never write the app password to a file. Never commit `config.json`, `notes.txt`, emails, calendar URLs (`private-…`) or other personal data. Scan before pushing.

## Config keys (`config.json`)
`name`, `gmail{address,query,previews}`, `weather{city,place,latitude,longitude,units}`, `calendar{ical_urls,days_ahead}`, `countdowns[{label,date,time?}]`, `phone{enabled,hide_text,clipboard,open_links}`, `widgets{clock,quote,weather,countdown,gmail,calendar,media,todo,system,phone}`, `look{theme,clock,seconds,aurora,particles,size}`, `layout` (3 column lists of card keys), `port`, `poll_seconds`. Defaults live in `DEFAULT_CONFIG`; `load_config()` merges dicts one level deep.

## Commits
Make small, descriptive commits and push to `origin`. Phone features go in stages, each on a branch with a pull request into `main`. Update `README.md` when a feature changes something users see.
