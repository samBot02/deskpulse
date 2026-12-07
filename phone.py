"""
DeskPulse phone link: connects to the free KDE Connect app on an Android phone over your own Wi-Fi.

It speaks the open KDE Connect protocol, so the phone needs nothing but that app:
  * discovery: small "identity" UDP packets on port 1716 (and mDNS, when the zeroconf package is installed)
  * one TLS connection per phone, using self-signed certificates that are pinned when you pair
  * newline-separated JSON packets, e.g. {"id": 1700000000000, "type": "kdeconnect.battery", "body": {...}}

Nothing goes through the internet. A phone can only send data or receive commands after you
accept it in Settings (and it accepts this PC). This file has no Windows-only code, so it can be
tested anywhere; server.py wires it to the wallpaper.
"""

import asyncio
import base64
import collections
import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

UDP_PORT = 1716
TCP_MIN, TCP_MAX = 1716, 1764
PROTOCOL_VERSION = 8
MAX_LINE = 4 * 1024 * 1024          # longest packet we accept (KDE Connect uses the same limit)
PAIR_TIMEOUT = 30                   # seconds a pairing request stays open
PAIR_CLOCK_SKEW = 1800              # protocol 8: a pair request's timestamp must be within 30 min of ours
MAX_PENDING = 16                    # unpaired connections kept at once
ICON_MAX = 512 * 1024
MAX_NOTIFICATIONS = 50
FIND_PC_SECONDS = 60

# Packet types this PC accepts, and the ones it sends. The phone app turns its features on to match.
INCOMING = ["kdeconnect.battery", "kdeconnect.connectivity_report", "kdeconnect.notification",
            "kdeconnect.telephony", "kdeconnect.findmyphone.request"]
OUTGOING = ["kdeconnect.battery", "kdeconnect.connectivity_report.request", "kdeconnect.notification.request",
            "kdeconnect.telephony.request_mute", "kdeconnect.findmyphone.request"]

DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
HASH_RE = re.compile(r"^[0-9a-f]{16,64}$")
NAME_BAD = re.compile(r"[\"',;:.!?()\[\]<>\x00-\x1f]")


def now_ms():
    return int(time.time() * 1000)


def packet(ptype, body):
    return (json.dumps({"id": now_ms(), "type": ptype, "body": body}, ensure_ascii=False) + "\n").encode()


def clean_text(v, n):
    s = "" if v is None else str(v)
    s = "".join(ch for ch in s if ch >= " " or ch in "\n\t")
    return s[:n]


def device_name(hostname):
    """KDE Connect rejects names with punctuation or longer than 32 characters."""
    name = NAME_BAD.sub("", f"DeskPulse on {hostname}").strip()
    return (name or "DeskPulse")[:32]


def local_networks():
    """(ip, broadcast) for each IPv4 network this PC is on. Needs ifaddr (comes with zeroconf)."""
    out = []
    try:
        import ifaddr
        for ad in ifaddr.get_adapters():
            for ip in ad.ips:
                if not isinstance(ip.ip, str):
                    continue
                addr = ipaddress.IPv4Address(ip.ip)
                if addr.is_loopback or addr.is_link_local:
                    continue
                net = ipaddress.IPv4Network(f"{ip.ip}/{ip.network_prefix}", strict=False)
                out.append((ip.ip, str(net.broadcast_address)))
    except Exception:
        pass
    return out


