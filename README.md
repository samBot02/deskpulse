# DeskPulse ✦

**A live wallpaper for Windows that shows what matters at a glance:** unread Gmail, your next Google Calendar events, weather, what's playing, your to-do list, countdowns and battery, all on an animated background that shifts colour through the day.

It's interactive, too. From the desktop you can:

- ✓ mark emails as read, or ↗ open them in Gmail
- ⏳ turn any calendar event into a countdown with one click, or ↗ open it in Google Calendar
- tick off, add and remove to-dos
- ⏮ ⏯ ⏭ control your music or video, with album art

**Make it yours:** drag the cards into any arrangement (✥ button, bottom right), choose which cards show, a fixed colour or colours that change through the day, a 12- or 24-hour clock, card size, and whether the background moves.

Everything runs on your own PC. No accounts, no cloud, no tracking.

---

## Install

**Needs:** Windows 10 or 11 (64-bit). Nothing else: Python and everything DeskPulse needs are built in.

1. Download **`DeskPulse-Setup.exe`** from the [latest release](https://github.com/samBot02/deskpulse/releases/latest).
2. Double-click it and click **Install**. No admin rights are needed.
3. The settings page opens in your browser. Connect Gmail and Google Calendar and pick your city.

Windows may show **"Windows protected your PC"** the first time, because the installer isn't code-signed yet. Click **More info**, then **Run anyway**.

The installer:

- puts DeskPulse in `%LOCALAPPDATA%\Programs\DeskPulse` and adds it to the Start menu
- starts DeskPulse the moment you sign in (you can untick this, or switch it at the bottom of the settings page). It uses a Task Scheduler task because Windows holds back apps in the Startup folder for a while after sign-in.
- installs [**Lively Wallpaper**](https://github.com/rocksdanister/lively) if needed (free and open source; it's what lets a web page be your wallpaper) and sets DeskPulse as your wallpaper. Windows may ask for permission once.

To update, download the new `DeskPulse-Setup.exe` and run it. Your settings and Gmail connection are kept. Installing over the older script-based version works too.

<details>
<summary>Install from the source code instead</summary>

Click **Code → Download ZIP**, unzip it and double-click **`install.bat`**. This uses Python on your PC (it installs Python 3.12 with winget if you don't have it) and copies the scripts to `%LOCALAPPDATA%\Programs\DeskPulse`.
</details>

## Set up

Open settings any time from the **⚙ gear** at the bottom right of the wallpaper, or search **DeskPulse** in the Start menu.

| Card | What you do in settings |
|---|---|
| **Gmail** | Create a Google **app password** (the page links straight to it), paste it in and click Connect. Needs 2-Step Verification and IMAP turned on; the page links to both. |
| **Google Calendar** | Copy your calendar's **Secret address in iCal format** (Google Calendar → Settings → your calendar → Integrate calendar) and click Add. Add as many calendars as you like. |
| **Weather** | Type your town and pick it from the list. °C or °F. Show the next hours, the next 5 days, or both. |
| **Countdowns** | Add dates, or click ⏳ on any calendar event on the wallpaper. |
| **Now playing** | Nothing to set up. Works with Spotify, YouTube in a browser, or any player that shows in Windows' media controls. Play/pause, previous and next work when the player supports them. |
| **Customize** | Turn any card on or off, pick colours, clock style, card size and background effects, and arrange the cards. You can also rearrange them right on the wallpaper: click **✥**, drag, then **Done**. |

## Privacy and security

- **Your Gmail app password** is stored in **Windows Credential Manager**, which encrypts it with your Windows account. It's never written to a file. DeskPulse only reads mail headers (sender and subject), and it marks an email as read only when you click ✓.
- **Your settings and to-do list** are kept in `%APPDATA%\DeskPulse`, never in the app folder.
- **Only your own PC can use the app:** it listens on `127.0.0.1` only, refuses requests from other websites, and checks the `Host` header so a malicious site can't use DNS tricks to read your data.
- **Network traffic** goes only to Google (Gmail over IMAP, your calendar's iCal feed), [Open-Meteo](https://open-meteo.com) for the weather in your chosen city, and GitHub twice a day to see if a new version of DeskPulse is out (it sends only the version number; you can turn this off at the bottom of the settings page).
- An app password can be revoked any time at <https://myaccount.google.com/apppasswords>. A calendar's secret address can be reset in Google Calendar.

## Uninstall

Open Windows **Settings → Apps → Installed apps**, find **DeskPulse** and click **Uninstall**. It asks whether to also delete your settings and saved Gmail password. (If you installed from the source code, double-click `uninstall.bat` in `%LOCALAPPDATA%\Programs\DeskPulse` instead.) Lively Wallpaper stays installed; remove it from Windows **Settings → Apps** if you don't need it.

## Troubleshooting

- **The wallpaper says "Waiting for DeskPulse to start…"**: open **DeskPulse** from the Start menu.
- **"Windows protected your PC" when installing:** click **More info**, then **Run anyway**. The installer isn't code-signed yet.
- **Gmail says the login was refused:** make sure you used an *app password*, not your normal password, and that IMAP is on.
- **The calendar shows nothing:** check you copied the *secret* address (it contains `private-`), not the public one. Also try a longer "Look ahead" in settings.
- **Weather or calendar shows an error right after you turn on your PC:** your internet probably wasn't connected yet. DeskPulse tries again after a minute, and refreshes as soon as your PC wakes from sleep. While it can't reach your calendar, it keeps showing the events it already had.
- **Something else is wrong:** the log at `%APPDATA%\DeskPulse\deskpulse.log` usually says why. The settings page footer shows its exact location.
- **The wallpaper isn't showing:** open Lively Wallpaper, click **+ Add wallpaper**, paste `http://127.0.0.1:8765` and set it.
- **The desktop is plain after Windows restarted itself (e.g. for an update):** Lively sometimes starts before the screen is ready and skips the wallpaper. DeskPulse notices when the wallpaper hasn't loaded a minute after start-up and asks Lively to show it again (a few tries). If it's still plain, open Lively from the tray and click DeskPulse.

## For developers

```
server.py        local backend (standard library + icalendar, recurring-ical-events, winrt) on 127.0.0.1:8765
credstore.py     Windows Credential Manager wrapper (ctypes)
web/index.html   the wallpaper
web/settings.html the settings page
lively/          tiny Lively Wallpaper project that loads the wallpaper from the backend
install.ps1      installer, uninstall.ps1 uninstaller
packaging/       DeskPulse-Setup.exe: Inno Setup script and the helper scripts it runs
.github/workflows/build.yml  builds DeskPulse.exe (PyInstaller) and the setup, checks the exe starts
```

Run from source with `start.bat` (or `pythonw server.py --open-settings`) after `pip install -r requirements.txt`. The wallpaper page reloads itself when `web/index.html` changes.

Run the tests with `python -m unittest` from the repo folder. They use a temporary data folder, so they never touch your real settings or accounts, and they also run on GitHub for every pull request.

If something isn't working, look at the log in `%APPDATA%\DeskPulse\deskpulse.log`. The settings page shows where it is.

### Releasing

Bump `VERSION` in `server.py`, commit, then push a matching tag (for example `git tag v1.2.0 && git push origin v1.2.0`). GitHub Actions builds `DeskPulse-Setup.exe` and publishes it as a release. Every pull request also gets the installer as a downloadable build artifact for testing.

## License

MIT
