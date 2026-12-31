# DeskPulse ✦

**A live wallpaper for Windows that shows what matters at a glance:** unread Gmail, your next Google Calendar events, weather, what's playing, your to-do list, countdowns and battery, all on an animated background that shifts colour through the day.

It can also bring your **Android phone** onto the desktop: its battery, signal, notifications and calls, and a button to ring it when it's lost. It works over your own Wi-Fi with the free [KDE Connect](https://kdeconnect.kde.org) app.

It's interactive, too. From the desktop you can:

- ✓ mark emails as read, or ↗ open them in Gmail
- ⏳ turn any calendar event into a countdown with one click, or ↗ open it in Google Calendar
- tick off, add and remove to-dos
- ⏮ ⏯ ⏭ control your music or video, with album art
- 📱 see your phone's notifications and dismiss them, see who's calling and silence the ringer, and 🔔 ring your phone

**Make it yours:** drag the cards into any arrangement (✥ button, bottom right), choose which cards show, a fixed colour or colours that change through the day, a 12- or 24-hour clock, card size, and whether the background moves.

Everything runs on your own PC. No accounts, no cloud, no tracking.

**Light on your PC:** the moving background is drawn 20 times a second (10 on battery), and everything stops while the wallpaper is covered: when a window fills the screen, Lively pauses the wallpaper and DeskPulse pauses its animations and live checks with it. Calendars are only read again when they change, and downloads are compressed.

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

To update, download the new `DeskPulse-Setup.exe` and run it. Your settings and Gmail connection are kept. Installing over the older script-based version works too. [CHANGES.md](CHANGES.md) lists what's new in each version.

<details>
<summary>Install from the source code instead</summary>

