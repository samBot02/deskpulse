"""
DeskPulse - local backend for the live wallpaper.

Serves the wallpaper on http://127.0.0.1:8765, the settings page on /settings, and data at /api/state:
  * Gmail      unread count + latest 3 unread (sender, subject) over IMAP, read-only
  * Weather    Open-Meteo (free, no key) for the city chosen in settings
  * Calendar   next events from Google Calendar's secret iCal address(es)
  * System     battery, CPU, RAM, disk (Windows APIs, nothing leaves the PC)
  * Media      what is playing in Spotify / browser / any app (Windows media controls)
  * Notes      the to-do list
  * Countdowns
  * Phone      your Android phone over your own Wi-Fi (phone.py): battery, notifications and replies,
               calls, texts, a shared clipboard, and files and links both ways

Your settings and to-do list live in %APPDATA%/DeskPulse (never in this folder), and the
Gmail app password lives in Windows Credential Manager.

Run with:  pythonw server.py   (no console window)
"""

import asyncio
import base64
import ctypes
import ctypes.wintypes as wt
import email
import hashlib
import imaplib
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import credstore
import phone

APP_NAME = "DeskPulse"
VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.environ.get("APPDATA") or HERE, APP_NAME)
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
NOTES_PATH = os.path.join(DATA_DIR, "notes.txt")
WEB_DIR = os.path.join(HERE, "web")
STARTER_NOTES = """# Your DeskPulse to-do list. Edit it on the wallpaper, or here (one task per line).
# Start a line with "x " to tick it off. Lines starting with # are ignored.
Click a task on the wallpaper to tick it off
Open Settings (the gear, bottom right) to connect Gmail and your calendar
"""

DEFAULT_CONFIG = {
    "port": 8765,
    "poll_seconds": 30,
    "gmail": {"address": "","query": "in:inbox is:unread category:primary", "previews": 3},
    "weather": {"city": "", "units": "celsius"},
    "calendar": {"ical_urls": [], "days_ahead": 30},
    "countdowns": [],
    "name": "",
    # the phone link (phone.py) stays off until it's turned on in Settings
    "phone": {"enabled": False, "hide_text": False, "clipboard": True, "open_links": True},
    # which cards show on the wallpaper
    "widgets": {"clock": True, "quote": True, "weather": True, "countdown": True, "gmail": True,
                "calendar": True, "media": True, "todo": True, "system": True, "phone": True},
    # how it looks
    "look": {"theme": "auto", "clock": "auto", "seconds": False, "aurora": True, "particles": True, "size": "normal"},
}
WIDGET_KEYS = tuple(DEFAULT_CONFIG["widgets"])
# the movable cards, and the default order: one list per column, top to bottom
CARD_KEYS = ("weather", "countdown", "phone", "gmail", "calendar", "media", "todo", "system")
DEFAULT_LAYOUT = [["weather", "countdown", "phone"], ["gmail", "calendar"], ["media", "todo", "system"]]
DEFAULT_CONFIG["layout"] = DEFAULT_LAYOUT


def clean_layout(layout):
    """Exactly 3 columns; every card exactly once (unknown ones dropped, missing ones added back)."""
    cols, seen = [], set()
    for col in (layout if isinstance(layout, list) else [])[:3]:
        keep = []
        for k in (col if isinstance(col, list) else []):
            if k in CARD_KEYS and k not in seen:
                keep.append(k)
                seen.add(k)
        cols.append(keep)
    while len(cols) < 3:
        cols.append([])
    for k in CARD_KEYS:
        if k not in seen:
            home = next(i for i, c in enumerate(DEFAULT_LAYOUT) if k in c)
            cols[home].append(k)
    return cols
LOOK_CHOICES = {"theme": ("auto", "night", "dawn", "day", "dusk"), "clock": ("auto", "12", "24"),
                "size": ("compact", "normal", "large")}

state = {
    "gmail": None, "gmail_preview": [], "weather": None, "events": [],
    "system": None, "media": None, "notes": [], "countdowns": [], "name": "",
    "errors": {}, "updated": None,
}
lock = threading.Lock()


def init_data():
    """Create the data folder. Returns True on a brand-new install (no settings yet)."""
    os.makedirs(DATA_DIR, exist_ok=True)
    # older versions kept these next to server.py: move them out of the code folder
    for name in ("config.json", "notes.txt"):
        old, new = os.path.join(HERE, name), os.path.join(DATA_DIR, name)
        if os.path.exists(old) and not os.path.exists(new):
            shutil.move(old, new)
    first_run = not os.path.exists(CONFIG_PATH)
    if first_run:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
            f.write("\n")
    if not os.path.exists(NOTES_PATH):
        with open(NOTES_PATH, "w", encoding="utf-8") as f:
            f.write(STARTER_NOTES)
    return first_run


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            user = json.load(f)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def set_state(**kw):
    with lock:
        state.update(kw)
        state["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")


def set_error(key, msg):
    with lock:
        if msg:
            state["errors"][key] = msg
        else:
            state["errors"].pop(key, None)


def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "unread-wallpaper"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


# ---------------------------------------------------------------- window titles
user32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def window_titles():
    titles = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                titles.append(buf.value)
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return titles


# ------------------------------------------------------------------------ gmail
def _dec(s):
    try:
        return str(make_header(decode_header(s or ""))).strip()
    except Exception:
        return (s or "").strip()


def gmail_credentials(g):
    """Address + app password. The password lives in Windows Credential Manager.
    If one is typed into config.json, it is moved there and blanked in the file."""
    pw = (g.get("app_password") or "").strip()
    if pw:
        credstore.save(g.get("address", ""), pw)
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            raw.setdefault("gmail", {})["app_password"] = ""
            tmp = CONFIG_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(raw, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, CONFIG_PATH)
        except Exception as e:
            set_error("config", f"saved password to Credential Manager but could not blank config.json: {e}")
    user, stored = credstore.load()
    address = g.get("address") or user or ""
    return address, stored


def _imap_login(address, password, readonly=True):
    m = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=20)
    m.login(address, password.replace(" ", ""))
    m.select("INBOX", readonly=readonly)  # read-only while polling: nothing gets marked as read
    return m


def _logout(m):
    try:
        m.logout()
    except Exception:
        pass


