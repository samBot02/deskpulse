"""A pretend Android phone for tests. It plays the phone's side of KDE Connect the way the real app
does: it connects to the PC over TCP, sends its identity, becomes the TLS *server*, exchanges
identities again inside TLS (protocol 8), and serves payloads (icons) on a second TLS socket."""
import json
import os
import socket
import ssl
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

import phone


def make_cert(dev_id, folder):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, dev_id),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "KDE"),
                      x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "KDE Connect")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(10).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
            .sign(key, hashes.SHA256()))
    cp, kp = os.path.join(folder, dev_id + ".crt"), os.path.join(folder, dev_id + ".key")
    with open(cp, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(kp, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cp, kp, cert.public_bytes(serialization.Encoding.DER)


class FakePhone:
    def __init__(self, pc_cert_path, folder, dev_id=None, proto=8, name="Test Phone"):
        self.id, self.proto, self.name = dev_id or uuid.uuid4().hex, proto, name
        self.cp, self.kp, self.der = make_cert(self.id, folder)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(self.cp, self.kp)
        self.ctx.verify_mode = ssl.CERT_REQUIRED      # the PC has to show its certificate
        self.ctx.load_verify_locations(cafile=pc_cert_path)
        self.rx, self.buf, self.s = [], b"", None

    def identity(self):
        return {"deviceId": self.id, "deviceName": self.name, "deviceType": "phone", "protocolVersion": self.proto,
                "incomingCapabilities": ["kdeconnect.findmyphone.request", "kdeconnect.notification.request",
                                         "kdeconnect.notification.reply", "kdeconnect.notification.action",
                                         "kdeconnect.telephony.request_mute", "kdeconnect.connectivity_report.request",
                                         "kdeconnect.battery", "kdeconnect.sms.request",
                                         "kdeconnect.sms.request_conversations", "kdeconnect.sms.request_conversation",
                                         "kdeconnect.contacts.request_all_uids_timestamps",
                                         "kdeconnect.contacts.request_vcards_by_uid", "kdeconnect.clipboard",
                                         "kdeconnect.clipboard.connect", "kdeconnect.share.request"],
                "outgoingCapabilities": ["kdeconnect.battery", "kdeconnect.notification", "kdeconnect.telephony",
                                         "kdeconnect.connectivity_report", "kdeconnect.findmyphone.request",
                                         "kdeconnect.sms.messages", "kdeconnect.contacts.response_uids_timestamps",
                                         "kdeconnect.contacts.response_vcards", "kdeconnect.clipboard",
                                         "kdeconnect.clipboard.connect", "kdeconnect.share.request"],
                "tcpPort": 1716}

    def connect(self, host, port):
        raw = socket.create_connection((host, port), 5)
        raw.sendall(phone.packet("kdeconnect.identity", self.identity()))
        self.s = self.ctx.wrap_socket(raw, server_side=True)
        self.s.settimeout(5)
        self.pc_der = self.s.getpeercert(binary_form=True)
        if self.proto >= 8:
            self.s.sendall(phone.packet("kdeconnect.identity", self.identity()))
            first = self._read()
            assert first["type"] == "kdeconnect.identity", first
            self.pc_identity = first["body"]
        self.s.settimeout(0.2)
        threading.Thread(target=self._reader, daemon=True).start()

    def _read(self):
        while b"\n" not in self.buf:
            d = self.s.recv(65536)
            if not d:
                raise EOFError
            self.buf += d
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def _reader(self):
        while True:
            try:
                self.rx.append(self._read())
            except socket.timeout:
                continue
            except Exception:
                return

    def send(self, ptype, body, payload=None):
        if payload is None:
            self.s.sendall(phone.packet(ptype, body))
            return
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)

        def serve():
            c, _ = srv.accept()
            t = self.ctx.wrap_socket(c, server_side=True)
            t.sendall(payload)
            t.close()
            srv.close()
        threading.Thread(target=serve, daemon=True).start()
        pkt = {"id": phone.now_ms(), "type": ptype, "body": body, "payloadSize": len(payload),
               "payloadTransferInfo": {"port": srv.getsockname()[1]}}
        self.s.sendall((json.dumps(pkt) + "\n").encode())

    def fetch(self, pkt, host="127.0.0.1", ctx=None):
        """Download a file the PC offered (we're the TLS client and show our certificate, like the app)."""
        if ctx is None:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            ctx.load_cert_chain(self.cp, self.kp)
        raw = socket.create_connection((host, pkt["payloadTransferInfo"]["port"]), 5)
        t = ctx.wrap_socket(raw)
        data = b""
        while len(data) < pkt["payloadSize"]:
            chunk = t.recv(65536)
            if not chunk:
                break
            data += chunk
        t.close()
        return data

    def expect(self, ptype, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            for p in list(self.rx):
                if p["type"] == ptype:
                    self.rx.remove(p)
                    return p
            time.sleep(0.05)
        return None

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass
