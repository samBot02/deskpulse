"""Tests for the DeskPulse backend. Run from the repo folder with:  python -m unittest

They use a temporary data folder and never touch your real settings, Gmail, calendar or media.
The Windows-only parts (system stats, Credential Manager, media) are skipped on other systems.
"""

import base64
import gzip
import hashlib
import http.client
import itertools
import json
import os
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402


class TempDataDir(unittest.TestCase):
    """Points the server's config and notes at a fresh temp folder for each test."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.patches = [
            mock.patch.object(server, "DATA_DIR", self.dir),
            mock.patch.object(server, "CONFIG_PATH", os.path.join(self.dir, "config.json")),
            mock.patch.object(server, "NOTES_PATH", os.path.join(self.dir, "notes.txt")),
            mock.patch.object(server, "LOG_PATH", os.path.join(self.dir, "deskpulse.log")),
            mock.patch.object(server, "_last_good_config", None),
        ]
        for p in self.patches:
            p.start()
        with server.lock:
            server.state["errors"].clear()
        server.init_data()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def write_config(self, text):
        with open(server.CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write(text)


class LayoutTests(unittest.TestCase):
    def test_every_card_exactly_once(self):
        cols = server.clean_layout([["gmail", "gmail", "bogus"], ["weather"]])
        flat = [k for c in cols for k in c]
        self.assertEqual(len(cols), 3)
        self.assertEqual(sorted(flat), sorted(server.CARD_KEYS))

    def test_garbage_gives_default(self):
        self.assertEqual(server.clean_layout("nonsense"), server.DEFAULT_LAYOUT)


class ConfigTests(TempDataDir):
    def test_defaults_on_first_run(self):
        cfg = server.load_config()
        self.assertEqual(cfg["port"], 8765)
        self.assertTrue(cfg["widgets"]["gmail"])

    def test_merges_one_level_deep(self):
        self.write_config('{"gmail": {"previews": 1}}')
        cfg = server.load_config()
        self.assertEqual(cfg["gmail"]["previews"], 1)
        self.assertIn("query", cfg["gmail"])

    def test_broken_file_keeps_last_good_settings(self):
        self.write_config('{"name": "Sam"}')
        self.assertEqual(server.load_config()["name"], "Sam")
        self.write_config('{"name": "Sam",')  # a half-finished hand edit
        cfg = server.load_config()
        self.assertEqual(cfg["name"], "Sam")
        self.assertIn("config", server.state["errors"])
        self.write_config('{"name": "Sam"}')
        server.load_config()
        self.assertNotIn("config", server.state["errors"])

    def test_broken_file_without_history_uses_defaults(self):
        self.write_config("not json")
        self.assertEqual(server.load_config()["port"], 8765)

    def test_returned_config_is_a_copy(self):
        self.write_config('{"name": "Sam"}')
        server.load_config()["name"] = "changed"
        self.write_config("broken")
        self.assertEqual(server.load_config()["name"], "Sam")


class SettingsTests(TempDataDir):
    def test_rejects_bad_email(self):
        with self.assertRaises(ValueError):
            server.save_settings({"gmail": {"address": "not-an-email"}})

    def test_previews_are_clamped(self):
        server.save_settings({"gmail": {"previews": 99}})
        self.assertEqual(server.load_config()["gmail"]["previews"], 5)

    def test_calendar_links_must_be_https(self):
        with self.assertRaises(ValueError):
            server.save_settings({"calendar": {"ical_urls": ["http://example.com/x.ics"]}})

    def test_events_to_show(self):
        self.assertEqual(server.get_settings()["calendar"]["shown"], 3)
        self.assertEqual(server.save_settings({"calendar": {"ical_urls": [], "shown": 8}})["calendar"]["shown"], 8)
        # an older page that doesn't send it keeps the choice
        server.save_settings({"calendar": {"ical_urls": [], "days_ahead": 7}})
        self.assertEqual(server.load_config()["calendar"]["shown"], 8)
        for bad in (4, "5", None, True, 100):
            server.save_settings({"calendar": {"ical_urls": [], "shown": bad}})
            self.assertEqual(server.load_config()["calendar"]["shown"], 3, bad)

    def test_unknown_look_values_ignored(self):
        server.save_settings({"look": {"theme": "<script>", "size": "large"}})
        look = server.load_config()["look"]
        self.assertEqual(look["theme"], "auto")
        self.assertEqual(look["size"], "large")

    def test_old_installs_keep_their_weather_card(self):
        self.write_config('{"name": "Sam", "look": {"theme": "day"}}')
        server.init_data()
        cfg = server.load_config()
        self.assertEqual((cfg["look"]["forecast"], cfg["look"]["theme"], cfg["name"]), ("hours", "day", "Sam"))
        self.write_config('{"name": "Sam"}')
        server.init_data()
        self.assertEqual(server.load_config()["look"]["forecast"], "hours")
        self.write_config('{"look": {"forecast": "days"}}')
        server.init_data()
        self.assertEqual(server.load_config()["look"]["forecast"], "days")

    def test_migration_leaves_a_broken_config_alone(self):
        self.write_config("{oops")
        server.init_data()
        with open(server.CONFIG_PATH, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{oops")

    def test_forecast_choice(self):
        self.assertEqual(server.load_config()["look"]["forecast"], "both")
        server.save_settings({"look": {"forecast": "days"}})
        self.assertEqual(server.load_config()["look"]["forecast"], "days")
        server.save_settings({"look": {"forecast": "weekly"}})
        self.assertEqual(server.load_config()["look"]["forecast"], "days")

    def test_check_updates_setting(self):
        server.save_settings({"check_updates": 0})
        self.assertIs(server.load_config()["check_updates"], False)

    def test_countdown_needs_date(self):
        with self.assertRaises(ValueError):
            server.save_settings({"countdowns": [{"label": "Trip", "date": "soon"}]})


class NotesTests(TempDataDir):
    def setUp(self):
        super().setUp()
        with open(server.NOTES_PATH, "w", encoding="utf-8") as f:
            f.write("# comment\nfirst\nx second\n")

    def test_read(self):
        self.assertEqual(server.read_notes(), [{"text": "first", "done": False}, {"text": "second", "done": True}])

    def test_add_toggle_remove_clear(self):
        server.edit_notes("add", text="  third   task ")
        self.assertEqual(server.read_notes()[-1]["text"], "third task")
        server.edit_notes("toggle", 0)
        self.assertTrue(server.read_notes()[0]["done"])
        server.edit_notes("clear_done")
        self.assertEqual([n["text"] for n in server.read_notes()], ["third task"])
        server.edit_notes("remove", 0)
        self.assertEqual(server.read_notes(), [])
        with open(server.NOTES_PATH, encoding="utf-8") as f:
            self.assertIn("# comment", f.read())  # comments survive

    def test_bad_index(self):
        with self.assertRaises(ValueError):
            server.edit_notes("toggle", 7)

    def lines(self):
        with open(server.NOTES_PATH, encoding="utf-8") as f:
            return f.read().splitlines()

    def test_tasks_keep_what_was_typed(self):
        # these used to vanish ("#" made a comment), show as done ("x ", "[x]") or lose their start ("- ")
        typed = ["#1 call mum", "# taxes", "x ray results", "X Factor tickets", "[x] form", "[ ] box",
                 "- milk", "* star", "-", "- [x] both", "plain"]
        for t in typed:
            server.edit_notes("add", text=t)
        notes = server.read_notes()[2:]
        self.assertEqual([n["text"] for n in notes], typed)
        self.assertFalse(any(n["done"] for n in notes))
        for i in range(2, len(typed) + 2):   # tick each off and back: still the same text
            server.edit_notes("toggle", i)
            self.assertEqual(server.read_notes()[i], {"text": typed[i - 2], "done": True})
            server.edit_notes("toggle", i)
            self.assertEqual(server.read_notes()[i], {"text": typed[i - 2], "done": False})
        self.assertIn("- [ ] #1 call mum", self.lines())
        self.assertIn("plain", self.lines())                       # ordinary tasks are written as typed

    def test_markdown_checklists(self):
        with open(server.NOTES_PATH, "w", encoding="utf-8") as f:
            f.write("- [ ] open\n- [x] shut\n* [X] star\n[ ] bare\n  - [ ]   spaced\n")
        self.assertEqual(server.read_notes(), [{"text": "open", "done": False}, {"text": "shut", "done": True},
                                               {"text": "star", "done": True}, {"text": "bare", "done": False},
                                               {"text": "spaced", "done": False}])
        server.edit_notes("toggle", 0)
        server.edit_notes("toggle", 1)
        self.assertEqual(self.lines()[:2], ["- [x] open", "- [ ] shut"])  # ticked in place
        server.edit_notes("clear_done")
        self.assertEqual([n["text"] for n in server.read_notes()], ["shut", "bare", "spaced"])

    def test_other_line_styles(self):
        with open(server.NOTES_PATH, "w", encoding="utf-8") as f:
            f.write("x done\n[x] boxed\n- dash\n* star\nx  spaces\n-5 degrees coat\n")
        self.assertEqual([(n["text"], n["done"]) for n in server.read_notes()],
                         [("done", True), ("boxed", True), ("dash", False), ("star", False), ("spaces", True),
                          ("-5 degrees coat", False)])  # a dash with no space after it isn't a bullet


class FakeImap:
    """Just enough of imaplib.IMAP4_SSL for gmail_imap()."""

    def __init__(self, n_unread=3):
        self.uids = [str(i).encode() for i in range(1, n_unread + 1)]
        self.fetched = []
        self.alive = True
        self.logged_out = False

    def noop(self):
        if not self.alive:
            raise OSError("connection dropped")
        return "OK", [b""]

    def select(self, mailbox, readonly=False):
        if not self.alive:
            raise OSError("connection dropped")
        return "OK", [str(len(self.uids)).encode()]

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            return "OK", [b" ".join(self.uids)]
        uid = args[0]
        self.fetched.append(uid)
        header = b"From: Someone <a@example.com>\r\nSubject: Hello " + uid + b"\r\n\r\n"
        return "OK", [(b"1 (X-GM-THRID 123 BODY[HEADER] {10}", header)]

    def logout(self):
        self.logged_out = True


class GmailTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(server, "gmail_conn", server.GmailConnection())
        p.start()
        self.addCleanup(p.stop)

    def run_imap(self, n_unread, previews):
        fake = FakeImap(n_unread)
        with mock.patch.object(server, "_imap_login", return_value=fake):
            count, shown = server.gmail_imap("a@example.com", "pw", {"query": "is:unread", "previews": previews})
        return fake, count, shown

    def test_shows_newest_first(self):
        fake, count, shown = self.run_imap(10, 3)
        self.assertEqual(count, 10)
        self.assertEqual([p["uid"] for p in shown], ["10", "9", "8"])

    def test_zero_previews_fetches_nothing(self):
        # regression: uids[-0:] used to fetch (and show) every unread email
        fake, count, shown = self.run_imap(50, 0)
        self.assertEqual(count, 50)
        self.assertEqual(shown, [])
        self.assertEqual(fake.fetched, [])

    def test_shown_emails_arent_downloaded_again(self):
        fake = FakeImap(5)
        g = {"query": "is:unread", "previews": 3}
        first = server._gmail_fetch(fake, g)
        self.assertEqual(fake.fetched, [b"5", b"4", b"3"])
        self.assertEqual(server._gmail_fetch(fake, g), first)        # nothing new: no downloads
        self.assertEqual(len(fake.fetched), 3)
        fake.uids.append(b"6")                                       # a new email: only that one
        count, shown = server._gmail_fetch(fake, g)
        self.assertEqual((count, [p["uid"] for p in shown]), (6, ["6", "5", "4"]))
        self.assertEqual(fake.fetched[3:], [b"6"])
        self.assertEqual(shown[1]["subject"], "Hello 5")
        shown[1]["subject"] = "changed by someone"                   # callers get copies
        self.assertEqual(server._gmail_fetch(fake, g)[1][1]["subject"], "Hello 5")


class GmailConnectionTests(unittest.TestCase):
    """One IMAP login is reused across polls instead of logging in every 30 seconds."""

    def setUp(self):
        self.logins = []

        def login(address, password, readonly=True):
            m = FakeImap()
            self.logins.append((address, password, m))
            return m
        p = mock.patch.object(server, "_imap_login", side_effect=login)
        p.start()
        self.addCleanup(p.stop)
        self.conn = server.GmailConnection()
        self.g = {"query": "is:unread", "previews": 1}

    def poll(self, address="a@example.com", password="pw"):
        return self.conn.run(address, password, lambda m: server._gmail_fetch(m, self.g))

    def test_reuses_connection(self):
        for _ in range(5):
            self.assertEqual(self.poll()[0], 3)
        self.assertEqual(len(self.logins), 1)

    def test_reconnects_when_dropped(self):
        self.poll()
        self.logins[0][2].alive = False
        self.poll()
        self.assertEqual(len(self.logins), 2)
        self.assertTrue(self.logins[0][2].logged_out)

    def test_reconnects_when_password_changes(self):
        self.poll(password="old")
        self.poll(password="new")
        self.assertEqual([x[1] for x in self.logins], ["old", "new"])

    def test_error_drops_connection(self):
        self.poll()
        with self.assertRaises(RuntimeError):
            self.conn.run("a@example.com", "pw", lambda m: (_ for _ in ()).throw(RuntimeError("boom")))
        self.poll()
        self.assertEqual(len(self.logins), 2)

    def test_close(self):
        self.poll()
        self.conn.close()
        self.assertTrue(self.logins[0][2].logged_out)
        self.poll()
        self.assertEqual(len(self.logins), 2)


class UpdateCheckTests(unittest.TestCase):
    def check(self, release, current="1.1.0", enabled=True):
        with mock.patch.object(server, "VERSION", current), mock.patch.object(server, "http_json", return_value=release):
            server.poll_updates({"check_updates": enabled})
        return server.state["update"]

    def release(self, tag, **kw):
        r = {"tag_name": tag, "html_url": f"{server.RELEASES_PAGE}tag/{tag}"}
        r.update(kw)
        return r

    def test_newer(self):
        self.assertEqual(self.check(self.release("v1.10.0"), current="1.9.3")["version"], "1.10.0")

    def test_same_or_older(self):
        self.assertIsNone(self.check(self.release("v1.1.0")))
        self.assertIsNone(self.check(self.release("v1.0.9")))

    def test_ignores_prerelease_and_odd_links(self):
        self.assertIsNone(self.check(self.release("v9.0.0", prerelease=True)))
        self.assertIsNone(self.check({"tag_name": "v9.0.0", "html_url": "https://evil.example/x"}))
        self.assertIsNone(self.check({"tag_name": "v9.0.0", "html_url": "https://github.com/someone/else/releases/tag/v9.0.0"}))
        self.assertIsNone(self.check(self.release("nightly")))

    def test_no_releases_clears_an_old_error(self):
        server.set_error("updates", "offline")
        err = urllib.error.HTTPError(server.RELEASES_API, 404, "Not Found", None, None)
        with mock.patch.object(server, "http_json", side_effect=err):
            server.poll_updates({"check_updates": True})
        self.assertNotIn("updates", server.state["errors"])
        self.assertIsNone(server.state["update"])

    def test_can_be_turned_off(self):
        with mock.patch.object(server, "http_json") as h:
            server.poll_updates({"check_updates": False})
        h.assert_not_called()
        self.assertIsNone(server.state["update"])


class WeatherTests(unittest.TestCase):
    """The weather card's data, from a canned Open-Meteo answer."""

    def forecast(self):
        days = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12"]
        hours = [f"2026-12-07T{h:02d}:00" for h in range(24)] + [f"2026-12-08T{h:02d}:00" for h in range(24)]
        return {
            "current": {"time": "2026-12-07T10:15", "temperature_2m": 7.4, "apparent_temperature": 4.2,
                        "weather_code": 3, "is_day": 1, "wind_speed_10m": 14.2},
            "daily": {"time": days, "temperature_2m_max": [9.2, 10.6, 8, None, 2.4, 11.5],
                      "temperature_2m_min": [3.1, 2.2, 4.4, 1, -3.4, 6], "weather_code": [3, 0, 61, 3, 71, 95],
                      "precipitation_probability_max": [40, 0, 80, 20, None, 90],
                      "sunrise": [d + "T07:52" for d in days], "sunset": [d + "T15:53" for d in days]},
            "hourly": {"time": hours, "temperature_2m": [5.0] * 48, "weather_code": [3] * 48,
                       "precipitation_probability": [10] * 48},
        }

    def poll(self, data):
        cfg = {"weather": {"latitude": 51.5, "longitude": -0.1, "place": "London", "units": "celsius"}}
        with mock.patch.dict(server.state, {"weather": None, "errors": {}}), \
                mock.patch.object(server, "http_json", return_value=data) as h:
            server.poll_weather(cfg)
            return server.state["weather"], h.call_args[0][0]

    def test_five_day_forecast(self):
        data = self.forecast()
        data["daily"]["temperature_2m_max"][3] = 5.5
        w, url = self.poll(data)
        self.assertIn("forecast_days=6", url)
        self.assertEqual((w["temp"], w["high"], w["low"]), (7, 9, 3))
        self.assertEqual(len(w["hours"]), 5)
        # today is left out: it's the H/L line above
        self.assertEqual([d["date"] for d in w["days"]],
                         ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12"])
        self.assertEqual(w["days"][0], {"date": "2026-12-08", "code": 0, "text": "Clear", "high": 11, "low": 2, "rain": 0})
        self.assertIsNone(w["days"][3]["rain"])

    def test_stops_at_missing_day(self):
        # no gap in the row: Tue, Wed and then nothing, rather than Tue, Wed, Fri
        w, _ = self.poll(self.forecast())
        self.assertEqual([d["date"] for d in w["days"]], ["2026-12-08", "2026-12-09"])
        data = self.forecast()
        data["daily"]["weather_code"][1] = None
        self.assertEqual(self.poll(data)[0]["days"], [])


class PollTimingTests(unittest.TestCase):
    """Pollers retry soon after a failure and notice when the PC wakes from sleep."""

    def test_next_wait(self):
        self.assertEqual(server.next_wait(900, 0), 900)
        self.assertEqual(server.next_wait(900, 1), 60)
        self.assertEqual(server.next_wait(900, 2), 120)
        self.assertEqual(server.next_wait(900, 5), 900)  # never longer than the normal interval
        self.assertEqual(server.next_wait(30, 1), 30)
        self.assertEqual(server.next_wait(12 * 3600, 500), 12 * 3600)

    def test_poke_wakes_it(self):
        ev = threading.Event()
        ev.set()
        self.assertTrue(server.wait_or_wake(ev, 3600))

    def test_waits_the_time(self):
        t = time.monotonic()
        self.assertFalse(server.wait_or_wake(threading.Event(), 0.05, step=0.01))
        self.assertGreaterEqual(time.monotonic() - t, 0.04)

    def test_wakes_after_sleep(self):
        # the wall clock jumps forward while the PC sleeps; the monotonic one may not
        walls = itertools.chain([1000.0], itertools.repeat(1000.0 + 8 * 3600))
        t = time.monotonic()
        self.assertFalse(server.wait_or_wake(threading.Event(), 900, step=0.01,
                                             wall=lambda: next(walls), mono=lambda: 0.0))
        self.assertLess(time.monotonic() - t, 1)

    def test_clock_set_back_doesnt_stretch_the_wait(self):
        walls = itertools.chain([1000.0], itertools.repeat(0.0))
        t = time.monotonic()
        self.assertFalse(server.wait_or_wake(threading.Event(), 0.05, step=0.01, wall=lambda: next(walls)))
        self.assertLess(time.monotonic() - t, 1)

    def test_network_errors(self):
        self.assertTrue(server.is_network_error(urllib.error.URLError("getaddrinfo failed")))
        self.assertTrue(server.is_network_error(TimeoutError()))
        self.assertTrue(server.is_network_error(ConnectionResetError()))
        self.assertFalse(server.is_network_error(urllib.error.HTTPError("u", 404, "Not Found", None, None)))
        self.assertFalse(server.is_network_error(ValueError("city not found")))

    def run_poller(self, results):
        """Run every() with fn reporting the given results in turn; return the waits it chose."""
        name, waits, results = "test-poller", [], list(results)
        done = threading.Event()

        def fn():
            r = results.pop(0)
            if r == "raise":
                raise urllib.error.URLError("no network")
            server.set_error(name, None if r == "ok" else r, offline=r == "offline")

        def fake_wait(ev, secs):
            waits.append(secs)
            if not results:
                done.set()
                raise SystemExit  # ends the poller thread quietly
        self.addCleanup(lambda: (server.set_error(name, None), server.wake.pop(name, None)))
        with mock.patch.object(server, "wait_or_wake", side_effect=fake_wait), mock.patch.object(server, "log"):
            server.every(name, lambda: 900, fn)
            self.assertTrue(done.wait(5))
        return waits

    def test_every_backs_off_then_recovers(self):
        self.assertEqual(self.run_poller(["offline", "raise", "ok", "offline"]), [60, 120, 900, 60])

    def test_other_problems_wait_the_normal_time(self):
        # e.g. a wrong Gmail password: retrying sooner would only hammer the account
        self.assertEqual(self.run_poller(["wrong password", "wrong password"]), [900, 900])

    def test_same_failure_logged_once(self):
        name, calls, done = "test-log-once", [], threading.Event()

        def fn():
            calls.append(1)
            raise RuntimeError("boom" if len(calls) < 4 else "bang")

        def fake_wait(ev, secs):
            if len(calls) >= 5:
                done.set()
                raise SystemExit
        self.addCleanup(lambda: (server.set_error(name, None), server.wake.pop(name, None)))
        with mock.patch.object(server, "wait_or_wake", side_effect=fake_wait), mock.patch.object(server, "log") as log:
            server.every(name, lambda: 3, fn)
            self.assertTrue(done.wait(5))
        self.assertEqual(log.exception.call_count, 2)  # "boom" once, then "bang" once


class WatchedTests(unittest.TestCase):
    """The system and media cards are only read often while the wallpaper is asking for them."""

    def setUp(self):
        for p in (mock.patch.dict(server._wallpaper_asked, {"at": None}), mock.patch.object(server, "poke")):
            p.start()
            self.addCleanup(p.stop)

    def test_watched_while_asking(self):
        self.assertFalse(server.wallpaper_watched())
        server.wallpaper_asking()
        self.assertTrue(server.wallpaper_watched())
        server._wallpaper_asked["at"] -= server.WATCHED_SECONDS + 1
        self.assertFalse(server.wallpaper_watched())

    def test_fresh_numbers_when_it_comes_back(self):
        server.wallpaper_asking()
        server.poke.assert_called_once_with("system", "media")
        server.wallpaper_asking()                                   # still watching: no extra reads
        self.assertEqual(server.poke.call_count, 1)
        server._wallpaper_asked["at"] -= server.WATCHED_SECONDS + 1
        server.wallpaper_asking()
        self.assertEqual(server.poke.call_count, 2)


class CalendarTestCase(unittest.TestCase):
    """A one-event calendar, and the calendar poller's state reset around each test."""

    URL = "https://calendar.example/private-test/basic.ics"

    def setUp(self):
        try:
            import icalendar  # noqa: F401
            import recurring_ical_events  # noqa: F401
        except ImportError:
            self.skipTest("needs icalendar and recurring-ical-events")
        start = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
        fmt = "%Y%m%dT%H%M%SZ"
        self.ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VEVENT\r\n"
                    "UID:1@test\r\nDTSTAMP:" + start.strftime(fmt) + "\r\n"
                    "DTSTART:" + start.strftime(fmt) + "\r\nDTEND:" + (start + timedelta(hours=1)).strftime(fmt) + "\r\n"
                    "SUMMARY:Dentist\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n").encode()
        patches = [mock.patch.dict(server.state, {"events": [], "errors": {}}),
                   mock.patch.dict(server._events_from, {"key": None}),
                   mock.patch.dict(server._ical_cache, clear=True),
                   mock.patch.object(server, "_offline", set()),
                   mock.patch.object(server, "log")]  # keep the expected warnings out of the test output
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def use_events(self, n, minutes=30):
        """Make the calendar have n events, an hour apart from tomorrow 00:00 UTC on, called Event 1, Event 2..."""
        start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        fmt, evs = "%Y%m%dT%H%M%SZ", ""
        for i in range(n):
            s = start + timedelta(hours=i)
            evs += (f"BEGIN:VEVENT\r\nUID:{i}@test\r\nDTSTAMP:{s.strftime(fmt)}\r\nDTSTART:{s.strftime(fmt)}\r\n"
                    f"DTEND:{(s + timedelta(minutes=minutes)).strftime(fmt)}\r\nSUMMARY:Event {i + 1}\r\nEND:VEVENT\r\n")
        self.ics = f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n{evs}END:VCALENDAR\r\n".encode()
        return self.ics

    def poll(self, ok, urls=None, days=30, error=None, shown=None):
        cfg = {"calendar": {"ical_urls": urls or [self.URL], "days_ahead": days}}
        if shown is not None:
            cfg["calendar"]["shown"] = shown
        if ok:
            resp = mock.MagicMock()
            resp.__enter__.return_value.read.return_value = self.ics
            patch = mock.patch.object(server.urllib.request, "urlopen", return_value=resp)
        else:
            patch = mock.patch.object(server.urllib.request, "urlopen",
                                      side_effect=error or urllib.error.URLError("no network"))
        with patch:
            server.poll_calendar(cfg)
        return [e["title"] for e in server.state["events"]]