def gmail_imap(address, password, g):
    m = _imap_login(address, password)
    try:
        q = (g.get("query") or "in:inbox is:unread").replace('"', "")
        typ, data = m.uid("SEARCH", "X-GM-RAW", f'"{q}"')
        if typ != "OK":
            typ, data = m.uid("SEARCH", "UNSEEN")
        uids = data[0].split() if data and data[0] else []
        previews = []
        for uid in reversed(uids[-int(g.get("previews", 3)):]):
            typ, msg = m.uid("FETCH", uid, "(X-GM-THRID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            if typ != "OK" or not msg or not isinstance(msg[0], tuple):
                continue
            thr = re.search(rb"X-GM-THRID (\d+)", msg[0][0])
            h = email.message_from_bytes(msg[0][1])
            name, addr = parseaddr(_dec(h.get("From")))
            previews.append({"uid": uid.decode(), "thread": format(int(thr.group(1)), "x") if thr else "",
                             "from": name or addr, "subject": _dec(h.get("Subject")) or "(no subject)"})
        return len(uids), previews
    finally:
        _logout(m)


def _preview(uid):
    with lock:
        return next((p for p in state.get("gmail_preview") or [] if p["uid"] == str(uid)), None)


def gmail_mark_read(uid):
    """Mark one of the emails shown on the wallpaper as read, then refresh the count."""
    if not _preview(uid):
        raise ValueError("that email isn't on the wallpaper any more")
    cfg = load_config()
    address, password = gmail_credentials(cfg["gmail"])
    m = _imap_login(address, password, readonly=False)
    try:
        typ, _ = m.uid("STORE", str(uid), "+FLAGS", "(\\Seen)")
        if typ != "OK":
            raise RuntimeError("Gmail didn't accept the change")
    finally:
        _logout(m)
    poll_gmail(cfg)


def gmail_open(uid):
    """Open one of the emails shown on the wallpaper in the default browser."""
    p = _preview(uid)
    if not p or not re.fullmatch(r"[0-9a-f]+", p.get("thread") or ""):
        raise ValueError("that email isn't on the wallpaper any more")
    address = load_config()["gmail"].get("address", "")
    url = "https://mail.google.com/mail/?authuser=" + urllib.parse.quote(address) + "#all/" + p["thread"]
    os.startfile(url)


# --------------------------------------------------- calendar + countdown actions
config_lock = threading.Lock()


def update_config(fn):
    """Load config.json, let fn change the dict, write it back atomically."""
    with config_lock:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        fn(raw)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, CONFIG_PATH)
        return raw


def _event(event_id):
    with lock:
        ev = next((e for e in state.get("events") or [] if e.get("id") == event_id), None)
    if not ev:
        raise ValueError("that event isn't on the wallpaper any more")
    return ev


def calendar_open(event_id=None):
    """Open Google Calendar in the browser, on the event's day if one is given."""
    address = urllib.parse.quote(load_config()["gmail"].get("address", ""))
    url = "https://calendar.google.com/calendar/r"
    if event_id:
        d = datetime.fromisoformat(_event(event_id)["start"])
        url += f"/day/{d.year}/{d.month}/{d.day}"
    os.startfile(url + (f"?authuser={address}" if address else ""))


def countdown_from_event(event_id):
    ev = _event(event_id)
    d = datetime.fromisoformat(ev["start"])
    item = {"label": ev["title"][:80], "date": d.strftime("%Y-%m-%d")}
    if not ev["all_day"]:
        item["time"] = d.strftime("%H:%M")

    def add(cfg):
        cds = cfg.setdefault("countdowns", [])
        if any(c.get("label") == item["label"] and c.get("date") == item["date"] for c in cds):
            return
        cds.append(item)
    return update_config(add)["countdowns"]


def countdown_remove(label, date_):
    def rm(cfg):
        cds = cfg.get("countdowns", [])
        cfg["countdowns"] = [c for c in cds if not (c.get("label") == label and c.get("date") == date_)]
    return update_config(rm)["countdowns"]


def poll_gmail(cfg):
    g = cfg["gmail"]
    address, password = gmail_credentials(g)
    if address and password:
        try:
            n, previews = gmail_imap(address, password, g)
            set_state(gmail=n, gmail_preview=previews)
            set_error("gmail", None)
            return
        except Exception as e:
            set_error("gmail", f"IMAP: {e}")
    # fallback: an open Gmail tab's title, e.g. "Inbox (12) - you@gmail.com - Gmail"
    n = None
    for t in window_titles():
        if "gmail" in t.lower():
            m = re.search(r"\((\d+)\)", t)
            n = int(m.group(1)) if m else (n or 0)
    set_state(gmail=n, gmail_preview=[])


# ---------------------------------------------------------------------- weather
WMO = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Cloudy", 45: "Fog", 48: "Fog",
       51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
       61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
       71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Showers", 81: "Showers",
       82: "Heavy showers", 85: "Snow showers", 86: "Snow showers", 95: "Thunderstorm", 96: "Thunderstorm",
       99: "Thunderstorm"}
_geo_cache = {}


def poll_weather(cfg):
    w = cfg["weather"]
    city = (w.get("city") or "").strip()
    if not city and not (w.get("latitude") and w.get("longitude")):
        set_state(weather=None)
        return
    try:
        if w.get("latitude") and w.get("longitude"):
            lat, lon, place = w["latitude"], w["longitude"], w.get("place") or city.split(",")[0] or "Here"
        else:
            if city not in _geo_cache:
                r = http_json("https://geocoding-api.open-meteo.com/v1/search?count=1&name="
                              + urllib.parse.quote(city.split(",")[0]))
                if not r.get("results"):
                    raise ValueError(f"city not found: {city}")
                _geo_cache[city] = r["results"][0]
            loc = _geo_cache[city]
            lat, lon, place = loc["latitude"], loc["longitude"], loc["name"]
        unit = "fahrenheit" if str(w.get("units", "")).lower().startswith("f") else "celsius"
        d = http_json(
            "https://api.open-meteo.com/v1/forecast?"
            f"latitude={lat}&longitude={lon}&timezone=auto&forecast_days=2&temperature_unit={unit}"
            "&current=temperature_2m,apparent_temperature,weather_code,is_day,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max,sunrise,sunset"
            "&hourly=temperature_2m,weather_code,precipitation_probability"
        )
        cur, daily, hourly = d["current"], d["daily"], d["hourly"]
        now_h = cur["time"][:13]
        start = next((i for i, t in enumerate(hourly["time"]) if t[:13] >= now_h), 0)
        hours = [{"time": hourly["time"][i][11:16], "temp": round(hourly["temperature_2m"][i]),
                  "code": hourly["weather_code"][i], "rain": hourly["precipitation_probability"][i]}
                 for i in range(start + 1, min(start + 16, len(hourly["time"])), 3)]
        set_state(weather={
            "place": place, "unit": "°F" if unit == "fahrenheit" else "°C",
            "temp": round(cur["temperature_2m"]), "feels": round(cur["apparent_temperature"]),
            "code": cur["weather_code"], "text": WMO.get(cur["weather_code"], ""), "is_day": cur["is_day"],
            "wind": round(cur["wind_speed_10m"]),
            "high": round(daily["temperature_2m_max"][0]), "low": round(daily["temperature_2m_min"][0]),
            "rain": daily["precipitation_probability_max"][0],
            "sunrise": daily["sunrise"][0][11:16], "sunset": daily["sunset"][0][11:16],
            "hours": hours,
        })
        set_error("weather", None)
    except Exception as e:
        set_error("weather", str(e))


