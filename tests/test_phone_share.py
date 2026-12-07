"""Stage 2 tests: texts, contacts, notification replies, clipboard, and files/links both ways."""
import os
import ssl
import time
import unittest

from tests.fakephone import FakePhone
from tests.test_phone import LinkTestCase, png, wait

import phone

VCARD = "BEGIN:VCARD\r\nVERSION:2.1\r\nFN:Mum\r\nTEL;CELL:+44 7700 900123\r\nPHOTO;ENCODING=BASE64:AAAA\r\n AAAA\r\nEND:VCARD"


class ShareTest(LinkTestCase):
    def new_link(self):
        self.clips, self.shared = [], []
        self.downloads = os.path.join(self.tmp, "Downloads")
        link = phone.PhoneLink(os.path.join(self.tmp, "data"), lambda: self.secret.get("pw"),
                               lambda v: self.secret.__setitem__("pw", v), hostname="TEST-PC",
                               udp_port=0, broadcast_port=9, on_find_pc=self.rang.append, use_mdns=False,
                               download_dir=self.downloads, on_clipboard=self.clips.append,
                               on_shared=lambda kind, item: self.shared.append((kind, item)), payload_ports=(0, 0))
        link.clipboard_on = True
        return link

    def paired_phone(self):
        p = self.phone()
        self.pair(p)
        return p

    # ------------------------------------------------------------- notifications
    def test_reply_and_actions(self):
        p = self.paired_phone()
        p.send("kdeconnect.notification", {"id": "0|com.whatsapp|1", "appName": "WhatsApp", "title": "Mum",
                                           "text": "Dinner?", "isClearable": True, "requestReplyId": "r-123",
                                           "actions": ["Mark as read", "Mute", 7, ""]})
        p.send("kdeconnect.notification", {"id": "n2", "appName": "Clock", "title": "Alarm", "text": "7:00"})
        notes = wait(lambda: (lambda d: d and len(d["notifications"]) == 2 and d["notifications"])(self.link.snapshot()["device"]))
        wa = next(n for n in notes if n["id"] == "0|com.whatsapp|1")
        self.assertTrue(wa["reply"])
        self.assertEqual(wa["actions"], ["Mark as read", "Mute", "7"])
        self.assertNotIn("r-123", str(self.link.snapshot()), "the reply id stays inside the link")

        self.link.reply("0|com.whatsapp|1", "On my way")
        self.assertEqual(p.expect("kdeconnect.notification.reply")["body"], {"requestReplyId": "r-123", "message": "On my way"})
        self.link.note_action("0|com.whatsapp|1", "Mark as read")
        self.assertEqual(p.expect("kdeconnect.notification.action")["body"], {"key": "0|com.whatsapp|1", "action": "Mark as read"})
        for bad in (lambda: self.link.reply("n2", "hi"), lambda: self.link.reply("0|com.whatsapp|1", "  "),
                    lambda: self.link.note_action("0|com.whatsapp|1", "Delete everything"),
                    lambda: self.link.reply("gone", "hi")):
            with self.assertRaises(ValueError):
                bad()

    # ------------------------------------------------------------- texts and contacts
    def test_texts_and_contacts(self):
        p = self.paired_phone()
        self.assertIsNotNone(p.expect("kdeconnect.sms.request_conversations"))
        self.assertIsNotNone(p.expect("kdeconnect.contacts.request_all_uids_timestamps"))
        p.send("kdeconnect.contacts.response_uids_timestamps", {"uids": ["c1", "c2"], "c1": 111, "c2": 222})
        self.assertEqual(sorted(p.expect("kdeconnect.contacts.request_vcards_by_uid")["body"]["uids"]), ["c1", "c2"])
        p.send("kdeconnect.contacts.response_vcards", {"uids": ["c1"], "c1": VCARD})
        now = int(time.time() * 1000)
        thumb = png(4, 4)
        import base64
        p.send("kdeconnect.sms.messages", {"version": 2, "messages": [
            {"event": 1, "body": "Dinner at 7?", "addresses": [{"address": "07700900123"}], "date": now - 1000,
             "type": 1, "thread_id": 5, "read": 0, "_id": 50},
        ]})
        p.send("kdeconnect.sms.messages", {"version": 2, "messages": [
            {"event": 1, "body": "", "addresses": [{"address": "+15550001"}, {"address": "+15550002"}], "date": now - 50000,
             "type": 1, "thread_id": 9, "read": 1, "_id": 90,
             "attachments": [{"part_id": 1, "mime_type": "image/png", "unique_identifier": "x",
                              "encoded_thumbnail": base64.b64encode(thumb).decode()}]},
        ]})
        m = wait(lambda: (lambda m: m if len(m["threads"]) == 2 else None)(self.link.messages()))
        self.assertEqual([t["id"] for t in m["threads"]], [5, 9])
        self.assertEqual(m["threads"][0]["names"], ["Mum"], "matched by the last digits of the number")
        self.assertTrue(m["threads"][0]["unread"])
        self.assertEqual(m["threads"][1]["snippet"], "📷 Picture")
        self.assertEqual(self.link.snapshot()["device"]["unread_texts"], 1)
        self.assertEqual(self.link.contact_list(), [{"name": "Mum", "numbers": ["+44 7700 900123"]}])

        # open the conversation: the phone sends its messages
        self.link.sms_open(5)
        self.assertEqual(p.expect("kdeconnect.sms.request_conversation")["body"], {"threadID": 5, "numberToRequest": 50})
        self.assertTrue(self.link.messages(5)["thread"]["loading"])
        self.assertFalse(self.link.messages()["threads"][0]["unread"], "opening it marks it seen")
        p.send("kdeconnect.sms.messages", {"version": 2, "messages": [
            {"event": 1, "body": "Hi love", "addresses": [{"address": "07700900123"}], "date": now - 9000,
             "type": 2, "thread_id": 5, "read": 1, "_id": 49},
            {"event": 1, "body": "Dinner at 7?", "addresses": [{"address": "07700900123"}], "date": now - 1000,
             "type": 1, "thread_id": 5, "read": 0, "_id": 50}]})
        th = wait(lambda: (lambda t: t if not t["loading"] else None)(self.link.messages(5)["thread"]))
        self.assertEqual([(x["body"], x["out"]) for x in th["messages"]], [("Hi love", True), ("Dinner at 7?", False)])
        self.assertFalse(th["more"], "fewer than a page came back")
        group = self.link.messages(9)["thread"]
        self.assertEqual(group["messages"][0]["from"], "+15550001")
        self.assertEqual(self.link.icon(group["messages"][0]["thumbs"][0]), thumb)

        # reply in the conversation, then the phone echoes the sent text back
        self.link.sms_send("Yes!", thread=5)
        self.assertEqual(p.expect("kdeconnect.sms.request")["body"],
                         {"version": 2, "addresses": [{"address": "07700900123"}], "messageBody": "Yes!",
                          "phoneNumber": "07700900123"})
        self.assertEqual([x["body"] for x in self.link.messages(5)["thread"]["pending"]], ["Yes!"])
        p.send("kdeconnect.sms.messages", {"version": 2, "messages": [
            {"event": 1, "body": "Yes!", "addresses": [{"address": "07700900123"}], "date": now, "type": 2,
             "thread_id": 5, "read": 1, "_id": 51}]})
        self.assertTrue(wait(lambda: not self.link.messages(5)["thread"]["pending"]))
        self.link.sms_send("New one", number="+44 20 7946 0000")
        self.assertEqual(p.expect("kdeconnect.sms.request")["body"]["addresses"], [{"address": "+44 20 7946 0000"}])
        for bad in (lambda: self.link.sms_send("x", number="javascript:alert(1)"), lambda: self.link.sms_send("", thread=5),
                    lambda: self.link.sms_send("x", thread=12345), lambda: self.link.sms_open("abc")):
            with self.assertRaises(ValueError):
                bad()

        # unpairing forgets all of it
        self.link.unpair(p.id)
        self.assertEqual(self.link.messages()["threads"], [])

    # ------------------------------------------------------------- clipboard
    def test_clipboard_both_ways(self):
        p = self.paired_phone()
        p.send("kdeconnect.clipboard", {"content": "from the phone"})
        self.assertEqual(wait(lambda: self.clips), ["from the phone"])
        self.link.set_clipboard("from the phone")        # the PC clipboard now says the same: no echo
        self.link.set_clipboard("from the PC")
        self.assertEqual(p.expect("kdeconnect.clipboard")["body"], {"content": "from the PC"})
        self.assertIsNone(p.expect("kdeconnect.clipboard", 0.3), "sent once")
        p.send("kdeconnect.clipboard.connect", {"content": "stale", "timestamp": 1000})
        p.send("kdeconnect.clipboard.connect", {"content": "nothing", "timestamp": 0})
        time.sleep(0.3)
        self.assertEqual(self.clips, ["from the phone"], "older than this PC's copy")
        self.link.clipboard_on = False
        p.send("kdeconnect.clipboard", {"content": "off now"})
        self.link.set_clipboard("not sent")
        time.sleep(0.3)
        self.assertEqual(self.clips, ["from the phone"])
        self.assertIsNone(p.expect("kdeconnect.clipboard", 0.3))

    # ------------------------------------------------------------- phone -> PC
    def test_receive_file_link_and_text(self):
        p = self.paired_phone()
        data = os.urandom(300_000)
        p.send("kdeconnect.share.request", {"filename": "../../Windows/evil:name?.txt", "numberOfFiles": 1}, payload=data)
        tid = wait(lambda: next((k for kind, k in self.shared if kind == "file"), None))
        tid = tid["id"]
        kind, path = self.link.received(tid)
        self.assertEqual(os.path.dirname(path), self.downloads)
        self.assertEqual(os.path.basename(path), "evil_name_.txt")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(os.listdir(self.downloads), ["evil_name_.txt"], "no .part left behind")
        # same name again: kept side by side
        p.send("kdeconnect.share.request", {"filename": "evil_name_.txt"}, payload=b"second")
        self.assertTrue(wait(lambda: os.path.exists(os.path.join(self.downloads, "evil_name_ (2).txt"))))

        p.send("kdeconnect.share.request", {"url": "javascript:alert(1)"})
        p.send("kdeconnect.share.request", {"url": "https://example.com/a?b=1"})
        p.send("kdeconnect.share.request", {"text": "a note\nsecond line"})
        wait(lambda: len(self.shared) == 4)
        self.assertEqual([k for k, _ in self.shared], ["file", "file", "link", "text"])
        self.assertEqual(self.shared[2][1]["url"], "https://example.com/a?b=1")
        self.assertEqual(self.link.received(self.shared[2][1]["id"]), ("link", "https://example.com/a?b=1"))
        self.link.set_clipboard("a note\nsecond line")
        self.assertIsNone(p.expect("kdeconnect.clipboard", 0.3), "shared text isn't bounced back")
        names = [t["name"] for t in self.link.snapshot()["transfers"]]
        self.assertEqual(names, ["a note", "https://example.com/a?b=1", "evil_name_ (2).txt", "evil_name_.txt"])
        self.assertNotIn(self.downloads, str(self.link.snapshot()), "pages never see paths")

    def test_unpaired_phone_cannot_send_files(self):
        p = self.phone()
        p.send("kdeconnect.share.request", {"filename": "x.txt"}, payload=b"hello")
        p.send("kdeconnect.clipboard", {"content": "hello"})
        time.sleep(0.5)
        self.assertFalse(os.path.exists(self.downloads))
        self.assertEqual(self.clips, [])

    # ------------------------------------------------------------- PC -> phone
    def test_send_files_and_links(self):
        p = self.paired_phone()
        a, b = os.path.join(self.tmp, "a.bin"), os.path.join(self.tmp, "b.txt")
        with open(a, "wb") as f:
            f.write(os.urandom(700_000))
        with open(b, "wb") as f:
            f.write(b"hello")
        ids = self.link.send_files([(a, "holiday photo.bin", False), (b, None, True)])
        self.assertEqual(len(ids), 2)
        pkt = p.expect("kdeconnect.share.request")
        self.assertEqual(pkt["body"]["filename"], "holiday photo.bin")
        self.assertEqual((pkt["body"]["numberOfFiles"], pkt["body"]["totalPayloadSize"]), (2, 700_005))

        # someone else on the network can't take it: their certificate isn't the paired one
        other = FakePhone(self.link.ident.cert_path, self.tmp)
        with self.assertRaises((ssl.SSLError, ConnectionError, OSError)):
            data = other.fetch(pkt)
            if not data:
                raise ConnectionError
        with open(a, "rb") as f:
            self.assertEqual(p.fetch(pkt), f.read())
        pkt2 = p.expect("kdeconnect.share.request")       # the next file is offered after the first is done
        self.assertEqual(pkt2["body"]["filename"], "b.txt")
        self.assertEqual(p.fetch(pkt2), b"hello")
        self.assertTrue(wait(lambda: all(t["state"] == "done" for t in self.link.transfer_list())))
        self.assertFalse(os.path.exists(b), "temporary copies are removed after sending")
        self.assertTrue(os.path.exists(a))

        self.link.share_text("https://example.com/x")
        self.assertEqual(p.expect("kdeconnect.share.request")["body"], {"url": "https://example.com/x"})
        self.link.share_text("call the plumber")
        self.assertEqual(p.expect("kdeconnect.share.request")["body"], {"text": "call the plumber"})

    def test_file_names(self):
        f = phone.safe_filename
        self.assertEqual(f("CON.txt"), "_CON.txt")
        self.assertEqual(f("nul"), "_nul")
        self.assertEqual(f("a<b>|c.txt"), "a_b__c.txt")
        self.assertEqual(f("..."), "file from phone")
        self.assertEqual(f("/etc/passwd"), "passwd")
        self.assertEqual(f("C:\\Users\\x\\photo.jpg "), "photo.jpg")
        self.assertTrue(len(f("x" * 400 + ".jpeg")) <= 160 and f("x" * 400 + ".jpeg").endswith(".jpeg"))
        self.assertEqual(phone.number_key("+44 7700 900123"), phone.number_key("07700900123"))
        self.assertIsNone(phone.web_url("file:///C:/x"))
        self.assertIsNone(phone.web_url("https://exa mple.com"))
        self.assertEqual(phone.parse_vcard(VCARD), ("Mum", ["+44 7700 900123"]))


if __name__ == "__main__":
    unittest.main()