class CalendarOfflineTests(CalendarTestCase):
    """Losing the network shouldn't blank the calendar card."""

    def test_keeps_events_when_offline(self):
        self.assertEqual(self.poll(ok=True), ["Dentist"])
        self.assertEqual(self.poll(ok=False), ["Dentist"])
        self.assertIn("no network", server.state["errors"]["calendar"])
        self.assertEqual(self.poll(ok=True), ["Dentist"])
        self.assertNotIn("calendar", server.state["errors"])

    def test_drops_events_that_ended_meanwhile(self):
        self.poll(ok=True)
        server.state["events"][0]["end"] = (datetime.now().astimezone() - timedelta(minutes=1)).isoformat()
        self.assertEqual(self.poll(ok=False), [])

    def test_other_links_dont_keep_old_events(self):
        self.poll(ok=True)
        self.assertEqual(self.poll(ok=False, urls=["https://calendar.example/private-other/basic.ics"]), [])

    def test_other_look_ahead_doesnt_keep_old_events(self):
        self.poll(ok=True)
        self.assertEqual(self.poll(ok=False, days=1), [])

    def test_dead_link_doesnt_keep_old_events(self):
        # e.g. the secret address was reset: Google answers 404, so the old events are gone for good
        self.poll(ok=True)
        gone = urllib.error.HTTPError(self.URL, 404, "Not Found", None, None)
        self.assertEqual(self.poll(ok=False, error=gone), [])
        self.assertIn("404", server.state["errors"]["calendar"])