Click **Code → Download ZIP**, unzip it and double-click **`install.bat`**. This uses Python on your PC (it installs Python 3.12 with winget if you don't have it) and copies the scripts to `%LOCALAPPDATA%\Programs\DeskPulse`.
</details>

## Set up

Open settings any time from the **⚙ gear** at the bottom right of the wallpaper, or search **DeskPulse** in the Start menu.

| Card | What you do in settings |
|---|---|
| **Gmail** | Create a Google **app password** (the page links straight to it), paste it in and click Connect. Needs 2-Step Verification and IMAP turned on; the page links to both. |
| **Google Calendar** | Copy your calendar's **Secret address in iCal format** (Google Calendar → Settings → your calendar → Integrate calendar) and click Add. Add up to five calendars; their events show together, each event once. Choose how far ahead to look and whether the card lists 3, 5 or 8 events. |
| **Weather** | Type your town and pick it from the list. °C or °F. Show the next hours, the next 5 days, or both. |
| **Countdowns** | Add dates, or click ⏳ on any calendar event on the wallpaper. |
| **To-do list** | Nothing to set up: add, tick and remove tasks on the wallpaper. They're kept in a plain text file you can also edit, `%APPDATA%\DeskPulse\notes.txt`: one task per line, `x ` in front (or a Markdown checklist, `- [ ]` / `- [x]`) to tick it off, and lines starting with `#` are notes to yourself. |
| **Phone** | Click **Turn on the phone link**, install **KDE Connect** on your Android phone ([Google Play](https://play.google.com/store/apps/details?id=org.kde.kdeconnect_tp) or [F-Droid](https://f-droid.org/packages/org.kde.kdeconnect_tp/)), open it on the same Wi-Fi, and click **Pair**. Check both screens show the same code. The Phone card shows on the wallpaper once the link is on. See [Your phone](#your-phone). |
| **Now playing** | Nothing to set up. Works with Spotify, YouTube in a browser, or any player that shows in Windows' media controls. Play/pause, previous and next work when the player supports them. |
| **Customize** | Turn any card on or off, pick colours, clock style, card size and background effects, and arrange the cards. You can also rearrange them right on the wallpaper: click **✥**, drag, then **Done**. If everything you've switched on doesn't fit on your screen, the wallpaper shrinks a little so nothing gets cut off. |

## Your phone

DeskPulse talks to the **KDE Connect** app on your phone using KDE Connect's open protocol, so there's no extra DeskPulse app to install.

**What works now**

- 🔋 battery and charging, 📶 mobile signal and network type (5G, LTE…)
- 🔔 your phone's notifications, with app icons. Click × to dismiss one on the phone too. Settings can hide the message text if people can see your screen.
- 📞 an incoming call banner with the caller's name and photo, and a **Silence** button that stops the ringing
- **Ring** your phone at full volume, even when it's on silent
- **Ring this PC** from the KDE Connect app to find your laptop. DeskPulse plays an alarm and shows a **Stop** button.
- on a laptop, the PC's battery shows in the KDE Connect app
- 💬 **Texts:** read your conversations and send texts from the PC, with your contacts' names. Click 💬 on the phone card, or open **DeskPulse** › Settings › **Open the Phone page**. The Phone page opens in your normal browser, where typing works properly.
- ↩️ **Reply** to WhatsApp, Messages and other chat notifications from the PC, and press their buttons (like *Mark as read*). Click a notification on the wallpaper to open it.
- 📋 **Shared clipboard:** copy on the PC, paste on the phone, and the other way round. Passwords copied from password managers stay on the PC. On Android 10 and later the phone only sends its clipboard when you tap *Send clipboard* in KDE Connect.
- 📤 **Files and links both ways:** drop files on the Phone page (or click 📤 on the phone card), or right-click files in File Explorer › **Send to** › **Phone (DeskPulse)**. Share a file or link from any app on the phone to this PC: files land in your Downloads folder and links open in your browser. Text you share goes on the PC clipboard.

**Coming next:** your phone's music on the Now playing card, using the phone as a trackpad and remote, phone screen mirroring and apps in their own windows, recent photos, and Do Not Disturb.

**After pairing,** open this PC in the KDE Connect app and allow what you want to share. Notifications need the *Notification sync* permission; calls need the *Telephony integration* permissions; texts need the *SMS* plugin and its permissions; contact names need the *Contacts* plugin. Settings has switches for the shared clipboard and for opening links from the phone straight away.

## Privacy and security

- **Your Gmail app password** is stored in **Windows Credential Manager**, which encrypts it with your Windows account. It's never written to a file, and it's only sent to Gmail after DeskPulse has checked Gmail's certificate, so a hostile network (like public Wi-Fi) can't pose as Gmail to catch it. DeskPulse only reads mail headers (sender and subject), and it marks an email as read only when you click ✓.
- **Your settings and to-do list** are kept in `%APPDATA%\DeskPulse`, never in the app folder.
- **Only your own PC can use the app:** it listens on `127.0.0.1` only, refuses requests from other websites, and checks the `Host` header so a malicious site can't use DNS tricks to read your data. Its pages can't be shown inside other websites, and they only run their own built-in code, so text from an email, a calendar invite or a phone notification can never run as code.
- **Network traffic** goes only to Google (Gmail over IMAP, your calendar's iCal feed), [Open-Meteo](https://open-meteo.com) for the weather in your chosen city, and GitHub twice a day to see if a new version of DeskPulse is out (it sends only the version number; you can turn this off at the bottom of the settings page).
- **Your phone** connects straight to your PC over your own network, never through the internet. The connection is encrypted (TLS), and each side remembers the other's certificate when you pair, so nothing else can pretend to be your phone. A device you haven't paired can only ask to pair, and you have to accept it in Settings. If another device turns up with the same name while you're pairing, DeskPulse calls the pairing off, so check the codes and pair again. The phone link is off until you turn it on, and then it listens on ports 1714-1764 of your local network (the KDE Connect ports). The installer opens those only for home and work (private) networks. Notifications, texts and contacts are kept in memory and never written to disk or to the log. Files are sent only to the phone you paired (it has to show the certificate saved at pairing), and links from the phone are only opened if they're ordinary web links. Files from the phone that could run programs (like `.exe`, `.bat` or Office files with macros) are never opened for you; DeskPulse only shows them in their folder. Files from the phone are marked as downloaded, like browser downloads, so Windows checks programs before they run and Office opens documents in Protected View. The link's private key is stored encrypted in `%APPDATA%\DeskPulse`, and its password is in Windows Credential Manager.
- An app password can be revoked any time at <https://myaccount.google.com/apppasswords>. A calendar's secret address can be reset in Google Calendar.

## Uninstall

Open Windows **Settings → Apps → Installed apps**, find **DeskPulse** and click **Uninstall**. It asks whether to also delete your settings and saved Gmail password. (If you installed from the source code, double-click `uninstall.bat` in `%LOCALAPPDATA%\Programs\DeskPulse` instead.) Lively Wallpaper stays installed; remove it from Windows **Settings → Apps** if you don't need it.

## Troubleshooting

- **The wallpaper says "Waiting for DeskPulse to start…"**: open **DeskPulse** from the Start menu.
- **"Windows protected your PC" when installing:** click **More info**, then **Run anyway**. The installer isn't code-signed yet.
- **Gmail says the login was refused:** make sure you used an *app password*, not your normal password, and that IMAP is on.
- **The calendar shows nothing:** check you copied the *secret* address (it contains `private-`), not the public one. Also try a longer "Look ahead" in settings.
- **My phone doesn't show up in Settings:** both need to be on the same Wi-Fi (guest networks usually keep devices apart), with KDE Connect open on the phone. If Settings says Windows treats your network as **Public**, click **Make it Private** (only for your home Wi-Fi). If it says the firewall isn't letting your phone in, click **Allow it**. You can also tap ⋮ → **Add devices by IP** in the app and type the PC's address that Settings shows.
- **Settings says port 1716 is in use:** another KDE Connect program (like KDE Connect for Windows) is running. Close it, then turn the phone link off and on.
- **No notifications from the phone:** in the KDE Connect app, open this PC, tap **Notification sync** and give it permission.
- **No texts on the Phone page:** in the KDE Connect app, open this PC's plugin settings, turn on **SMS** and allow its permissions. Turn on **Contacts** for names instead of numbers.
- **A file doesn't arrive on the phone:** keep KDE Connect open on the phone until it's done, and check **Share and receive** is on for this PC.
- **Weather or calendar shows an error right after you turn on your PC:** your internet probably wasn't connected yet. DeskPulse tries again after a minute, and refreshes as soon as your PC wakes from sleep. While it can't reach your calendar, it keeps showing the events it already had.
- **The wallpaper uses too much of my PC (fan, battery):** turn off **Moving colours** and **Floating stars** in Settings → Customize, which leaves almost nothing to draw. In Lively's **Settings → Performance** you can also pause the wallpaper while other apps are open or the PC is on battery; DeskPulse goes quiet whenever Lively pauses it.
- **Something else is wrong:** the log at `%APPDATA%\DeskPulse\deskpulse.log` usually says why. The settings page footer shows its exact location.
- **The wallpaper isn't showing:** open Lively Wallpaper, click **+ Add wallpaper**, paste `http://127.0.0.1:8765` and set it.
- **The desktop is plain after Windows restarted itself (e.g. for an update):** Lively sometimes starts before the screen is ready and skips the wallpaper. DeskPulse notices when the wallpaper hasn't loaded a minute after start-up and asks Lively to show it again (a few tries). If it's still plain, open Lively from the tray and click DeskPulse.

## For developers

```
server.py        local backend (standard library + icalendar, recurring-ical-events, winrt) on 127.0.0.1:8765
phone.py         the phone link: KDE Connect protocol over your Wi-Fi (standard library + cryptography, zeroconf)
credstore.py     Windows Credential Manager wrapper (ctypes)
web/index.html   the wallpaper
web/settings.html the settings page
lively/          tiny Lively Wallpaper project that loads the wallpaper from the backend
install.ps1      installer, uninstall.ps1 uninstaller
packaging/       DeskPulse-Setup.exe: Inno Setup script and the helper scripts it runs
.github/workflows/build.yml  builds DeskPulse.exe (PyInstaller) and the setup, checks the exe starts
```

`python -m unittest discover -s tests -t .` tests the phone link against a pretend phone (works on any OS).

Run from source with `start.bat` (or `pythonw server.py --open-settings`) after `pip install -r requirements.txt`. The wallpaper page reloads itself when `web/index.html` changes.

Run the tests with `python -m unittest` from the repo folder. They use a temporary data folder, so they never touch your real settings or accounts, and they also run on GitHub for every pull request.

If something isn't working, look at the log in `%APPDATA%\DeskPulse\deskpulse.log`. The settings page shows where it is.

### Releasing

Bump `VERSION` in `server.py` and give the new version a `## x.y.z` section in [CHANGES.md](CHANGES.md), in plain words for people who use DeskPulse (a test fails until it's there). Commit, then push a matching tag (for example `git tag v1.2.0 && git push origin v1.2.0`), or run the **build installer** workflow by hand with **publish** ticked. GitHub Actions builds `DeskPulse-Setup.exe` and publishes it as a release whose notes are that CHANGES.md section, followed by GitHub's list of merged pull requests. Every pull request also gets the installer as a downloadable build artifact for testing.

## License

MIT