# --------------------------------------------------------------------- identity / certificate
class Identity:
    """This PC's device id, certificate and private key, kept in the DeskPulse data folder.

    The private key file is encrypted; its password is kept by secret_get/secret_set
    (Windows Credential Manager in server.py)."""

    def __init__(self, data_dir, secret_get, secret_set):
        self.dir = data_dir
        self.cert_path = os.path.join(data_dir, "phone-cert.pem")
        self.key_path = os.path.join(data_dir, "phone-key.pem")
        self.state_path = os.path.join(data_dir, "phone.json")
        self.secret_get, self.secret_set = secret_get, secret_set
        self.data = {}
        self.password = None

    def load(self):
        os.makedirs(self.dir, exist_ok=True)
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as f:
                    self.data = json.load(f)
            except Exception:
                self.data = {}
        self.data.setdefault("trusted", {})
        self.password = self.secret_get()
        ok = (self.password and self.data.get("device_id") and os.path.exists(self.cert_path)
              and os.path.exists(self.key_path))
        if ok:
            try:
                self.context(server=False)       # proves the key and password still match
            except Exception:
                ok = False
        if not ok:
            self._create()

    def _create(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        # a new identity: phones paired with the old one have to pair again
        device_id = uuid.uuid4().hex
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, device_id),
                          x509.NameAttribute(NameOID.ORGANIZATION_NAME, "KDE"),
                          x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "Kde connect")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(10).not_valid_before(now - timedelta(days=365))
                .not_valid_after(now + timedelta(days=3650)).sign(key, hashes.SHA256()))
        password = base64.urlsafe_b64encode(os.urandom(24)).decode()
        self.secret_set(password)
        self.password = password
        with open(self.key_path, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.BestAvailableEncryption(password.encode())))
        with open(self.cert_path, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
        self.data = {"device_id": device_id, "trusted": {}}
        self.save()

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.state_path)

    @property
    def device_id(self):
        return self.data["device_id"]

    def cert_der(self):
        with open(self.cert_path, "rb") as f:
            return ssl.PEM_cert_to_DER_cert(f.read().decode())

    def context(self, server):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if not server:
            ctx.check_hostname = False
        # Certificates are self-signed, so the chain can't be checked: instead the phone's
        # certificate is compared byte for byte with the one saved when you paired.
        ctx.verify_mode = ssl.CERT_NONE
        ctx.load_cert_chain(self.cert_path, self.key_path, password=self.password)
        return ctx


def public_key_der(cert_der):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    c = x509.load_der_x509_certificate(cert_der)
    return c.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def cert_common_name(cert_der):
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    c = x509.load_der_x509_certificate(cert_der)
    attrs = c.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return attrs[0].value if attrs else ""


def verification_code(my_cert, their_cert, timestamp=None):
    """The 8-character code both screens show while pairing (so you can check nobody is in the middle)."""
    a, b = public_key_der(my_cert), public_key_der(their_cert)
    if a < b:
        a, b = b, a
    h = hashlib.sha256(a + b)
    if timestamp is not None:
        h.update(str(int(timestamp)).encode())
    return h.hexdigest()[:8].upper()


# --------------------------------------------------------------------- connections
class Device:
    def __init__(self, device_id):
        self.id = device_id
        self.name = "Phone"
        self.type = "phone"
        self.protocol = 7
        self.conn = None
        self.ip = None
        self.cert = None            # DER, from the current connection
        self.pair = "unpaired"      # unpaired / requested (by us) / incoming (asked by the phone) / paired
        self.pair_ts = None
        self.pair_since = 0
        self.code = None
        self.incoming, self.outgoing = set(), set()
        self.battery = None
        self.signal = None
        self.notifications = {}
        self.call = None
        self.last_seen = 0
        self.connected_at = 0


class Conn(asyncio.Protocol):
    """One TCP connection from a phone. The phone connects to us, sends its identity in plain text,
    then we start TLS (as the TLS client, which is how KDE Connect does it)."""

    def __init__(self, link):
        self.link = link
        self.transport = None
        self.buf = bytearray()
        self.stage = "identity"
        self.ident = None
        self.device = None
        self.peer_ip = None
        self.cert = None
        self.proto = 7
        self.closed = False

    def connection_made(self, transport):
        self.transport = transport
        peer = transport.get_extra_info("peername")
        self.peer_ip = peer[0] if peer else None
        sock = transport.get_extra_info("socket")
        if sock is not None:
            _keepalive(sock)

    def data_received(self, data):
        self.buf += data
        while not self.closed:
            i = self.buf.find(b"\n")
            if i < 0:
                if len(self.buf) > MAX_LINE:
                    self.close()
                return
            line = bytes(self.buf[:i])
            del self.buf[:i + 1]
            if line.strip():
                self.line(line)
            if self.stage == "tls":
                return      # anything else arrives after the handshake

    def line(self, line):
        try:
            pkt = json.loads(line)
            if not isinstance(pkt, dict) or not isinstance(pkt.get("body", {}), dict):
                raise ValueError
        except Exception:
            self.close()
            return
        pkt.setdefault("body", {})
        if self.stage == "identity":
            if pkt.get("type") != "kdeconnect.identity":
                self.close()
                return
            self.ident = pkt["body"]
            self.stage = "tls"
            asyncio.ensure_future(self.upgrade())
        elif self.stage == "identity2":
            if pkt.get("type") == "kdeconnect.identity":
                self.link.on_identity2(self, pkt["body"])
        elif self.stage == "ready":
            self.link.on_packet(self, pkt)

    async def upgrade(self):
        loop = asyncio.get_running_loop()
        self.buf.clear()
        try:
            self.link.check_identity(self, self.ident)
            self.transport = await loop.start_tls(self.transport, self, self.link.client_ctx, server_side=False,
                                                  ssl_handshake_timeout=15)
        except Exception as e:
            self.link.log(f"connection from {self.peer_ip} refused: {e}")
            self.close()
            return
        self.link.on_tls(self)

    def send(self, data):
        if not self.closed and self.transport is not None and self.stage in ("identity2", "ready"):
            self.transport.write(data)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.transport.close()
        except Exception:
            pass
        self.link.on_closed(self)

    def connection_lost(self, exc):
        if not self.closed:
            self.closed = True
            self.link.on_closed(self)