# --------------------------------------------------------------------- calendar
def poll_calendar(cfg):
    c = cfg["calendar"]
    urls = [u for u in (c.get("ical_urls") or []) if u]
    if not urls:
        set_state(events=[])
        return
    try:
        import icalendar
        import recurring_ical_events
    except ImportError:
        set_error("calendar", "run: pip install -r requirements.txt")
        return
    now = datetime.now().astimezone()
    end = now + timedelta(days=int(c.get("days_ahead", 7)))
    events, errs = [], []
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "unread-wallpaper"})
            with urllib.request.urlopen(req, timeout=30) as r:
                cal = icalendar.Calendar.from_ical(r.read())
            for ev in recurring_ical_events.of(cal).between(now - timedelta(days=1), end):
                s, e = ev.get("DTSTART").dt, (ev.get("DTEND").dt if ev.get("DTEND") else None)
                all_day = not isinstance(s, datetime)
                if all_day:
                    s_dt = datetime.combine(s, datetime.min.time()).astimezone()
                    e_dt = datetime.combine(e or (s + timedelta(days=1)), datetime.min.time()).astimezone()
                else:
                    s_dt = s.astimezone() if s.tzinfo else s.astimezone()
                    e_dt = (e.astimezone() if e.tzinfo else e.astimezone()) if e else s_dt + timedelta(hours=1)
                if e_dt <= now:
                    continue
                title = str(ev.get("SUMMARY") or "(no title)")
                events.append({"id": hashlib.sha1(f"{title}|{s_dt.isoformat()}".encode()).hexdigest()[:12],
                               "title": title,
                               "start": s_dt.isoformat(), "end": e_dt.isoformat(),
                               "all_day": all_day, "location": str(ev.get("LOCATION") or "")})
        except Exception as e:
            errs.append(str(e))
    events.sort(key=lambda x: (x["start"], not x["all_day"]))
    set_state(events=events[:5])
    set_error("calendar", "; ".join(errs) or None)


# ----------------------------------------------------------------------- system
class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", wt.DWORD), ("BatteryFullLifeTime", wt.DWORD)]


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


k32 = ctypes.windll.kernel32
_cpu_prev = None


def _ft(f):
    return (f.dwHighDateTime << 32) | f.dwLowDateTime


def cpu_percent():
    global _cpu_prev
    idle, kern, usr = wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
    k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(usr))
    cur = (_ft(idle), _ft(kern) + _ft(usr))
    pct = None
    if _cpu_prev:
        di, dt = cur[0] - _cpu_prev[0], cur[1] - _cpu_prev[1]
        pct = round(100 * (1 - di / dt)) if dt else 0
    _cpu_prev = cur
    return pct


def poll_system():
    ps = SYSTEM_POWER_STATUS()
    k32.GetSystemPowerStatus(ctypes.byref(ps))
    battery = None
    if ps.BatteryLifePercent != 255 and not (ps.BatteryFlag & 128):
        mins = None if ps.BatteryLifeTime == 0xFFFFFFFF else ps.BatteryLifeTime // 60
        battery = {"percent": ps.BatteryLifePercent, "charging": ps.ACLineStatus == 1, "minutes_left": mins}
    if phone_link is not None and phone_link.running:
        phone_link.set_pc_battery(battery["percent"] if battery else None, bool(battery and battery["charging"]))
    ms = MEMORYSTATUSEX()
    ms.dwLength = ctypes.sizeof(ms)
    k32.GlobalMemoryStatusEx(ctypes.byref(ms))
    du = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
    set_state(system={
        "battery": battery, "cpu": cpu_percent(),
        "ram": {"percent": ms.dwMemoryLoad, "used_gb": round((ms.ullTotalPhys - ms.ullAvailPhys) / 2**30, 1),
                "total_gb": round(ms.ullTotalPhys / 2**30, 1)},
        "disk": {"percent": round(100 * du.used / du.total), "free_gb": round(du.free / 2**30)},
    })


# ------------------------------------------------------------------------ media
try:
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as MediaManager
except Exception:
    MediaManager = None

APP_NAMES = {"spotify": "Spotify", "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox",
             "zune": "Media Player", "microsoft.media": "Media Player", "applemusic": "Apple Music",
             "vlc": "VLC", "youtube": "YouTube"}


async def _media_async():
    mgr = await MediaManager.request_async()
    s = mgr.get_current_session()
    if s is None:
        return None
    props = await s.try_get_media_properties_async()
    info = s.get_playback_info()
    tl = s.get_timeline_properties()
    app_id = (s.source_app_user_model_id or "").lower()
    app = next((v for k, v in APP_NAMES.items() if k in app_id), app_id.split("!")[0].split(".")[-1] or "Media")

    def secs(td):
        try:
            return td.total_seconds()
        except AttributeError:
            return td.duration / 10_000_000 if td else 0

    pos, length = secs(tl.position), secs(tl.end_time)
    # position is only updated on play/pause/seek; extrapolate while playing
    try:
        upd = tl.last_updated_time
        upd = upd if isinstance(upd, datetime) else None
    except Exception:
        upd = None
    title, artist = props.title or "", props.artist or props.album_artist or ""
    art_key = hashlib.sha1(f"{app_id}|{title}|{artist}".encode()).hexdigest()[:12]
    if title and art_key != _art["key"]:
        await _load_art(props, art_key)
    ctl = info.controls
    return {
        "title": title, "artist": artist,
        "album": props.album_title or "", "app": app,
        "playing": int(info.playback_status) == 4,
        "position": pos, "length": length,
        "position_at": upd.timestamp() if upd else time.time(),
        "can_prev": bool(ctl.is_previous_enabled), "can_next": bool(ctl.is_next_enabled),
        "can_toggle": bool(ctl.is_play_pause_toggle_enabled or ctl.is_play_enabled or ctl.is_pause_enabled),
        "art": art_key if _art["key"] == art_key and _art["data"] else None,
    }


_art = {"key": None, "data": None, "type": "image/png"}


async def _load_art(props, key):
    """Read the album cover Windows has for the current track (kept in memory only)."""
    _art.update(key=key, data=None)
    try:
        from winrt.windows.storage.streams import Buffer, InputStreamOptions
        if props.thumbnail is None:
            return
        stream = await props.thumbnail.open_read_async()
        size = min(int(stream.size), 5_000_000)
        buf = Buffer(size)
        await stream.read_async(buf, size, InputStreamOptions.READ_AHEAD)
        data = bytes(buf)
        if data:
            _art["data"] = data
            _art["type"] = "image/jpeg" if data[:2] == b"\xff\xd8" else "image/png"
    except Exception as e:
        set_error("media_art", str(e))


def poll_media(loop):
    if MediaManager is None:
        set_state(media=None)
        return
    try:
        m = loop.run_until_complete(_media_async())
        set_state(media=m if m and m["title"] else None)
        set_error("media", None)
    except Exception as e:
        set_error("media", str(e))


async def _media_cmd(action):
    mgr = await MediaManager.request_async()
    s = mgr.get_current_session()
    if s is None:
        raise ValueError("Nothing is playing")
    if action == "toggle":
        ok = await s.try_toggle_play_pause_async()
    elif action == "next":
        ok = await s.try_skip_next_async()
    elif action == "previous":
        ok = await s.try_skip_previous_async()
    else:
        raise ValueError("unknown action")
    return ok


def media_command(action):
    """Play/pause, next or previous on whatever Windows says is playing."""
    if MediaManager is None:
        raise ValueError("Media controls need: pip install -r requirements.txt")
    loop = asyncio.new_event_loop()
    try:
        ok = loop.run_until_complete(_media_cmd(action))
        time.sleep(0.35)  # let the player update before reading it back
        poll_media(loop)
    finally:
        loop.close()
    if not ok:
        raise ValueError("The player didn't accept that")


# ------------------------------------------------------------------------ phone
# The phone link itself is in phone.py. Here: settings, the "ring my PC" sound, and Windows network fixes.
PHONE_KEY_TARGET = "DeskPulse:phone-key"
NO_WINDOW = 0x08000000
phone_link = None
IMAGE_TYPES = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))


