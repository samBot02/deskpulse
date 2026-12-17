"""Tests for phone.py against a pretend phone. Runs on any OS:  python -m unittest discover tests"""
import base64
import hashlib
import json
import os
import shutil
import socket
import ssl
import struct
import sys
import tempfile
import time
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import phone  # noqa: E402
from tests.fakephone import FakePhone  # noqa: E402

HOST = "127.0.0.1"


def png(w=32, h=32):
    raw = b"".join(b"\x00" + bytes([30, 200, 90, 255]) * w for _ in range(h))
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b""))


def wait(fn, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return fn()


class LinkTestCase(unittest.TestCase):
    """Starts a phone link in a temporary folder; helpers to connect and pair pretend phones."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.secret = {}
        self.rang = []
        self.link = self.new_link()
        self.link.start()
        self.assertTrue(self.link.running, self.link.error)
        self.phones = []

    def tearDown(self):
        for p in self.phones:
            p.close()
        self.link.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_link(self):
        return phone.PhoneLink(os.path.join(self.tmp, "data"), lambda: self.secret.get("pw"),
                               lambda v: self.secret.__setitem__("pw", v), hostname="TEST-PC",
                               udp_port=0, broadcast_port=9, on_find_pc=self.rang.append, use_mdns=False)

    def phone(self, **kw):
        p = FakePhone(self.link.ident.cert_path, self.tmp, **kw)
        p.connect(HOST, self.link.tcp_port)
        self.phones.append(p)
        wait(lambda: self.dev(p.id))
        return p

    def dev(self, did):
        return next((d for d in self.link.devices_info()["devices"] if d["id"] == did), None)

    def pair(self, p):
        ts = int(time.time())
        p.send("kdeconnect.pair", {"pair": True, "timestamp": ts})
        self.assertTrue(wait(lambda: self.dev(p.id)["pair"] == "incoming"))
        self.link.accept_pair(p.id)
        self.assertEqual(p.expect("kdeconnect.pair")["body"], {"pair": True})
        self.assertEqual(p.expect("kdeconnect.notification.request")["body"], {"request": True})
        return ts


class PhoneLinkTest(LinkTestCase):
    def test_handshake_and_pairing(self):
        p = self.phone()
        self.assertEqual(p.pc_identity["deviceId"], self.link.ident.device_id)
        self.assertEqual(phone.cert_common_name(p.pc_der), self.link.ident.device_id)
        self.assertEqual(self.dev(p.id)["pair"], "unpaired")
        p.send("kdeconnect.battery", {"currentCharge": 50, "isCharging": False})
        time.sleep(0.3)
        self.assertIsNone(self.link.devices[p.id].battery, "unpaired phones are ignored")
        ts = int(time.time())
        p.send("kdeconnect.pair", {"pair": True, "timestamp": ts})
        self.assertTrue(wait(lambda: self.dev(p.id)["pair"] == "incoming"))
        self.assertEqual(self.dev(p.id)["code"], phone.verification_code(p.der, p.pc_der, ts))
        self.link.accept_pair(p.id)
        self.assertEqual(p.expect("kdeconnect.pair")["body"], {"pair": True})
        self.assertEqual(p.expect("kdeconnect.notification.request")["body"], {"request": True})
        self.assertIsNotNone(p.expect("kdeconnect.connectivity_report.request"))
        with open(self.link.ident.state_path) as f:
            self.assertIn(p.id, json.load(f)["trusted"])

    def test_phone_data_and_actions(self):
        p = self.phone()
        self.pair(p)
        p.send("kdeconnect.battery", {"currentCharge": 76, "isCharging": True})
        p.send("kdeconnect.connectivity_report", {"signalStrengths": {"1": {"networkType": "5G", "signalStrength": 3},
                                                                      "2": {"networkType": "LTE", "signalStrength": 1}}})
        icon = png()
        md5 = hashlib.md5(icon).hexdigest()
        now = int(time.time() * 1000)
        p.send("kdeconnect.notification", {"id": "n1", "appName": "WhatsApp", "title": "Mum", "text": "Dinner?",
                                           "time": str(now), "isClearable": True, "payloadHash": md5}, payload=icon)
        p.send("kdeconnect.notification", {"id": "n2", "appName": "Gmail", "title": "Bank", "text": "<b>x</b>",
                                           "time": str(now - 60000), "isClearable": False})
        p.send("kdeconnect.telephony", {"event": "ringing", "contactName": "Mum", "phoneNumber": "+44 7700 900123",
                                        "phoneThumbnail": base64.b64encode(png(8, 8)).decode()})
        d = wait(lambda: (lambda d: d if d and d["call"] and len(d["notifications"]) == 2 and d["signal"] else None)(
            self.link.snapshot()["device"]))
        self.assertEqual(d["battery"], {"charge": 76, "charging": True, "low": False})
        self.assertEqual(d["signal"], {"type": "5G", "strength": 3})
        self.assertEqual([n["id"] for n in d["notifications"]], ["n1", "n2"])
        self.assertEqual(d["call"]["event"], "ringing")
        self.assertEqual(wait(lambda: self.link.icon(md5)), icon)

        self.link.ring()
        self.assertIsNotNone(p.expect("kdeconnect.findmyphone.request"))
        self.link.mute_call()
        self.assertIsNotNone(p.expect("kdeconnect.telephony.request_mute"))
        self.link.dismiss("n1")
        self.assertEqual(p.expect("kdeconnect.notification.request")["body"], {"cancel": "n1"})
        with self.assertRaises(ValueError):
            self.link.dismiss("not-there")
        p.send("kdeconnect.telephony", {"event": "ringing", "isCancel": True})
        self.assertTrue(wait(lambda: self.link.snapshot()["device"]["call"] is None))
        p.send("kdeconnect.findmyphone.request", {})
        self.assertTrue(wait(lambda: self.link.snapshot()["find_pc"]))
        self.assertEqual(self.rang, [True])
        self.link.set_pc_battery(55, False)
        self.assertEqual(p.expect("kdeconnect.battery")["body"]["currentCharge"], 55)

    def test_impostor_refused(self):
        p = self.phone()
        self.pair(p)
        other = FakePhone(self.link.ident.cert_path, os.path.join(self.tmp), dev_id=p.id)  # same id, new key
        with self.assertRaises(Exception):
            other.connect(HOST, self.link.tcp_port)
        other.close()
        self.assertTrue(self.link.snapshot()["device"]["connected"])

    def impostor(self, p):
        """Someone else on the network using this phone's id (it isn't secret), with a key of their own."""
        folder = os.path.join(self.tmp, "impostor")
        os.makedirs(folder, exist_ok=True)
        other = FakePhone(self.link.ident.cert_path, folder, dev_id=p.id, name=p.name)
        other.connect(HOST, self.link.tcp_port)
        self.phones.append(other)
        return other

    def test_impostor_cant_take_over_a_pairing_request(self):
        p = self.phone()
        p.send("kdeconnect.pair", {"pair": True, "timestamp": int(time.time())})
        self.assertTrue(wait(lambda: self.dev(p.id)["pair"] == "incoming"))
        self.impostor(p)
        self.assertTrue(wait(lambda: self.dev(p.id)["pair"] == "unpaired"))
        with self.assertRaises(ValueError):      # the Accept the user saw, with the real phone's code
            self.link.accept_pair(p.id)
        self.assertNotIn(p.id, self.link.ident.data["trusted"])

    def test_impostor_cant_answer_our_pairing_request(self):
        p = self.phone()
        self.link.request_pair(p.id)
        self.assertEqual(p.expect("kdeconnect.pair")["body"]["pair"], True)
        other = self.impostor(p)
        self.assertTrue(wait(lambda: self.dev(p.id)["pair"] == "unpaired"))
        other.send("kdeconnect.pair", {"pair": True})       # "yes" from the wrong device
        time.sleep(0.5)
        self.assertNotEqual(self.dev(p.id)["pair"], "paired")
        self.assertNotIn(p.id, self.link.ident.data["trusted"])

    def test_pairing_survives_a_reconnect_with_the_same_key(self):
        p = self.phone()
        p.send("kdeconnect.pair", {"pair": True, "timestamp": int(time.time())})
        self.assertTrue(wait(lambda: self.dev(p.id)["pair"] == "incoming"))
        code = self.dev(p.id)["code"]
        again = FakePhone(self.link.ident.cert_path, os.path.join(self.tmp), dev_id=p.id)
        again.cp, again.kp, again.der, again.ctx = p.cp, p.kp, p.der, p.ctx     # the same phone, new connection
        again.connect(HOST, self.link.tcp_port)
        self.phones.append(again)
        time.sleep(0.3)
        self.assertEqual((self.dev(p.id)["pair"], self.dev(p.id)["code"]), ("incoming", code))
        self.link.accept_pair(p.id)
        self.assertEqual(again.expect("kdeconnect.pair")["body"], {"pair": True})
        self.assertEqual(self.link.ident.data["trusted"][p.id]["cert"], ssl.DER_cert_to_PEM_cert(p.der))

    def test_long_hello_is_cut_off(self):
        s = socket.create_connection((HOST, self.link.tcp_port), 5)
        s.settimeout(5)
        try:
            s.sendall(b"x" * (phone.MAX_HELLO + 100))
            self.assertEqual(s.recv(10), b"")
        except ConnectionError:
            pass                                    # closed while we were still sending: also fine
        finally:
            s.close()

    def test_wrong_clock_refused(self):
        p = self.phone()
        p.send("kdeconnect.pair", {"pair": True, "timestamp": int(time.time()) - 7200})
        self.assertEqual(p.expect("kdeconnect.pair")["body"], {"pair": False})

    def test_protocol7_and_unpair(self):
        p = self.phone(proto=7)
        self.link.request_pair(p.id)
        self.assertEqual(p.expect("kdeconnect.pair")["body"], {"pair": True})
        p.send("kdeconnect.pair", {"pair": True})
        self.assertTrue(wait(lambda: self.dev(p.id)["pair"] == "paired"))
        self.link.unpair(p.id)
        self.assertEqual(p.expect("kdeconnect.pair")["body"], {"pair": False})
        self.assertIsNone(wait(lambda: self.dev(p.id) and self.dev(p.id)["pair"] == "paired" or None, 0.5))

    def test_identity_survives_restart(self):
        p = self.phone()
        self.pair(p)
        did = self.link.ident.device_id
        self.link.stop()
        self.link = self.new_link()
        self.link.start()
        self.assertEqual(self.link.ident.device_id, did)
        self.assertEqual(self.dev(p.id)["pair"], "paired")
        with open(self.link.ident.key_path, "rb") as f:
            self.assertIn(b"ENCRYPTED", f.read())
        self.link.stop()
        self.secret.clear()          # key password lost: start over with a new identity
        self.link = self.new_link()
        self.link.start()
        self.assertNotEqual(self.link.ident.device_id, did)


if __name__ == "__main__":
    unittest.main()