def _keepalive(sock):
    """Notice within ~30 s when a phone leaves the Wi-Fi."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for opt, val in (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3)):
            if hasattr(socket, opt):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), val)
    except Exception:
        pass


class Udp(asyncio.DatagramProtocol):
    def __init__(self, link):
        self.link = link
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.link.on_udp(data, addr)


# --------------------------------------------------------------------- the link
class PhoneLink:
    """Runs in its own thread with its own asyncio loop. Other threads read snapshot() and call
    the action methods, which hand the work to that loop."""

    def __init__(self, data_dir, secret_get, secret_set, hostname=None, udp_port=UDP_PORT,
                 broadcast_port=UDP_PORT, on_find_pc=None, use_mdns=True, log=None):
        self.ident = Identity(data_dir, secret_get, secret_set)
        self.hostname = hostname or socket.gethostname()
        self.udp_port, self.broadcast_port = udp_port, broadcast_port
        self.on_find_pc = on_find_pc or (lambda on: None)
        self.use_mdns = use_mdns
        self._log = log
        self.lock = threading.RLock()
        self.devices = {}
        self.icons = collections.OrderedDict()
        self.loop = None
        self.thread = None
        self.running = False
        self.error = None
        self.tcp_port = None
        self.udp = None
        self.server = None
        self.client_ctx = None
        self.find_pc_until = 0
        self.pc_battery = None
        self.last_udp = {}
        self.zc = None
        self.extra_targets = set()
        self.recent_log = collections.deque(maxlen=30)
        self._tasks = []

    # ----------------------------------------------------------------- lifecycle
    def start(self):
        with self.lock:
            if self.running:
                return
            self.running = True
            self.error = None
        ready = threading.Event()

        def run():
            self.loop = asyncio.SelectorEventLoop()   # works the same on Windows and elsewhere
            asyncio.set_event_loop(self.loop)
            try:
                self.loop.run_until_complete(self._start())
            except Exception as e:
                self.error = str(e)
                self.running = False
            ready.set()
            if self.running:
                self.loop.run_forever()
            self.loop.run_until_complete(self._shutdown())
            self.loop.close()

        self.thread = threading.Thread(target=run, name="phone-link", daemon=True)
        self.thread.start()
        ready.wait(20)

    def stop(self):
        with self.lock:
            if not self.running:
                return
            self.running = False
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self.thread:
            self.thread.join(10)
        self.find_pc(False)

    async def _start(self):
        self._tasks = []
        try:
            self.ident.load()
        except ImportError as e:
            raise RuntimeError(f"The phone link needs the '{e.name}' package. Run install.bat again.")
        self.client_ctx = self.ident.context(server=False)
        self.my_cert = self.ident.cert_der()
        for did, t in self.ident.data["trusted"].items():
            d = self._device(did)
            d.name, d.type, d.pair = t.get("name") or "Phone", t.get("type") or "phone", "paired"
            d.last_seen = t.get("last_seen", 0)
        loop = asyncio.get_running_loop()
        # TCP: the first free port from 1716 (phones only accept 1716-1764)
        last = None
        for port in range(TCP_MIN, TCP_MAX + 1):
            try:
                self.server = await loop.create_server(lambda: Conn(self), "0.0.0.0", port)
                self.tcp_port = port
                break
            except OSError as e:
                last = e
        if not self.server:
            raise RuntimeError(f"no free network port between {TCP_MIN} and {TCP_MAX} ({last})")
        # UDP: discovery
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind(("0.0.0.0", self.udp_port))
            self.udp, _ = await loop.create_datagram_endpoint(lambda: Udp(self), sock=s)
        except OSError as e:
            self.error = (f"Port {self.udp_port} is in use, so phones can't find this PC. "
                          "Is KDE Connect for Windows running? Close it and turn the phone link off and on.")
            self.log(f"UDP bind failed: {e}")
            s.close()
            self.udp = None
        if self.use_mdns:
            await loop.run_in_executor(None, self._mdns_start)
        self._tasks.append(asyncio.ensure_future(self._housekeeping()))
        self.broadcast()
        self.log(f"listening on TCP {self.tcp_port}, UDP {self.udp_port}")

    async def _shutdown(self):
        for t in self._tasks:
            t.cancel()
        with self.lock:
            conns = [d.conn for d in self.devices.values() if d.conn]
        for c in conns:
            c.close()
        if self.server:
            self.server.close()
        if self.udp:
            self.udp.close()
        if self.zc:
            try:
                await asyncio.get_running_loop().run_in_executor(None, self.zc.close)
            except Exception:
                pass
        self.server = self.udp = self.zc = None

    def log(self, msg):
        self.recent_log.append(time.strftime("%H:%M:%S ") + msg)
        if self._log:
            self._log(msg)

    def call(self, fn, *a):
        """Run fn(*a) on the link's loop and return its result (raises its exception)."""
        if not self.running or not self.loop:
            raise ValueError("The phone link is off. Turn it on in Settings.")

        async def wrap():
            return fn(*a)
        return asyncio.run_coroutine_threadsafe(wrap(), self.loop).result(15)

    # ----------------------------------------------------------------- discovery
    def identity_body(self):
        return {"deviceId": self.ident.device_id, "deviceName": device_name(self.hostname),
                "deviceType": "laptop" if self.pc_battery else "desktop", "protocolVersion": PROTOCOL_VERSION,
                "incomingCapabilities": INCOMING, "outgoingCapabilities": OUTGOING, "tcpPort": self.tcp_port}

    def broadcast(self, targets=None):
        """Tell phones on the network that this PC is here. They then connect to us."""
        if not self.udp:
            return
        data = packet("kdeconnect.identity", self.identity_body())
        addrs = set(targets or ())
        if targets is None:
            addrs.add("255.255.255.255")
            addrs.update(b for _, b in local_networks())
            addrs.update(self.extra_targets)
        for a in addrs:
            try:
                self.udp.sendto(data, (a, self.broadcast_port))
            except Exception:
                pass

    def on_udp(self, data, addr):
        if len(data) > 64 * 1024:
            return
        try:
            pkt = json.loads(data)
            body = pkt["body"]
            if pkt.get("type") != "kdeconnect.identity":
                return
            did = str(body.get("deviceId", ""))
        except Exception:
            return
        if did == self.ident.device_id or not DEVICE_ID_RE.match(did):
            return
        with self.lock:
            d = self.devices.get(did)
            if d and d.conn:
                return
        t = time.time()
        if t - self.last_udp.get(did, 0) < 3:
            return
        self.last_udp[did] = t
        if len(self.last_udp) > 500:
            self.last_udp.clear()
        # Answer with our identity straight to that phone: it then connects to us over TCP.
        self.broadcast([addr[0]])

    def add_address(self, ip):
        """For networks where discovery doesn't get through: reach a phone by its IP address."""
        addr = ipaddress.ip_address(str(ip).strip())
        if addr.version != 4 or not (addr.is_private or addr.is_link_local) or addr.is_loopback:
            raise ValueError("Enter your phone's local Wi-Fi address, like 192.168.1.23")
        self.extra_targets.add(str(addr))
        self.broadcast([str(addr)])

    def _mdns_start(self):
        try:
            from zeroconf import ServiceBrowser, ServiceInfo, ServiceStateChange, Zeroconf
        except ImportError:
            return
        try:
            ips = [ip for ip, _ in local_networks()]
            if not ips:
                return
            self.zc = Zeroconf()
            name = self.ident.device_id
            info = ServiceInfo("_kdeconnect._udp.local.", f"{name}._kdeconnect._udp.local.",
                               addresses=[socket.inet_aton(ip) for ip in ips], port=self.udp_port,
                               properties={"id": name, "name": device_name(self.hostname),
                                           "type": "desktop", "protocol": str(PROTOCOL_VERSION)},
                               server=f"{name}.local.")
            self.zc.register_service(info)

            def changed(zeroconf, service_type, name, state_change):
                if state_change is not ServiceStateChange.Added or name.startswith(self.ident.device_id):
                    return

                def resolve():
                    i = zeroconf.get_service_info(service_type, name, 3000)
                    if i:
                        for a in i.parsed_addresses():
                            if ":" not in a and self.loop:
                                self.loop.call_soon_threadsafe(self.broadcast, [a])
                threading.Thread(target=resolve, daemon=True).start()
            ServiceBrowser(self.zc, "_kdeconnect._udp.local.", handlers=[changed])
        except Exception as e:
            self.log(f"mDNS unavailable: {e}")

    # ----------------------------------------------------------------- connections
    def _device(self, did):
        d = self.devices.get(did)
        if d is None:
            d = self.devices[did] = Device(did)
        return d

    def check_identity(self, conn, ident):
        did = str(ident.get("deviceId", ""))
        if not DEVICE_ID_RE.match(did) or did == self.ident.device_id:
            raise ValueError("bad device id")
        if int(ident.get("protocolVersion") or 0) < 7:
            raise ValueError("this KDE Connect app is too old; please update it")
        with self.lock:
            trusted = did in self.ident.data["trusted"]
            pending = sum(1 for d in self.devices.values() if d.conn and d.pair != "paired")
        if not trusted and pending >= MAX_PENDING:
            raise ValueError("too many unpaired devices")

    def on_tls(self, conn):
        ident = conn.ident
        did = str(ident["deviceId"])
        ssl_obj = conn.transport.get_extra_info("ssl_object")
        der = ssl_obj.getpeercert(binary_form=True) if ssl_obj else None
        if not der:
            self.log(f"{did}: no certificate")
            conn.close()
            return
        trusted = self.ident.data["trusted"].get(did)
        if trusted and ssl.PEM_cert_to_DER_cert(trusted["cert"]) != der:
            self.log(f"{did}: certificate changed. Unpair it in Settings and pair again.")
            conn.close()
            return
        proto = min(PROTOCOL_VERSION, int(ident.get("protocolVersion") or 7))
        if proto >= 8:
            try:
                if cert_common_name(der) != did:
                    raise ValueError
            except Exception:
                self.log(f"{did}: certificate doesn't match the device id")
                conn.close()
                return
        conn.cert, conn.proto = der, proto
        if proto >= 8:
            # protocol 8: identities are exchanged again inside TLS, and that copy is the one we trust
            conn.stage = "identity2"
            conn.send(packet("kdeconnect.identity", self.identity_body()))
        else:
            conn.stage = "ready"
            self._attach(conn, ident)

    def on_identity2(self, conn, ident):
        if str(ident.get("deviceId", "")) != str(conn.ident["deviceId"]):
            conn.close()
            return
        conn.stage = "ready"
        self._attach(conn, {**conn.ident, **ident})

    def _attach(self, conn, ident):
        did = str(ident["deviceId"])
        with self.lock:
            d = self._device(did)
            old = d.conn
            d.conn, d.cert, d.ip, d.protocol = conn, conn.cert, conn.peer_ip, conn.proto
            d.name = clean_text(ident.get("deviceName"), 40).strip() or d.name
            d.type = clean_text(ident.get("deviceType"), 20) or "phone"
            d.incoming = set(map(str, ident.get("incomingCapabilities") or []))
            d.outgoing = set(map(str, ident.get("outgoingCapabilities") or []))
            d.last_seen = d.connected_at = time.time()
            conn.device = d
            paired = d.pair == "paired"
        if old and old is not conn:
            old.device = None
            old.close()
        self.log(f"{d.name} connected from {d.ip} (protocol {d.protocol})")
        if paired:
            self._on_paired(d)

    def on_closed(self, conn):
        d = conn.device
        if not d:
            return
        with self.lock:
            if d.conn is conn:
                d.conn = None
                d.last_seen = time.time()
                d.call = None
                if d.pair in ("requested", "incoming"):
                    d.pair, d.code = "unpaired", None
                if d.pair != "paired":
                    self.devices.pop(d.id, None)
        self.log(f"{d.name} disconnected")
        if d.pair == "paired":
            self._remember(d)

    def send(self, d, ptype, body):
        if not d.conn:
            raise ValueError(f"{d.name} isn't connected right now")
        d.conn.send(packet(ptype, body))

    # ----------------------------------------------------------------- packets
    def on_packet(self, conn, pkt):
        d = conn.device
        if d is None or d.conn is not conn:
            return
        ptype, body = str(pkt.get("type")), pkt["body"]
        d.last_seen = time.time()
        if ptype == "kdeconnect.pair":
            self._pair_packet(d, body)
            return
        if d.pair != "paired":
            return          # nothing else is accepted from a device you haven't paired
        handler = {
            "kdeconnect.battery": self._battery,
            "kdeconnect.connectivity_report": self._connectivity,
            "kdeconnect.notification": self._notification,
            "kdeconnect.telephony": self._telephony,
            "kdeconnect.findmyphone.request": lambda d, b, p: self.find_pc(True),
        }.get(ptype)
        if handler:
            try:
                handler(d, body, pkt)
            except Exception as e:
                self.log(f"{ptype}: {e}")

    def _battery(self, d, b, _):
        with self.lock:
            d.battery = {"charge": max(-1, min(100, int(b.get("currentCharge", -1)))),
                         "charging": bool(b.get("isCharging")), "low": int(b.get("thresholdEvent") or 0) == 1}

    def _connectivity(self, d, b, _):
        best = None
        for sub in (b.get("signalStrengths") or {}).values():
            if not isinstance(sub, dict):
                continue
            s = {"type": clean_text(sub.get("networkType"), 12), "strength": max(0, min(4, int(sub.get("signalStrength") or 0)))}
            if best is None or s["strength"] > best["strength"]:
                best = s
        with self.lock:
            d.signal = best

    def _notification(self, d, b, pkt):
        nid = clean_text(b.get("id"), 300)
        if not nid:
            return
        if b.get("isCancel"):
            with self.lock:
                d.notifications.pop(nid, None)
            return
        title, text = clean_text(b.get("title"), 200), clean_text(b.get("text") or b.get("ticker"), 1000)
        if not title and not text:
            return
        try:
            t = int(b.get("time") or 0)
        except (TypeError, ValueError):
            t = 0
        icon = str(b.get("payloadHash") or "").lower()
        n = {"id": nid, "app": clean_text(b.get("appName"), 60), "title": title, "text": text,
             "time": t or now_ms(), "clearable": bool(b.get("isClearable")),
             "silent": str(b.get("silent")).lower() == "true",
             "icon": icon if HASH_RE.match(icon) else None,
             "reply": clean_text(b.get("requestReplyId"), 100) or None}
        with self.lock:
            d.notifications[nid] = n
            if len(d.notifications) > MAX_NOTIFICATIONS:
                for k in sorted(d.notifications, key=lambda k: d.notifications[k]["time"])[:len(d.notifications) - MAX_NOTIFICATIONS]:
                    del d.notifications[k]
            need_icon = n["icon"] and n["icon"] not in self.icons
        if need_icon:
            self._fetch_payload(d, pkt, n["icon"])

    def _telephony(self, d, b, _):
        event = str(b.get("event") or "")
        if b.get("isCancel"):
            with self.lock:
                if d.call and d.call["event"] != "missed":
                    d.call = None
            return
        if event not in ("ringing", "talking", "missedCall"):
            return
        photo = None
        thumb = b.get("phoneThumbnail")
        if isinstance(thumb, str) and 0 < len(thumb) < 400_000:
            try:
                data = base64.b64decode(thumb)
                photo = hashlib.sha1(data).hexdigest()
                self._store_icon(photo, data)
            except Exception:
                photo = None
        with self.lock:
            d.call = {"event": "missed" if event == "missedCall" else event,
                      "name": clean_text(b.get("contactName"), 80), "number": clean_text(b.get("phoneNumber"), 40),
                      "photo": photo, "since": time.time()}

    def _store_icon(self, key, data):
        with self.lock:
            self.icons[key] = data
            self.icons.move_to_end(key)
            while len(self.icons) > 120:
                self.icons.popitem(last=False)

    def icon(self, key):
        with self.lock:
            return self.icons.get(key)

    def _fetch_payload(self, d, pkt, key):
        """Notification icons come over a second short TLS connection to the phone."""
        try:
            size = int(pkt.get("payloadSize") or 0)
            port = int((pkt.get("payloadTransferInfo") or {}).get("port") or 0)
        except (TypeError, ValueError):
            return
        if not (0 < size <= ICON_MAX and 1 <= port <= 65535 and d.ip):
            return
        ip, cert = d.ip, d.cert

        async def get():
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(ip, port, ssl=self.client_ctx, server_hostname=""), 10)
                try:
                    der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
                    if der != cert:
                        raise ValueError("certificate mismatch")
                    data = await asyncio.wait_for(reader.readexactly(size), 15)
                finally:
                    writer.close()
                self._store_icon(key, data)
            except Exception as e:
                self.log(f"icon download failed: {e}")
        asyncio.ensure_future(get())

    # ----------------------------------------------------------------- pairing
    def _pair_packet(self, d, b):
        want = bool(b.get("pair"))
        with self.lock:
            state = d.pair
        if not want:
            if state == "paired":
                self.log(f"{d.name} unpaired this PC")
                self._untrust(d)
            with self.lock:
                d.pair, d.code = "unpaired", None
            return
        if state == "requested":            # the phone said yes
            self._trust(d)
            self._on_paired(d)
        elif state == "paired":             # it asked again (e.g. it lost the pairing): it's already trusted
            self.send(d, "kdeconnect.pair", {"pair": True})
        else:
            ts = b.get("timestamp")
            if d.protocol >= 8:
                try:
                    ts = int(ts)
                except (TypeError, ValueError):
                    ts = None
                if ts is None or abs(time.time() - ts) > PAIR_CLOCK_SKEW:
                    self.log(f"{d.name}: pair request refused, the phone's clock is off")
                    self.send(d, "kdeconnect.pair", {"pair": False})
                    return
            with self.lock:
                d.pair, d.pair_since = "incoming", time.time()
                d.pair_ts = ts if d.protocol >= 8 else None
                d.code = self._code(d)
            self.log(f"{d.name} wants to pair")

    def _code(self, d):
        try:
            return verification_code(self.my_cert, d.cert, d.pair_ts) if d.protocol >= 8 else None
        except Exception:
            return None

    def _trust(self, d):
        with self.lock:
            d.pair, d.code = "paired", None
            self.ident.data["trusted"][d.id] = {"name": d.name, "type": d.type, "cert": ssl.DER_cert_to_PEM_cert(d.cert),
                                                "last_seen": int(time.time())}
            self.ident.save()
        self.log(f"paired with {d.name}")

    def _remember(self, d):
        with self.lock:
            t = self.ident.data["trusted"].get(d.id)
            if t:
                t.update(name=d.name, type=d.type, last_seen=int(d.last_seen))
                self.ident.save()

    def _untrust(self, d):
        with self.lock:
            d.pair, d.code = "unpaired", None
            d.battery = d.signal = d.call = None
            d.notifications = {}
            if self.ident.data["trusted"].pop(d.id, None) is not None:
                self.ident.save()
            if not d.conn:
                self.devices.pop(d.id, None)

    def _on_paired(self, d):
        self._remember(d)
        try:
            if "kdeconnect.notification.request" in d.incoming or not d.incoming:
                self.send(d, "kdeconnect.notification.request", {"request": True})
            if "kdeconnect.connectivity_report.request" in d.incoming:
                self.send(d, "kdeconnect.connectivity_report.request", {})
            self._send_pc_battery(d)
        except Exception as e:
            self.log(str(e))

    # ----------------------------------------------------------------- actions (any thread)
    def _get(self, did, paired=None):
        with self.lock:
            d = self.devices.get(str(did))
        if not d or (paired is not None and (d.pair == "paired") != paired):
            raise ValueError("That device isn't available")
        return d

    def primary(self):
        """The phone shown on the wallpaper: a connected paired one, else the one seen most recently."""
        with self.lock:
            paired = [d for d in self.devices.values() if d.pair == "paired"]
        if not paired:
            return None
        return max(paired, key=lambda d: (d.conn is not None, d.connected_at, d.last_seen))

    def request_pair(self, did):
        def go():
            d = self._get(did, paired=False)
            if not d.conn:
                raise ValueError(f"{d.name} isn't connected")
            ts = int(time.time())
            with self.lock:
                d.pair, d.pair_since, d.pair_ts = "requested", time.time(), ts if d.protocol >= 8 else None
                d.code = self._code(d)
            body = {"pair": True}
            if d.protocol >= 8:
                body["timestamp"] = ts
            self.send(d, "kdeconnect.pair", body)
        self.call(go)

    def accept_pair(self, did):
        def go():
            d = self._get(did, paired=False)
            if d.pair != "incoming":
                raise ValueError("That pairing request has expired. Ask again from the phone.")
            self.send(d, "kdeconnect.pair", {"pair": True})
            self._trust(d)
            self._on_paired(d)
        self.call(go)

    def reject_pair(self, did):
        def go():
            d = self._get(did, paired=False)
            with self.lock:
                d.pair, d.code = "unpaired", None
            if d.conn:
                self.send(d, "kdeconnect.pair", {"pair": False})
        self.call(go)

    def unpair(self, did):
        def go():
            d = self._get(did, paired=True)
            if d.conn:
                try:
                    self.send(d, "kdeconnect.pair", {"pair": False})
                except Exception:
                    pass
            self._untrust(d)
        if self.running:
            self.call(go)
        else:   # the link is off: just forget it
            with self.lock:
                if self.ident.data.get("trusted", {}).pop(str(did), None) is None:
                    raise ValueError("That device isn't paired")
                self.devices.pop(str(did), None)
                self.ident.save()

    def _target(self, did=None):
        d = self._get(did, paired=True) if did else self.primary()
        if not d:
            raise ValueError("No phone is paired yet")
        if not d.conn:
            raise ValueError(f"{d.name} isn't connected right now")
        return d

    def ring(self, did=None):
        self.call(lambda: self.send(self._target(did), "kdeconnect.findmyphone.request", {}))

    def mute_call(self, did=None):
        self.call(lambda: self.send(self._target(did), "kdeconnect.telephony.request_mute", {}))

    def dismiss_call(self, did=None):
        d = self._get(did, paired=True) if did else self.primary()
        if d:
            with self.lock:
                d.call = None

    def dismiss(self, nid, did=None):
        def go():
            d = self._target(did)
            with self.lock:
                n = d.notifications.get(str(nid))
            if not n:
                raise ValueError("That notification is gone")
            if n["clearable"]:
                self.send(d, "kdeconnect.notification.request", {"cancel": n["id"]})
            with self.lock:
                d.notifications.pop(n["id"], None)
        self.call(go)

    def refresh(self):
        self.call(self.broadcast)

    def find_pc(self, on):
        """The phone asked this PC to ring (its "Ring my computer" button)."""
        was = self.find_pc_until > time.time()
        self.find_pc_until = time.time() + FIND_PC_SECONDS if on else 0
        if on or was:
            try:
                self.on_find_pc(on)
            except Exception:
                pass

    def set_pc_battery(self, percent, charging):
        """Called by server.py; the phone shows this PC's battery in KDE Connect."""
        b = None if percent is None else {"currentCharge": int(percent), "isCharging": bool(charging), "thresholdEvent": 0}
        if b == self.pc_battery:
            return
        self.pc_battery = b
        if self.running and self.loop:
            def go():
                with self.lock:
                    ds = [d for d in self.devices.values() if d.conn and d.pair == "paired"]
                for d in ds:
                    self._send_pc_battery(d)
            self.loop.call_soon_threadsafe(go)

    def _send_pc_battery(self, d):
        if self.pc_battery and "kdeconnect.battery" in d.incoming:
            self.send(d, "kdeconnect.battery", self.pc_battery)

    async def _housekeeping(self):
        n = 0
        while True:
            await asyncio.sleep(5)
            n += 1
            t = time.time()
            with self.lock:
                for d in self.devices.values():
                    if d.pair in ("requested", "incoming") and t - d.pair_since > PAIR_TIMEOUT:
                        d.pair, d.code = "unpaired", None
                    if d.call and d.call["event"] == "missed" and t - d.call["since"] > 600:
                        d.call = None
                    if d.call and d.call["event"] == "ringing" and t - d.call["since"] > 120:
                        d.call = None       # the phone never told us the call ended
                any_paired_offline = any(d.pair == "paired" and not d.conn for d in self.devices.values())
            if self.find_pc_until and t > self.find_pc_until:
                self.find_pc(False)
            # while a paired phone is away, say hello every 30 s so it reconnects when it's back.
            # (Not while everything is connected: some peers open a fresh connection every time.)
            if any_paired_offline and n % 6 == 0:
                self.broadcast()

    # ----------------------------------------------------------------- state for the pages
    def snapshot(self):
        """What the wallpaper shows."""
        out = {"on": self.running, "error": self.error, "find_pc": self.find_pc_until > time.time(), "device": None}
        d = self.primary()
        if d:
            with self.lock:
                notes = sorted(d.notifications.values(), key=lambda n: -n["time"])
                out["device"] = {
                    "id": d.id, "name": d.name, "type": d.type, "connected": d.conn is not None,
                    "last_seen": int(d.last_seen) or None, "battery": d.battery, "signal": d.signal,
                    "call": d.call if not d.call or d.call["photo"] in self.icons else {**d.call, "photo": None},
                    "notifications": [{**{k: n[k] for k in ("id", "app", "title", "text", "time", "clearable")},
                                       "icon": n["icon"] if n["icon"] in self.icons else None} for n in notes[:20]],
                    "notification_count": len(notes),
                    "can_ring": "kdeconnect.findmyphone.request" in d.incoming,
                    "can_mute": "kdeconnect.telephony.request_mute" in d.incoming,
                }
        return out

    def devices_info(self):
        """What Settings shows."""
        with self.lock:
            ds = sorted(self.devices.values(), key=lambda d: (d.pair != "paired", d.name.lower()))
            return {
                "on": self.running, "error": self.error, "name": device_name(self.hostname),
                "port": self.tcp_port, "ips": [ip for ip, _ in local_networks()][:3] if self.running else [],
                "devices": [{"id": d.id, "name": d.name, "type": d.type, "pair": d.pair, "connected": d.conn is not None,
                             "code": d.code, "ip": d.ip if d.conn else None, "battery": d.battery,
                             "last_seen": int(d.last_seen) or None} for d in ds],
                "log": list(self.recent_log)[-8:],
            }