def _phone_secret_get():
    return credstore.load(PHONE_KEY_TARGET)[1]


def _phone_secret_set(value):
    credstore.save(APP_NAME, value, PHONE_KEY_TARGET, "Protects the key DeskPulse uses to talk to your phone")


def ring_pc(on):
    """The phone's "Ring my computer" button: play an alarm until it's stopped (or a minute passes)."""
    try:
        import winsound
        if not on:
            winsound.PlaySound(None, 0)
            return
        wav = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Media", "Alarm01.wav")
        if os.path.exists(wav):
            winsound.PlaySound(wav, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
        else:
            winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
    except Exception as e:
        set_error("phone_sound", str(e))


def phone_state(cfg):
    """The phone card's data for /api/state."""
    if not cfg["phone"].get("enabled") or phone_link is None:
        return {"on": False}
    s = phone_link.snapshot()
    if cfg["phone"].get("hide_text") and s.get("device"):
        for n in s["device"]["notifications"]:
            n["text"] = ""
        for t in s["transfers"]:
            if t["kind"] == "text":
                t["name"] = ""
    return s


def phone_enable(on):
    update_config(lambda cfg: cfg.setdefault("phone", {}).update(enabled=bool(on)))
    if on:
        phone_link.start()
        if not phone_link.running:
            raise ValueError(phone_link.error or "The phone link couldn't start")
    else:
        phone_link.stop()


def _powershell(script, timeout=15):
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    return r.stdout


_net = {"t": 0, "v": None}


def phone_network():
    """Is Windows letting the phone in? Phones are blocked on networks Windows calls "Public",
    and when the firewall has no rule for the phone link."""
    if os.name != "nt":
        return None
    if time.time() - _net["t"] < 60:
        return _net["v"]
    out = {"profiles": [], "firewall": None}
    try:
        raw = _powershell("$p = @(Get-NetConnectionProfile | Select-Object Name,InterfaceIndex,NetworkCategory); "
                          "$f = [bool](Get-NetFirewallRule -DisplayName 'DeskPulse phone link*' -ErrorAction SilentlyContinue); "
                          "@{profiles=$p; firewall=$f} | ConvertTo-Json -Compress -Depth 3")
        data = json.loads(raw or "{}")
        for x in data.get("profiles") or []:
            cat = x.get("NetworkCategory")
            out["profiles"].append({"name": str(x.get("Name") or "")[:80], "index": int(x.get("InterfaceIndex")),
                                    "category": {0: "Public", 1: "Private", 2: "Domain"}.get(cat, str(cat))})
        out["firewall"] = bool(data.get("firewall"))
    except Exception as e:
        set_error("phone_network", str(e))
    _net.update(t=time.time(), v=out)
    return out


def firewall_script(pythonw):
    """Allow phones in on home (Private) networks only, and remove any block rule Windows made
    for DeskPulse's Python when someone clicked Cancel on the firewall prompt."""
    py = pythonw.replace("'", "''")
    return (f"$py = '{py}'; "
            "Get-NetFirewallRule -DisplayName 'DeskPulse phone link*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule; "
            "New-NetFirewallRule -DisplayName 'DeskPulse phone link (TCP)' -Direction Inbound -Action Allow -Protocol TCP "
            "-LocalPort 1714-1764 -Profile Private,Domain | Out-Null; "
            "New-NetFirewallRule -DisplayName 'DeskPulse phone link (UDP)' -Direction Inbound -Action Allow -Protocol UDP "
            "-LocalPort 1714-1764 -Profile Private,Domain | Out-Null; "
            "Get-NetFirewallApplicationFilter -Program $py -ErrorAction SilentlyContinue | Get-NetFirewallRule | "
            "Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' } | Remove-NetFirewallRule")


def phone_fix(kind, index=None):
    """One-click fixes that need admin rights. Windows asks for permission first."""
    if kind == "private":
        idx = int(index)
        net = phone_network() or {}
        if not any(n["index"] == idx for n in net.get("profiles") or []):
            raise ValueError("That network isn't connected any more")
        script = f"Set-NetConnectionProfile -InterfaceIndex {idx} -NetworkCategory Private"
    elif kind == "firewall":
        script = firewall_script(os.path.join(os.path.dirname(sys.executable), "pythonw.exe"))
    else:
        raise ValueError("unknown fix")
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command",
                      f"Start-Process powershell -Verb RunAs -WindowStyle Hidden -ArgumentList '-NoProfile','-EncodedCommand','{enc}'"],
                     creationflags=NO_WINDOW)
    _net["t"] = 0