class CalendarShownTests(CalendarTestCase):
    """The card lists as many events as Settings asks for, each once."""

    def test_three_by_default(self):
        self.use_events(10)
        self.assertEqual(self.poll(ok=True), ["Event 1", "Event 2", "Event 3"])

    def test_more_when_asked(self):
        self.use_events(10)
        self.assertEqual(len(self.poll(ok=True, shown=8)), 8)
        self.assertEqual(len(self.poll(ok=True, shown=5)), 5)

    def test_odd_values_mean_three(self):
        self.use_events(10)
        self.assertEqual(len(self.poll(ok=True, shown=1000)), 3)

    def test_only_shown_events_can_be_acted_on(self):
        self.use_events(10)
        self.poll(ok=True, shown=8)
        fourth = server.state["events"][3]["id"]
        self.assertEqual(server._event(fourth)["title"], "Event 4")
        self.poll(ok=True, shown=3)
        with self.assertRaises(ValueError):
            server._event(fourth)

    def test_same_event_in_two_calendars_shows_once(self):
        self.use_events(2)
        other = "https://calendar.example/private-other/basic.ics"
        self.assertEqual(self.poll(ok=True, urls=[self.URL, other]), ["Event 1", "Event 2"])

    def test_events_that_only_start_together_both_show(self):
        # same name and start, but one lasts 30 minutes and the other 3 hours: they're different events
        answers = []
        for ics in (self.use_events(1), self.use_events(1, minutes=180)):
            answers.append(mock.MagicMock())
            answers[-1].__enter__.return_value.read.return_value = ics
        other = "https://calendar.example/private-other/basic.ics"
        with mock.patch.object(server.urllib.request, "urlopen", side_effect=answers):
            server.poll_calendar({"calendar": {"ical_urls": [self.URL, other], "days_ahead": 30}})
        starts = {e["start"] for e in server.state["events"]}
        ends = {e["end"] for e in server.state["events"]}
        self.assertEqual((len(starts), len(ends)), (1, 2))

    def test_offline_keeps_only_as_many_as_shown(self):
        self.use_events(10)
        self.poll(ok=True, shown=8)
        self.assertEqual(len(self.poll(ok=False, shown=3)), 3)


