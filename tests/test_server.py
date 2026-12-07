"""Tests for the DeskPulse backend. Run from the repo folder with:  python -m unittest

They use a temporary data folder and never touch your real settings, Gmail, calendar or media.
The Windows-only parts (system stats, Credential Manager, media) are skipped on other systems.
"""

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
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

    def test_unknown_look_values_ignored(self):
        server.save_settings({"look": {"theme": "<script>", "size": "large"}})
        look = server.load_config()["look"]
        self.assertEqual(look["theme"], "auto")
        self.assertEqual(look["size"], "large")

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
        r = {"tag_name": tag, "html_url": f"https://github.com/samBot02/deskpulse/releases/tag/{tag}"}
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
        self.assertIsNone(self.check(self.release("nightly")))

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

    def test_five_day_forecast(self):
        cfg = {"weather": {"latitude": 51.5, "longitude": -0.1, "place": "London", "units": "celsius"}}
        with mock.patch.dict(server.state, {"weather": None, "errors": {}}), \
                mock.patch.object(server, "http_json", return_value=self.forecast()) as h:
            server.poll_weather(cfg)
            w = server.state["weather"]
        self.assertIn("forecast_days=6", h.call_args[0][0])
        self.assertEqual((w["temp"], w["high"], w["low"]), (7, 9, 3))
        self.assertEqual(len(w["hours"]), 5)
        # today is left out (it's the H/L above), and a day with missing temperatures is skipped
        self.assertEqual([d["date"] for d in w["days"]], ["2026-12-08", "2026-12-09", "2026-12-11", "2026-12-12"])
        self.assertEqual(w["days"][0], {"date": "2026-12-08", "code": 0, "text": "Clear", "high": 11, "low": 2, "rain": 0})
        self.assertIsNone(w["days"][2]["rain"])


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


if __name__ == "__main__":
    unittest.main()