def downloads_folder():
    """Where files from the phone go: the user's Downloads folder (wherever they've moved it)."""
    if os.name == "nt":
        try:
            class GUID(ctypes.Structure):
                _fields_ = [("a", wt.DWORD), ("b", wt.WORD), ("c", wt.WORD), ("d", ctypes.c_ubyte * 8)]
            downloads = GUID(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            path = ctypes.c_wchar_p()
            if ctypes.WinDLL("shell32").SHGetKnownFolderPath(ctypes.byref(downloads), 0, None, ctypes.byref(path)) == 0:
                folder = path.value
                ctypes.WinDLL("ole32").CoTaskMemFree(path)
                if folder:
                    return folder
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


class Clipboard:
    """Shares the clipboard with the phone: watches the Windows clipboard for new text, and puts text
    from the phone on it. Text that password managers mark as private is never sent."""
    CF_UNICODETEXT = 13

    def __init__(self):
        self.q = queue.Queue()
        if os.name == "nt":
            threading.Thread(target=self._run, name="clipboard", daemon=True).start()

    def put(self, text):
        self.q.put(text)

    def _api(self):
        u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
        u.CreateWindowExW.restype = wt.HWND
        u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        u.OpenClipboard.argtypes = [wt.HWND]
        u.GetClipboardData.argtypes, u.GetClipboardData.restype = [wt.UINT], wt.HANDLE
        u.SetClipboardData.argtypes, u.SetClipboardData.restype = [wt.UINT, wt.HANDLE], wt.HANDLE
        u.IsClipboardFormatAvailable.argtypes = [wt.UINT]
        u.RegisterClipboardFormatW.argtypes, u.RegisterClipboardFormatW.restype = [wt.LPCWSTR], wt.UINT
        u.GetClipboardSequenceNumber.restype = wt.DWORD
        k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [wt.UINT, ctypes.c_size_t], wt.HANDLE
        k.GlobalLock.argtypes, k.GlobalLock.restype = [wt.HANDLE], ctypes.c_void_p
        k.GlobalUnlock.argtypes = [wt.HANDLE]
        k.GlobalFree.argtypes = [wt.HANDLE]
        k.GlobalSize.argtypes, k.GlobalSize.restype = [wt.HANDLE], ctypes.c_size_t
        return u, k

    def _open(self, u, hwnd):
        for _ in range(10):            # another app may be holding it for a moment
            if u.OpenClipboard(hwnd):
                return True
            time.sleep(0.03)
        return False

    def _read(self, u, k, hwnd, private, history):
        if not self._open(u, hwnd):
            return None
        try:
            if any(u.IsClipboardFormatAvailable(f) for f in private):
                return None
            if u.IsClipboardFormatAvailable(history):         # "don't keep this in clipboard history" = a password
                h = u.GetClipboardData(history)
                p = k.GlobalLock(h) if h else None
                if p:
                    allowed = ctypes.c_uint32.from_address(p).value
                    k.GlobalUnlock(h)
                    if not allowed:
                        return None
            h = u.GetClipboardData(self.CF_UNICODETEXT)
            p = k.GlobalLock(h) if h else None
            if not p:
                return None
            try:
                return ctypes.wstring_at(p, k.GlobalSize(h) // 2).split("\0", 1)[0]
            finally:
                k.GlobalUnlock(h)
        finally:
            u.CloseClipboard()

    def _write(self, u, k, hwnd, text):
        data = text.encode("utf-16-le") + b"\0\0"
        if not self._open(u, hwnd):
            return
        try:
            u.EmptyClipboard()
            h = k.GlobalAlloc(0x0002, len(data))               # GMEM_MOVEABLE
            p = k.GlobalLock(h) if h else None
            if not p:
                return
            ctypes.memmove(p, data, len(data))
            k.GlobalUnlock(h)
            if not u.SetClipboardData(self.CF_UNICODETEXT, h):
                k.GlobalFree(h)
        finally:
            u.CloseClipboard()

    def _run(self):
        u, k = self._api()
        hwnd = u.CreateWindowExW(0, "STATIC", "DeskPulse clipboard", 0, 0, 0, 0, 0, wt.HWND(-3), None, None, None)
        private = [u.RegisterClipboardFormatW(n) for n in ("ExcludeClipboardContentFromMonitorProcessing",
                                                            "Clipboard Viewer Ignore")]
        history = u.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
        seq = u.GetClipboardSequenceNumber()
        while True:
            try:
                text = self.q.get(timeout=0.7)
            except queue.Empty:
                text = None
            try:
                if text is not None:
                    self._write(u, k, hwnd, text)
                    seq = u.GetClipboardSequenceNumber()
                    continue
                now = u.GetClipboardSequenceNumber()
                if now == seq:
                    continue
                seq = now
                if phone_link and phone_link.running and phone_link.clipboard_on:
                    copied = self._read(u, k, hwnd, private, history)
                    if copied:
                        phone_link.set_clipboard(copied)
            except Exception as e:
                set_error("phone_clipboard", str(e))


clipboard = None


def phone_shared(kind, item):
    """The phone shared something with this PC (called by phone.py)."""
    if kind == "text" and clipboard:
        clipboard.put(item["text"])
    elif kind == "link" and os.name == "nt" and load_config()["phone"].get("open_links", True):
        os.startfile(item["url"])           # phone.py only passes plain http(s) web links


def phone_open_received(tid, how):
    """Open a file or link from the phone, or show the file in its folder. The path comes from phone.py,
    which built it when the file arrived; files that could run code are only ever shown, never opened."""
    item = phone_link.received(int(tid))
    if not item:
        raise ValueError("That isn't on the list any more")
    kind, target = item
    if kind == "link":
        os.startfile(target)
        return
    if not os.path.exists(target):
        raise ValueError("That file was moved or deleted")
    if how == "open" and os.path.splitext(target)[1].lower() not in phone.RISKY_EXT:
        os.startfile(target)
    else:
        subprocess.Popen(f'explorer /select,"{target}"')


# files picked on the Phone page come in as chunks, go into a temporary folder, then to the phone
OUTBOX = os.path.join(tempfile.gettempdir(), "DeskPulse-outbox")
UPLOAD_MAX = 4 * 1024 ** 3
uploads, uploads_lock = {}, threading.Lock()


def phone_upload(body):
    a = str(body.get("action", ""))
    with uploads_lock:
        for tok in [t for t, u in uploads.items() if time.time() - u["time"] > 1800]:
            _drop_upload(tok)
        if a == "start":
            name = phone.safe_filename(str(body.get("name", ""))[:300])
            size = int(body.get("size", -1))
            if not 0 <= size <= UPLOAD_MAX:
                raise ValueError("Files up to 4 GB can be sent")
            if len(uploads) >= 50:
                raise ValueError("Too many files at once")
            tok = secrets.token_hex(12)
            folder = os.path.join(OUTBOX, tok)
            os.makedirs(folder)
            path = os.path.join(folder, name)
            open(path, "wb").close()
            uploads[tok] = {"path": path, "name": name, "size": size, "got": 0, "time": time.time()}
            return {"token": tok}
        u = uploads.get(str(body.get("token", "")))
        if a == "chunk":
            if not u:
                raise ValueError("That upload expired. Try again.")
            data = base64.b64decode(str(body.get("data", "")), validate=True)
            if int(body.get("offset", -1)) != u["got"] or u["got"] + len(data) > u["size"]:
                raise ValueError("Upload out of order")
            with open(u["path"], "ab") as f:
                f.write(data)
            u["got"] += len(data)
            u["time"] = time.time()
            return {"got": u["got"]}
        if a == "send":
            toks = [str(t) for t in body.get("tokens") or []][:50]
            ready = [uploads[t] for t in toks if t in uploads and uploads[t]["got"] == uploads[t]["size"]]
            if not ready or len(ready) != len(toks):
                raise ValueError("The files didn't finish uploading. Try again.")
            for t in toks:
                del uploads[t]
        elif a == "cancel":
            if u:
                _drop_upload(str(body["token"]))
            return {}
        else:
            raise ValueError("unknown action")
    try:
        ids = phone_link.send_files([(x["path"], x["name"], True) for x in ready])
    except Exception:
        for x in ready:
            shutil.rmtree(os.path.dirname(x["path"]), ignore_errors=True)
        raise
    return {"ids": ids}


def _drop_upload(tok):
    u = uploads.pop(tok, None)
    if u:
        shutil.rmtree(os.path.dirname(u["path"]), ignore_errors=True)


SENDTO_KEY = os.path.join(DATA_DIR, "sendto.key")


def send_to_phone(paths):
    """`pythonw server.py --send-to-phone FILE...`: what Explorer's "Send to > Phone (DeskPulse)" runs.
    Hands the files to the running DeskPulse, which sends them to the phone."""
    files = [os.path.abspath(p) for p in paths if os.path.isfile(p)][:50]
    msg = None
    if not files:
        msg = "Only files can be sent to the phone (not folders)."
    else:
        try:
            with open(SENDTO_KEY, encoding="utf-8") as f:
                key = f.read().strip()
            req = urllib.request.Request(f"http://127.0.0.1:{int(load_config()['port'])}/api/phone",
                                         data=json.dumps({"action": "send_paths", "paths": files, "key": key}).encode(),
                                         headers={"Content-Type": "application/json", "X-Wallpaper": "1"})
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=20).read()
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error")
            except Exception:
                msg = str(e)
        except (OSError, ValueError):
            msg = "DeskPulse isn't running. Start it from the Start menu, then try again."
    if msg and os.name == "nt":
        ctypes.WinDLL("user32").MessageBoxW(None, msg, "Send to phone", 0x40)
    elif msg:
        print(msg)


def phone_send_paths(body):
    try:
        with open(SENDTO_KEY, encoding="utf-8") as f:
            key = f.read().strip()
    except OSError:
        key = None
    if not key or not secrets.compare_digest(str(body.get("key", "")), key):
        raise ValueError("not allowed")
    files = [str(p) for p in body.get("paths") or []][:50]
    files = [p for p in files if os.path.isabs(p) and os.path.isfile(p)]
    if not files:
        raise ValueError("No files to send")
    phone_link.send_files([(p, os.path.basename(p), False) for p in files])


def phone_page_url(port, view, ident=None):
    """The address of the Phone page (opened in the normal browser, where typing works)."""
    url = f"http://127.0.0.1:{int(port)}/phone"
    if view == "thread":
        if not str(ident).isdigit():
            raise ValueError("bad conversation id")
        return f"{url}#t={int(ident)}"
    if view == "note":
        if not phone_link.notification_info(str(ident)[:300]):
            raise ValueError("That notification is gone from your phone")
        return f"{url}#n={urllib.parse.quote(str(ident)[:300], safe='')}"
    if view in ("messages", "notifications", "files"):
        return f"{url}#{view}"
    raise ValueError("unknown page")


def phone_page(thread=None):
    """Everything the Phone page shows (GET /api/phone-page)."""
    cfg = load_config()
    out = {"enabled": bool(cfg["phone"].get("enabled")), "on": bool(phone_link and phone_link.running)}
    if not out["enabled"] or not phone_link:
        return out
    out.update(phone_link.messages(thread))
    out["transfers"] = phone_link.transfer_list()
    snap = phone_link.snapshot()
    dev = snap.get("device") or {}
    out["status"] = {k: dev.get(k) for k in ("battery", "signal", "can_share", "can_ring", "connected")}
    d = phone_link.primary()
    with phone_link.lock:
        notes = sorted(d.notifications.values(), key=lambda n: -n["time"]) if d else []
        out["notifications"] = [{**{k: n[k] for k in ("id", "app", "title", "text", "time", "clearable", "actions")},
                                 "reply": bool(n["reply"]), "icon": n["icon"] if n["icon"] in phone_link.icons else None}
                                for n in notes]
    out["download_dir"] = phone_link.download_dir
    return out


def phone_action(body, port=None):
    """Everything the wallpaper, Settings and the Phone page can ask of the phone link (POST /api/phone)."""
    a = str(body.get("action", ""))
    did = body.get("device")
    if did is not None and not phone.DEVICE_ID_RE.match(str(did)):
        raise ValueError("bad device id")
    nid = str(body.get("id", ""))[:300]
    if a == "enable":
        phone_enable(bool(body.get("on")))
    elif a == "hide_text":
        update_config(lambda cfg: cfg.setdefault("phone", {}).update(hide_text=bool(body.get("on"))))
    elif a == "clipboard":
        update_config(lambda cfg: cfg.setdefault("phone", {}).update(clipboard=bool(body.get("on"))))
        phone_link.clipboard_on = bool(body.get("on"))
    elif a == "open_links":
        update_config(lambda cfg: cfg.setdefault("phone", {}).update(open_links=bool(body.get("on"))))
    elif a == "open":
        os.startfile(phone_page_url(port, str(body.get("view", "")), body.get("id")))
    elif a == "downloads":
        os.makedirs(phone_link.download_dir, exist_ok=True)
        os.startfile(phone_link.download_dir)
    elif a in ("open_file", "show_file"):
        phone_open_received(body.get("id"), "open" if a == "open_file" else "show")
        return {}
    elif a == "fix":
        phone_fix(str(body.get("kind", "")), body.get("index"))
    elif a == "unpair":
        phone_link.unpair(did)
    elif not load_config()["phone"].get("enabled"):
        raise ValueError("The phone link is off. Turn it on in Settings.")
    elif a == "pair":
        phone_link.request_pair(did)
    elif a == "accept":
        phone_link.accept_pair(did)
    elif a == "reject":
        phone_link.reject_pair(did)
    elif a == "ring":
        phone_link.ring(did)
    elif a == "mute":
        phone_link.mute_call(did)
    elif a == "hide_call":
        phone_link.dismiss_call(did)
    elif a == "dismiss":
        phone_link.dismiss(str(body.get("id", ""))[:300], did)
    elif a == "stop_ring":
        phone_link.find_pc(False)
    elif a == "refresh":
        phone_link.refresh()
    elif a == "add_ip":
        phone_link.call(phone_link.add_address, str(body.get("ip", ""))[:64])
    elif a == "reply":
        phone_link.reply(nid, str(body.get("message", "")), did)
    elif a == "note_action":
        phone_link.note_action(nid, str(body.get("name", ""))[:40], did)
    elif a == "sms_open":
        phone_link.sms_open(body.get("thread"), bool(body.get("older")), did)
    elif a == "sms_seen":
        phone_link.sms_seen(body.get("thread"), did)
        return {}
    elif a == "sms_send":
        thread = body.get("thread")
        phone_link.sms_send(str(body.get("message", "")), thread=None if thread is None else thread,
                            number=None if thread is not None else str(body.get("number", ""))[:40], did=did)
    elif a == "share_text":
        phone_link.share_text(str(body.get("text", ""))[:20000], did)
    elif a == "send_paths":
        phone_send_paths(body)
    else:
        raise ValueError("unknown action")
    return {"phone": phone_state(load_config())}


def phone_settings(cfg):
    ph = cfg["phone"]
    info = phone_link.devices_info() if phone_link else {}
    return {"enabled": bool(ph.get("enabled")), "hide_text": bool(ph.get("hide_text")),
            "clipboard": bool(ph.get("clipboard", True)), "open_links": bool(ph.get("open_links", True)),
            "download_dir": phone_link.download_dir if phone_link else None, **info,
            "network": phone_network() if ph.get("enabled") else None}


# ------------------------------------------------------------------- notes etc.
notes_lock = threading.Lock()


def _note_lines():
    if not os.path.exists(NOTES_PATH):
        return []
    with open(NOTES_PATH, encoding="utf-8") as f:
        return [l.rstrip("\r\n") for l in f]


def _parse_note(line):
    done = bool(re.match(r"^\s*(\[x\]|x\s)", line, re.I))
    text = re.sub(r"^\s*(\[[ xX]\]|[-*]|x\s)\s*", "", line)
    return text, done


def read_notes():
    items = []
    for line in _note_lines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        text, done = _parse_note(line)
        items.append({"text": text, "done": done})
    return items


def edit_notes(action, index=None, text=""):
    """add / toggle / remove / clear_done on notes.txt. Comment lines are kept."""
    with notes_lock:
        lines = _note_lines()
        item_rows = [i for i, l in enumerate(lines) if l.strip() and not l.lstrip().startswith("#")]
        if action == "add":
            text = " ".join(str(text).split())[:200]
            if text:
                lines.append(text)
        elif action in ("toggle", "remove"):
            if index is None or not (0 <= int(index) < len(item_rows)):
                raise ValueError("bad index")
            row = item_rows[int(index)]
            if action == "remove":
                del lines[row]
            else:
                t, done = _parse_note(lines[row])
                lines[row] = t if done else "x " + t
        elif action == "clear_done":
            lines = [l for i, l in enumerate(lines) if i not in item_rows or not _parse_note(l)[1]]
        else:
            raise ValueError("unknown action")
        tmp = NOTES_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, NOTES_PATH)