class CalendarCacheTests(CalendarTestCase):
    """An unchanged calendar isn't read again (big ones take seconds of CPU), nor downloaded when the server
    says it hasn't changed."""

    def answer(self, body, headers=None, gzipped=False):
        resp = mock.MagicMock()
        h = dict(headers or {})
        if gzipped:
            body, h["Content-Encoding"] = gzip.compress(body), "gzip"
        resp.__enter__.return_value.read.return_value = body
        resp.__enter__.return_value.headers = h
        return resp

    def run_polls(self, answers, days=30):
        """Poll once per answer (a response or an exception); returns the requests made and the reads done."""
        reads, requests = [], []
        real = server._ical_events

        def counting(data, start, end):
            reads.append(data)
            return real(data, start, end)

        def urlopen(req, timeout=None):
            requests.append(req)
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        with mock.patch.object(server.urllib.request, "urlopen", side_effect=urlopen), \
                mock.patch.object(server, "_ical_events", side_effect=counting):
            for _ in range(len(answers)):
                server.poll_calendar({"calendar": {"ical_urls": [self.URL], "days_ahead": days}})
                self.assertEqual([e["title"] for e in server.state["events"]], ["Dentist"])
        return requests, reads

    def test_same_calendar_read_once(self):
        # Google stamps every download with the time it was made (DTSTAMP): that alone isn't a change
        later = self.ics.replace(b"DTSTAMP:", b"DTSTAMP:2", 1)
        _, reads = self.run_polls([self.answer(self.ics), self.answer(later), self.answer(self.ics, gzipped=True)])
        self.assertEqual(len(reads), 1)

    def test_changed_calendar_read_again(self):
        moved = self.ics.replace(b"SUMMARY:Dentist", b"SUMMARY:Dentist\r\nLOCATION:High St")
        _, reads = self.run_polls([self.answer(self.ics), self.answer(moved)])
        self.assertEqual(len(reads), 2)
        self.assertEqual(server.state["events"][0]["location"], "High St")

    def test_not_modified(self):
        unchanged = urllib.error.HTTPError(self.URL, 304, "Not Modified", None, None)
        requests, reads = self.run_polls([self.answer(self.ics, {"ETag": '"v1"', "Last-Modified": "Wed, 09 Dec 2026 10:00:00 GMT"}),
                                          unchanged])
        self.assertEqual(len(reads), 1)
        self.assertIsNone(requests[0].get_header("If-none-match"))
        self.assertEqual(requests[1].get_header("If-none-match"), '"v1"')
        self.assertEqual(requests[1].get_header("If-modified-since"), "Wed, 09 Dec 2026 10:00:00 GMT")
        self.assertEqual(requests[1].get_header("Accept-encoding"), "gzip")

    def test_read_again_after_a_while_and_for_other_settings(self):
        _, reads = self.run_polls([self.answer(self.ics), self.answer(self.ics)])
        self.assertEqual(len(reads), 1)
        server._ical_cache[self.URL]["at"] -= server.ICAL_REUSE        # half a day later
        _, reads = self.run_polls([self.answer(self.ics)])
        self.assertEqual(len(reads), 1)
        _, reads = self.run_polls([self.answer(self.ics)], days=7)    # another look-ahead
        self.assertEqual(len(reads), 1)

    def test_removed_links_are_forgotten(self):
        self.run_polls([self.answer(self.ics)])
        server.poll_calendar({"calendar": {"ical_urls": [], "days_ahead": 30}})
        self.assertEqual(server._ical_cache, {})