# ---------------------------------------------------------------------- pollers
wake = {}


def every(name, seconds_fn, fn):
    ev = wake.setdefault(name, threading.Event())

    def run():
        while True:
            ev.clear()
            try:
                fn()
            except Exception as e:
                set_error(name, str(e))
            ev.wait(max(2, seconds_fn()))   # sleeps, unless poke() wakes it early
    threading.Thread(target=run, daemon=True).start()


def poke(*names):
    for n in names:
        if n in wake:
            wake[n].set()


def main():
    if "--send-to-phone" in sys.argv:
        send_to_phone(sys.argv[sys.argv.index("--send-to-phone") + 1:])
        return
    first_run = init_data()
    cfg = load_config()
    port = int(cfg["port"])
    settings_url = f"http://127.0.0.1:{port}/settings"
    open_settings = "--open-settings" in sys.argv or first_run
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        # already running (e.g. started at login): just open the settings page if asked
        if "--open-settings" in sys.argv:
            os.startfile(settings_url)
        return
    every("gmail", lambda: load_config()["poll_seconds"], lambda: poll_gmail(load_config()))
    every("weather", lambda: 900, lambda: poll_weather(load_config()))
    every("calendar", lambda: 600, lambda: poll_calendar(load_config()))
    every("system", lambda: 3, poll_system)

    global phone_link, clipboard
    shutil.rmtree(OUTBOX, ignore_errors=True)        # leftovers from last time
    with open(SENDTO_KEY, "w", encoding="utf-8") as f:
        f.write(secrets.token_hex(16))
    clipboard = Clipboard()
    phone_link = phone.PhoneLink(DATA_DIR, _phone_secret_get, _phone_secret_set,
                                 hostname=os.environ.get("COMPUTERNAME"), on_find_pc=ring_pc,
                                 download_dir=downloads_folder(), on_clipboard=clipboard.put, on_shared=phone_shared)
    phone_link.clipboard_on = bool(cfg["phone"].get("clipboard", True))
    if cfg["phone"].get("enabled"):
        threading.Thread(target=phone_link.start, daemon=True).start()

    def media_thread():
        loop = asyncio.new_event_loop()
        while True:
            poll_media(loop)
            time.sleep(2)
    threading.Thread(target=media_thread, daemon=True).start()

    print(f"{APP_NAME} running at http://127.0.0.1:{port}  (settings: /settings)")
    if open_settings:  # brand-new install, or launched from the Start menu
        threading.Timer(1.0, lambda: os.startfile(settings_url)).start()
    srv.serve_forever()


# --------------------------------------------------------------------- settings
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}$")


def get_settings():
    cfg = load_config()
    user, pw = credstore.load()
    with lock:
        gmail_err = state["errors"].get("gmail")
        weather_err = state["errors"].get("weather")
        cal_err = state["errors"].get("calendar")
    return {
        "app": APP_NAME, "version": VERSION, "data_dir": DATA_DIR,
        "name": cfg.get("name", ""),
        "weather": {k: cfg["weather"].get(k) for k in ("city", "place", "units", "latitude", "longitude")},
        "gmail": {"address": cfg["gmail"].get("address") or user or "", "connected": bool(pw),
                  "query": cfg["gmail"].get("query", ""), "previews": cfg["gmail"].get("previews", 3)},
        "calendar": {"ical_urls": cfg["calendar"].get("ical_urls", []), "days_ahead": cfg["calendar"].get("days_ahead", 30)},
        "countdowns": cfg.get("countdowns", []),
        "widgets": {k: bool(cfg["widgets"].get(k, True)) for k in WIDGET_KEYS},
        "look": cfg["look"],
        "layout": clean_layout(cfg.get("layout")),
        "phone": phone_settings(cfg),
        "errors": {"gmail": gmail_err, "weather": weather_err, "calendar": cal_err},
    }


def save_settings(body):
    """Validate a settings update from the settings page and write it to config.json."""
    def clean_str(v, n):
        return " ".join(str(v or "").split())[:n]

    changed = set()

    def apply(cfg):
        if "name" in body:
            cfg["name"] = clean_str(body["name"], 40)
        if "layout" in body:
            cfg["layout"] = clean_layout(body["layout"] or DEFAULT_LAYOUT)
        if "widgets" in body:
            cw = cfg.setdefault("widgets", {})
            for k, v in (body["widgets"] or {}).items():
                if k in WIDGET_KEYS:
                    cw[k] = bool(v)
        if "look" in body:
            cl = cfg.setdefault("look", {})
            for k, v in (body["look"] or {}).items():
                if k in LOOK_CHOICES and str(v) in LOOK_CHOICES[k]:
                    cl[k] = str(v)
                elif k in ("seconds", "aurora", "particles"):
                    cl[k] = bool(v)
        if "weather" in body:
            w = body["weather"] or {}
            nw = {"city": clean_str(w.get("city"), 120), "units": "fahrenheit" if w.get("units") == "fahrenheit" else "celsius"}
            if w.get("place"):
                nw["place"] = clean_str(w["place"], 60)
            if w.get("latitude") is not None and w.get("longitude") is not None:
                lat, lon = float(w["latitude"]), float(w["longitude"])
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("bad location")
                nw["latitude"], nw["longitude"] = lat, lon
            cfg["weather"] = nw
            changed.add("weather")
        if "gmail" in body:
            g = body["gmail"] or {}
            cg = cfg.setdefault("gmail", {})
            if "address" in g:
                a = clean_str(g["address"], 200)
                if a and not EMAIL_RE.match(a):
                    raise ValueError("That doesn't look like an email address")
                cg["address"] = a
            if "query" in g:
                cg["query"] = clean_str(g["query"], 200).replace('"', "") or DEFAULT_CONFIG["gmail"]["query"]
            if "previews" in g:
                cg["previews"] = max(0, min(5, int(g["previews"])))
            cg.pop("app_password", None)
            changed.add("gmail")
        if "calendar" in body:
            c = body["calendar"] or {}
            urls = [str(u).strip() for u in (c.get("ical_urls") or []) if str(u).strip()][:5]
            for u in urls:
                if not u.startswith("https://") or len(u) > 600:
                    raise ValueError("Calendar links must start with https://")
            cfg["calendar"] = {"ical_urls": urls, "days_ahead": max(1, min(90, int(c.get("days_ahead") or 30)))}
            changed.add("calendar")
        if "countdowns" in body:
            out = []
            for cd in (body["countdowns"] or [])[:12]:
                label, d = clean_str(cd.get("label"), 80), str(cd.get("date") or "")
                if not label or not DATE_RE.match(d):
                    raise ValueError("Each countdown needs a name and a date")
                item = {"label": label, "date": d}
                if cd.get("time") and TIME_RE.match(str(cd["time"])):
                    item["time"] = str(cd["time"])
                out.append(item)
            cfg["countdowns"] = out

    update_config(apply)
    poke(*changed)
    return get_settings()


def gmail_login(address, password):
    address = " ".join(str(address or "").split())
    password = str(password or "").replace(" ", "").strip()
    if not EMAIL_RE.match(address):
        raise ValueError("Enter your Gmail address")
    if not password:
        raise ValueError("Paste your 16-letter app password")
    try:
        m = _imap_login(address, password)
        _logout(m)
    except imaplib.IMAP4.error:
        raise ValueError("Gmail refused the login. Check the address and app password, and that IMAP is on.")
    credstore.save(address, password)
    update_config(lambda cfg: cfg.setdefault("gmail", {}).update(address=address))
    poke("gmail")