class DownloadTests(unittest.TestCase):
    def get(self, body, headers):
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = body
        resp.__enter__.return_value.headers = headers
        with mock.patch.object(server.urllib.request, "urlopen", return_value=resp) as u:
            data = server.http_get("https://example.com/x")[0]
        return data, u.call_args[0][0]

    def test_gzip(self):
        data, req = self.get(gzip.compress(b'{"a": 1}'), {"Content-Encoding": "gzip"})
        self.assertEqual(data, b'{"a": 1}')
        self.assertEqual(req.get_header("Accept-encoding"), "gzip")
        self.assertEqual(self.get(b"plain", {})[0], b"plain")

    def test_too_big_to_unpack(self):
        with mock.patch.object(server, "DOWNLOAD_MAX", 1000), self.assertRaises(ValueError):
            self.get(gzip.compress(b"x" * 5000), {"Content-Encoding": "gzip"})


class HttpSecurityTests(TempDataDir):
    """The local server must refuse other websites and anything not on the allow-list."""

    def setUp(self):
        super().setUp()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r

    def post(self, path, body, **extra):
        h = {"Content-Type": "application/json", "X-Wallpaper": "1"}
        h.update(extra)
        return self.request("POST", path, json.dumps(body), h)

    def test_state(self):
        status, data, _ = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertIn("calendar_days", json.loads(data))

    def test_rejects_foreign_host(self):
        status, _, _ = self.request("GET", "/api/state", headers={"Host": "evil.example:80"})
        self.assertEqual(status, 403)

    def test_no_cors_header(self):
        _, _, r = self.request("GET", "/api/state")
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))

    def test_post_needs_custom_header(self):
        status, _, _ = self.request("POST", "/api/notes", json.dumps({"action": "add", "text": "x"}),
                                    {"Content-Type": "application/json"})
        self.assertEqual(status, 403)

    def test_post_rejects_other_origin(self):
        status, _, _ = self.post("/api/notes", {"action": "add", "text": "x"}, Origin="https://evil.example")
        self.assertEqual(status, 403)

    def test_post_unknown_path(self):
        status, _, _ = self.post("/api/shutdown", {})
        self.assertEqual(status, 403)

    def test_add_note(self):
        status, data, _ = self.post("/api/notes", {"action": "add", "text": "buy milk"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["notes"][-1]["text"], "buy milk")

    def test_gmail_action_only_for_shown_email(self):
        status, data, _ = self.post("/api/gmail", {"action": "open", "uid": "12345"})
        self.assertEqual(status, 400)
        self.assertFalse(json.loads(data)["ok"])

    def test_wallpaper_page_counts_as_showing(self):
        seen = threading.Event()
        with mock.patch.object(server, "_wallpaper_seen", seen), mock.patch.dict(server._wallpaper_asked, {"at": None}):
            self.request("GET", "/settings")
            self.request("GET", "/api/state", headers={"Host": "evil.example:80"})
            self.assertFalse(seen.is_set())
            self.assertFalse(server.wallpaper_watched())
            self.request("GET", "/api/state")
            self.assertTrue(seen.is_set())
            self.assertTrue(server.wallpaper_watched())


    def test_pages_have_a_strict_policy(self):
        for path, name in (("/", "index.html"), ("/settings", "settings.html"), ("/phone", "phone.html"),
                           ("/settings.html?x=1", "settings.html")):
            status, data, r = self.request("GET", path)
            self.assertEqual(status, 200, path)
            with open(os.path.join(server.WEB_DIR, name), "rb") as f:
                self.assertEqual(data, f.read())
            csp = r.getheader("Content-Security-Policy")
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertIn("connect-src 'self'", csp)
            self.assertNotIn("unsafe-inline", csp.split("script-src")[1].split(";")[0])
            # every script on the page is allowed by its hash, and nothing else is
            scripts = server.SCRIPT_RE.findall(data)
            self.assertEqual(len(scripts), data.count(b"<script"), f"{name}: a <script> the policy doesn't cover")
            for src in scripts:
                h = base64.b64encode(hashlib.sha256(src.replace(b"\r\n", b"\n")).digest()).decode()
                self.assertIn(f"'sha256-{h}'", csp)
            self.assertEqual(r.getheader("X-Frame-Options"), "DENY")
            self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")

    def test_policy_matches_windows_line_ends(self):
        with open(os.path.join(server.WEB_DIR, "settings.html"), "rb") as f:
            lf = f.read().replace(b"\r\n", b"\n")
        web = os.path.join(self.dir, "web")
        os.makedirs(web)
        with open(os.path.join(web, "settings.html"), "wb") as f:
            f.write(lf.replace(b"\n", b"\r\n"))      # how git checks it out on Windows
        with mock.patch.object(server, "WEB_DIR", web), mock.patch.dict(server._pages, clear=True):
            _, crlf_csp = server.page_with_policy("settings.html")
        with open(os.path.join(web, "settings.html"), "wb") as f:
            f.write(lf)
        os.utime(os.path.join(web, "settings.html"), (1, 1))
        with mock.patch.object(server, "WEB_DIR", web), mock.patch.dict(server._pages, clear=True):
            _, lf_csp = server.page_with_policy("settings.html")
        self.assertEqual(crlf_csp, lf_csp)

    def test_nothing_else_is_served(self):
        for path in ("/LICENSE", "/favicon.ico", "/../server.py", "/web/index.html", "/index.htm"):
            self.assertEqual(self.request("GET", path)[0], 404, path)
        status, _, r = self.request("GET", "/api/state")
        self.assertEqual(r.getheader("Cross-Origin-Resource-Policy"), "same-origin")

    def test_negative_length_refused(self):
        status, _, _ = self.request("POST", "/api/notes", b"{}", {"Content-Type": "application/json", "X-Wallpaper": "1",
                                                                  "Content-Length": "-1"})
        self.assertEqual(status, 400)


class GmailTlsTests(unittest.TestCase):
    """The Gmail login must check Gmail's certificate, or the app password could be read on a hostile network."""

    def test_login_checks_the_certificate(self):
        with mock.patch.object(server.imaplib, "IMAP4_SSL") as imap:
            server._imap_login("someone@gmail.com", "abcd efgh ijkl mnop")
        ctx = imap.call_args.kwargs["ssl_context"]
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_password_not_sent_to_an_impostor(self):
        from tests.fakephone import make_cert
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        cert, key, _ = make_cert("not-gmail", tmp)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        heard = []

        def fake_gmail():
            c, _ = listener.accept()
            try:
                s = ctx.wrap_socket(c, server_side=True)
                s.sendall(b"* OK IMAP4rev1 ready\r\n")
                for line in s.makefile("rb"):
                    heard.append(line)
                    tag = line.split(b" ")[0]
                    s.sendall(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK done\r\n")
            except (ssl.SSLError, OSError):
                pass
        threading.Thread(target=fake_gmail, daemon=True).start()
        real = socket.create_connection

        def to_impostor(addr, *a, **kw):   # as on a hostile Wi-Fi: imap.gmail.com leads somewhere else
            return real(("127.0.0.1", listener.getsockname()[1]) if addr[0] == "imap.gmail.com" else addr, *a, **kw)
        with mock.patch("socket.create_connection", to_impostor):
            with self.assertRaisesRegex(ValueError, "secure connection"):
                server.gmail_login("someone@gmail.com", "abcd efgh ijkl mnop")
        time.sleep(0.2)
        self.assertFalse([l for l in heard if b"LOGIN" in l.upper()])


class FromPhoneTests(unittest.TestCase):
    def test_files_from_the_phone_are_marked(self):
        with mock.patch.object(server, "mark_from_internet") as mark:
            server.phone_shared("file", {"id": 1, "path": "C:\\x\\photo.jpg"})
        mark.assert_called_once_with("C:\\x\\photo.jpg")

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_mark_of_the_web(self):
        fd, path = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)
        self.addCleanup(os.remove, path)
        server.mark_from_internet(path)
        with open(path + ":Zone.Identifier", encoding="ascii") as f:
            self.assertIn("ZoneId=3", f.read())


TASK_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


class AutostartTests(TempDataDir):
    """Starting at sign-in: a Task Scheduler task, with a Startup shortcut as the fallback."""

    def setUp(self):
        super().setUp()
        self.lnk = os.path.join(self.dir, "Startup", "DeskPulse.lnk")
        os.makedirs(os.path.dirname(self.lnk))
        self.calls, self.task_xml, self.results = [], None, {}
        for p in (mock.patch.object(server, "IS_WINDOWS", True),
                  mock.patch.object(server, "startup_shortcut", lambda: self.lnk),
                  mock.patch.object(server, "startup_folder", lambda: os.path.dirname(self.lnk)),
                  mock.patch.object(server, "current_user_id", lambda: "S-1-5-21-1-2-3-1001"),
                  mock.patch.object(server, "run_hidden", self.fake_run),
                  mock.patch.dict(server._autostart_cache, {"at": None, "on": None})):
            p.start()
            self.addCleanup(p.stop)

    def fake_run(self, args, timeout=30, env=None):
        self.calls.append(args)
        verb = args[1] if args[0] == "schtasks" else args[0]
        if verb == "/Create":
            with open(args[args.index("/XML") + 1], encoding="utf-16") as f:
                self.task_xml = f.read()
        return self.results.get(verb, (0, ""))

    def test_task_definition(self):
        xml = server.autostart_task_xml("S-1-5-21-9", r"C:\Apps & Co\DeskPulse.exe", "--at-sign-in", r"C:\Apps & Co")
        root = ET.fromstring(xml.encode("utf-16"))
        get = lambda path: root.find(path, TASK_NS).text
        self.assertEqual(get("t:Triggers/t:LogonTrigger/t:UserId"), "S-1-5-21-9")  # only my own sign-in
        self.assertEqual(get("t:Principals/t:Principal/t:UserId"), "S-1-5-21-9")
        self.assertEqual(get("t:Principals/t:Principal/t:LogonType"), "InteractiveToken")
        self.assertEqual(get("t:Principals/t:Principal/t:RunLevel"), "LeastPrivilege")
        self.assertEqual(get("t:Settings/t:DisallowStartIfOnBatteries"), "false")  # laptops on battery too
        self.assertEqual(get("t:Settings/t:StopIfGoingOnBatteries"), "false")
        self.assertEqual(get("t:Settings/t:ExecutionTimeLimit"), "PT0S")  # never stopped after 3 days
        self.assertEqual(get("t:Actions/t:Exec/t:Command"), '"C:\\Apps & Co\\DeskPulse.exe"')
        self.assertEqual(get("t:Actions/t:Exec/t:Arguments"), "--at-sign-in")
        self.assertIsNone(root.find("t:Triggers/t:LogonTrigger/t:Delay", TASK_NS))  # no delay

    def test_command_for_the_exe(self):
        with mock.patch.object(server, "FROZEN", True), \
                mock.patch.object(server.sys, "executable", os.path.join(self.dir, "DeskPulse.exe")):
            exe, args, wd = server.autostart_command()
        self.assertEqual(exe, os.path.join(self.dir, "DeskPulse.exe"))
        self.assertEqual(args, "--at-sign-in")
        self.assertEqual(wd, self.dir)

    def test_command_from_source(self):
        with mock.patch.object(server, "FROZEN", False):
            exe, args, wd = server.autostart_command()
        self.assertIn(os.path.abspath(server.__file__), args)
        self.assertTrue(args.endswith(" --at-sign-in"))

    def test_on_creates_the_task_and_drops_the_old_shortcut(self):
        open(self.lnk, "w").close()
        self.assertTrue(server.set_autostart(True))
        create = next(c for c in self.calls if c[:2] == ["schtasks", "/Create"])
        self.assertEqual(create[create.index("/TN") + 1], "DeskPulse")
        self.assertIn("S-1-5-21-1-2-3-1001", self.task_xml)
        self.assertFalse(os.path.exists(create[create.index("/XML") + 1]))  # temp file cleaned up
        self.assertFalse(os.path.exists(self.lnk))

    def test_on_falls_back_to_a_startup_shortcut(self):
        self.results["/Create"] = (1, "ERROR: Access is denied.")
        made = []
        with mock.patch.object(server, "_make_startup_shortcut", lambda *a: made.append(a) or True):
            self.assertTrue(server.set_autostart(True))
        self.assertEqual(len(made), 1)
        self.assertIn("--at-sign-in", made[0][1])

    def test_off_removes_task_and_shortcut(self):
        open(self.lnk, "w").close()
        self.results["/Query"] = (1, "ERROR: The system cannot find the file specified.")
        self.assertTrue(server.set_autostart(False))
        self.assertIn(["schtasks", "/Delete", "/TN", "DeskPulse", "/F"], self.calls)
        self.assertFalse(os.path.exists(self.lnk))

    def test_state(self):
        self.results["/Query"] = (0, "<Task><Settings><Enabled>true</Enabled></Settings></Task>")
        self.assertTrue(server.autostart_state())
        server._autostart_cache["at"] = None
        self.results["/Query"] = (0, "<Task><Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>"
                                     "<Settings><IdleSettings/><Enabled>false</Enabled></Settings></Task>")
        self.assertFalse(server.autostart_state())  # switched off in Task Scheduler
        server._autostart_cache["at"] = None
        self.results["/Query"] = (1, "not found")
        self.assertFalse(server.autostart_state())
        open(self.lnk, "w").close()
        server._autostart_cache["at"] = None
        self.assertTrue(server.autostart_state())  # an older install's shortcut

    def test_state_is_cached(self):
        self.results["/Query"] = (1, "not found")
        server.autostart_state()
        server.autostart_state()
        self.assertEqual(sum(c[1] == "/Query" for c in self.calls), 1)

    def test_settings_switch(self):
        self.results["/Query"] = (1, "not found")
        self.assertFalse(server.get_settings()["autostart"])
        with mock.patch.object(server, "set_autostart", return_value=True) as sa:
            server.save_settings({"autostart": True})
        sa.assert_called_once_with(True)
        with mock.patch.object(server, "set_autostart", return_value=False):
            with self.assertRaises(ValueError):
                server.save_settings({"autostart": True})

    def test_installer_flag(self):
        for argv, want in ((["--autostart", "on"], True), (["--autostart", "off"], False)):
            with mock.patch.object(server.sys, "argv", ["DeskPulse.exe"] + argv), \
                    mock.patch.object(server, "set_autostart", return_value=True) as sa, \
                    self.assertRaises(SystemExit) as ex:
                server.main()
            sa.assert_called_once_with(want)
            self.assertEqual(ex.exception.code, 0)


class AutostartElsewhereTests(TempDataDir):
    @unittest.skipIf(server.IS_WINDOWS, "Windows has it")
    def test_not_offered(self):
        self.assertIsNone(server.get_settings()["autostart"])
        self.assertFalse(server.set_autostart(True))
        server.save_settings({"autostart": True})  # ignored, no error


@unittest.skipUnless(server.IS_WINDOWS and os.environ.get("CI"), "creates a real scheduled task: CI only")
class RealSignInTaskTests(TempDataDir):
    """On the Windows CI runner: Task Scheduler accepts the definition, and it can be removed again."""

    def test_create_and_remove(self):
        name = f"DeskPulse-test-{os.getpid()}"
        lnk = os.path.join(self.dir, "DeskPulse.lnk")
        with mock.patch.object(server, "AUTOSTART_TASK", name), \
                mock.patch.object(server, "startup_shortcut", lambda: lnk):
            try:
                self.assertTrue(server.current_user_id().startswith("S-1-"))
                self.assertTrue(server.set_autostart(True))
                self.assertTrue(server.autostart_task_on())
                code, out = server.run_hidden(["schtasks", "/Query", "/TN", name, "/XML"])
                self.assertIn("<LogonType>InteractiveToken</LogonType>", out)
                self.assertFalse(os.path.exists(lnk))  # the task, not the fallback
            finally:
                self.assertTrue(server.set_autostart(False))
            self.assertFalse(server.autostart_task_on())


class WallpaperCheckTests(unittest.TestCase):
    """Putting the wallpaper back when Lively skipped it at start-up."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.wp = os.path.join(self.dir, "Library", "wallpapers", "deskpulse")
        os.makedirs(self.wp)
        self.info("DeskPulse")

    def info(self, title):
        with open(os.path.join(self.wp, "LivelyInfo.json"), "w", encoding="utf-8-sig") as f:
            json.dump({"Title": title, "Type": 1}, f)

    def layout(self, items, raw=None):
        with open(os.path.join(self.dir, "WallpaperLayout.json"), "w", encoding="utf-8-sig") as f:
            f.write(raw if raw is not None else json.dumps(items))

    def entry(self, primary=True, path=None):
        return {"LivelyScreen": {"DeviceName": "\\\\.\\DISPLAY1", "IsPrimary": primary}, "LivelyInfoPath": path or self.wp}

    def test_finds_deskpulse_on_the_main_screen(self):
        self.layout([self.entry()])
        self.assertEqual(server.lively_deskpulse_folder(self.dir), self.wp)

    def test_older_name(self):
        self.info("Unread Wallpaper")
        self.layout([self.entry()])
        self.assertEqual(server.lively_deskpulse_folder(self.dir), self.wp)

    def test_other_wallpaper_or_screen_left_alone(self):
        self.info("Some video")
        self.layout([self.entry()])
        self.assertIsNone(server.lively_deskpulse_folder(self.dir))
        self.info("DeskPulse")
        self.layout([self.entry(primary=False)])
        self.assertIsNone(server.lively_deskpulse_folder(self.dir))
        self.layout([self.entry(path=os.path.join(self.dir, "gone"))])
        self.assertIsNone(server.lively_deskpulse_folder(self.dir))

    def test_missing_or_broken_layout(self):
        self.assertIsNone(server.lively_deskpulse_folder(self.dir))
        for raw in ("{broken", "{}", "[1, null, {}]", '[{"LivelyScreen": {"IsPrimary": true}, "LivelyInfoPath": 5}]'):
            self.layout(None, raw=raw)
            self.assertIsNone(server.lively_deskpulse_folder(self.dir))

    def test_reshow_asks_lively(self):
        with mock.patch.object(server, "find_lively", return_value="Lively.exe"), \
                mock.patch.object(server, "lively_deskpulse_folder", return_value=self.wp), \
                mock.patch.object(server, "lively_running", return_value=True), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            self.assertTrue(server.reshow_wallpaper())
        self.assertEqual(popen.call_args[0][0], ["Lively.exe", "setwp", "--file", self.wp])

    def test_reshow_doesnt_start_lively_or_change_another_wallpaper(self):
        for running, folder in ((False, self.wp), (True, None)):
            with mock.patch.object(server, "find_lively", return_value="Lively.exe"), \
                    mock.patch.object(server, "lively_deskpulse_folder", return_value=folder), \
                    mock.patch.object(server, "lively_running", return_value=running), \
                    mock.patch.object(server.subprocess, "Popen") as popen:
                self.assertFalse(server.reshow_wallpaper())
            popen.assert_not_called()

    def test_watch_tries_a_few_times(self):
        seen = threading.Event()
        with mock.patch.object(server, "reshow_wallpaper") as reshow:
            server.watch_wallpaper(tries=(0, 0, 0), seen=seen)
        self.assertEqual(reshow.call_count, 3)

    def test_watch_stops_once_the_wallpaper_shows(self):
        seen = threading.Event()
        with mock.patch.object(server, "reshow_wallpaper", side_effect=lambda: seen.set()) as reshow:
            server.watch_wallpaper(tries=(0, 0, 0), seen=seen)
        self.assertEqual(reshow.call_count, 1)
        seen.set()
        with mock.patch.object(server, "reshow_wallpaper") as reshow:
            server.watch_wallpaper(tries=(0, 0), seen=seen)
        reshow.assert_not_called()

    def test_watch_survives_errors(self):
        with mock.patch.object(server, "reshow_wallpaper", side_effect=OSError("boom")) as reshow:
            server.watch_wallpaper(tries=(0, 0), seen=threading.Event())
        self.assertEqual(reshow.call_count, 2)


if __name__ == "__main__":
    unittest.main()