def gmail_logout():
    credstore.delete()
    set_state(gmail=None, gmail_preview=[])
    poke("gmail")


def calendar_test(url):
    url = str(url or "").strip()
    if not url.startswith("https://"):
        raise ValueError("The link must start with https://")
    if "/public/basic.ics" in url:
        raise ValueError("That's the public address. Copy the *secret* address instead (it contains 'private-').")
    try:
        import icalendar
        req = urllib.request.Request(url, headers={"User-Agent": APP_NAME})
        with urllib.request.urlopen(req, timeout=30) as r:
            cal = icalendar.Calendar.from_ical(r.read())
    except urllib.error.HTTPError as e:
        raise ValueError(f"Google said {e.code}. Make sure you copied the secret iCal address.")
    except ValueError:
        raise ValueError("That link didn't return a calendar.")
    return {"name": str(cal.get("X-WR-CALNAME") or "Calendar"), "events": len(cal.walk("VEVENT"))}


def geocode(q):
    q = str(q or "").strip()[:80]
    if len(q) < 2:
        return []
    r = http_json("https://geocoding-api.open-meteo.com/v1/search?count=6&name=" + urllib.parse.quote(q))
    return [{"name": x["name"], "admin": x.get("admin1", ""), "country": x.get("country", ""),
             "latitude": x["latitude"], "longitude": x["longitude"]} for x in r.get("results") or []]


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB_DIR, **kw)

    def _host_ok(self):
        # Refuse requests whose Host isn't this machine: stops "DNS rebinding" tricks where a
        # website points its own domain at 127.0.0.1 to read your data.
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            self.send_error(403)
            return
        if self.path in ("/settings", "/settings/"):
            self.path = "/settings.html"
        if self.path in ("/phone", "/phone/"):
            self.path = "/phone.html"
        if self.path == "/api/settings":
            self._json(get_settings())
            return
        if self.path.startswith("/api/geocode"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("q", [""])[0]
            try:
                self._json({"ok": True, "results": geocode(q)})
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return
        if self.path.startswith("/api/phone-icon"):
            # notification icons and contact photos from the phone (kept in memory only)
            k = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("k", [""])[0]
            data = phone_link.icon(k) if phone_link and phone.HASH_RE.match(k) else None
            kind = next((t for magic, t in IMAGE_TYPES if data and data.startswith(magic)), None)
            if not kind:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.startswith("/api/phone-page"):
            # texts, notifications and transfers for the Phone page (kept in memory only)
            t = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("thread", [""])[0]
            self._json(phone_page(int(t) if t.lstrip("-").isdigit() else None))
            return
        if self.path == "/api/phone-contacts":
            self._json({"contacts": phone_link.contact_list() if phone_link and load_config()["phone"].get("enabled") else []})
            return
        if self.path.startswith("/api/media-art"):
            data = _art["data"]
            if not data:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", _art["type"])
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.startswith("/api/"):
            cfg = load_config()
            with lock:
                data = dict(state)
                data["errors"] = dict(state["errors"])
            data["notes"] = read_notes()
            data["countdowns"] = cfg.get("countdowns", [])
            data["name"] = cfg.get("name", "")
            data["widgets"] = {k: bool(cfg["widgets"].get(k, True)) for k in WIDGET_KEYS}
            data["look"] = cfg["look"]
            data["layout"] = clean_layout(cfg.get("layout"))
            data["page_version"] = int(os.path.getmtime(os.path.join(WEB_DIR, "index.html")))
            data["calendar_on"] = any(cfg["calendar"].get("ical_urls") or [])
            data["phone"] = phone_state(cfg)
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def do_POST(self):
        # Only the wallpaper page itself may make changes: it sends JSON with a custom header,
        # which other websites can't do without a CORS preflight (which this server never approves).
        origin = self.headers.get("Origin")
        allowed = {f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"}
        paths = ("/api/notes", "/api/gmail", "/api/calendar", "/api/countdown", "/api/settings",
                 "/api/gmail-login", "/api/gmail-logout", "/api/calendar-test", "/api/open-settings", "/api/media",
                 "/api/phone", "/api/phone-upload")
        if (not self._host_ok() or self.path not in paths or self.headers.get("X-Wallpaper") != "1"
                or "application/json" not in (self.headers.get("Content-Type") or "")
                or (origin and origin not in allowed)):
            self.send_error(403)
            return
        try:
            # texts and file lists can be longer than settings; file uploads come in chunks of up to 4 MB
            limit = {"/api/phone": 65536, "/api/phone-upload": 6 * 1024 * 1024}.get(self.path, 16384)
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ValueError("Request too large")
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/settings":
                out = {"ok": True, "settings": save_settings(body)}
            elif self.path == "/api/gmail-login":
                gmail_login(body.get("address"), body.get("password"))
                out = {"ok": True, "settings": get_settings()}
            elif self.path == "/api/gmail-logout":
                gmail_logout()
                out = {"ok": True, "settings": get_settings()}
            elif self.path == "/api/calendar-test":
                out = {"ok": True, **calendar_test(body.get("url"))}
            elif self.path == "/api/open-settings":
                os.startfile(f"http://127.0.0.1:{self.server.server_port}/settings")
                out = {"ok": True}
            elif self.path == "/api/phone":
                out = {"ok": True, **phone_action(body, self.server.server_port)}
            elif self.path == "/api/phone-upload":
                if not load_config()["phone"].get("enabled"):
                    raise ValueError("The phone link is off. Turn it on in Settings.")
                out = {"ok": True, **phone_upload(body)}
            elif self.path == "/api/media":
                media_command(str(body.get("action", "")))
                with lock:
                    out = {"ok": True, "media": state["media"]}
            elif self.path == "/api/notes":
                edit_notes(body.get("action"), body.get("index"), body.get("text", ""))
                out = {"ok": True, "notes": read_notes()}
            elif self.path == "/api/calendar":
                eid = body.get("id")
                if eid is not None and not re.fullmatch(r"[0-9a-f]{12}", str(eid)):
                    raise ValueError("bad event id")
                if body.get("action") == "open":
                    calendar_open(eid)
                    out = {"ok": True}
                elif body.get("action") == "countdown" and eid:
                    out = {"ok": True, "countdowns": countdown_from_event(eid)}
                else:
                    raise ValueError("unknown action")
            elif self.path == "/api/countdown":
                if body.get("action") != "remove":
                    raise ValueError("unknown action")
                out = {"ok": True, "countdowns": countdown_remove(str(body.get("label", "")), str(body.get("date", "")))}
            else:
                uid = str(body.get("uid", ""))
                if not uid.isdigit():
                    raise ValueError("bad email id")
                if body.get("action") == "read":
                    gmail_mark_read(uid)
                elif body.get("action") == "open":
                    gmail_open(uid)
                else:
                    raise ValueError("unknown action")
                with lock:
                    out = {"ok": True, "gmail": state["gmail"], "gmail_preview": state["gmail_preview"]}
            code = 200
        except Exception as e:
            out, code = {"ok": False, "error": str(e)}, 400
        self._json(out, code)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    main()
