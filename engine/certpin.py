"""engine/certpin.py — trust-on-first-use certificate pins for devices on your own network.

A router, NAS, printer or BMC serves a self-signed certificate, usually issued to `localhost`, so
Chrome refuses it whatever you trust. A pin records that device's public key (the SHA-256 of its
SubjectPublicKeyInfo) for one host:port. The engine has Chrome hand it every certificate error
(Security.setOverrideCertificateErrors on the browser target) and lets one through only when the
host:port is pinned AND a fresh handshake shows the pinned key; every other error is cancelled.

- Pins are refused for hosts that resolve to a public address: a bad certificate there is the
  attack, not a device.
- Not --ignore-certificate-errors-spki-list: Chrome lists it as a bad flag and shows an infobar on
  every tab, which shrinks the viewport on every site.
- The store is a JSON file (PH_TRUST_FILE, default $XDG_DATA_HOME/awto-play/trusted-certs.json),
  re-read on every decision, so a pin added by any engine or the CLI applies without a restart.
"""
import base64
import hashlib
import ipaddress
import json
import os
import socket
import ssl
import tempfile
import threading
from datetime import UTC, datetime
from urllib.parse import urlsplit

HANDSHAKE_TIMEOUT = 5


def store_path():
    p = os.environ.get("PH_TRUST_FILE")
    if p:
        return os.path.expanduser(p)
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "awto-play", "trusted-certs.json")


def endpoint(url):
    """(host, port) of an https/wss url, or of a bare `host[:port]`."""
    if "://" not in url:
        url = "https://" + url
    u = urlsplit(url)
    if u.scheme not in ("https", "wss"):
        raise ValueError(f"not an https url: {url!r}")
    if not u.hostname:
        raise ValueError(f"no host in {url!r}")
    return u.hostname.lower(), u.port or 443


def key(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def local_only(host):
    """Raise PermissionError unless every address `host` resolves to is non-public (RFC 1918,
    loopback, link-local, ULA, CGNAT)."""
    try:
        addrs = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError as e:
            raise ValueError(f"cannot resolve {host!r}: {e}") from None
        addrs = {ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos}
    public = sorted(str(a) for a in addrs if a.is_global or a.is_multicast or a.is_unspecified)
    if public:
        raise PermissionError(
            f"{host} resolves to a public address ({', '.join(public)}). Pins are only for devices "
            f"on your own network: a public site with a bad certificate is what this protects against.")


def _tlv(b, i):
    """(tag, value start, value end) of the DER element at b[i]."""
    tag, n, i = b[i], b[i + 1], i + 2
    if n & 0x80:
        k = n & 0x7F
        n, i = int.from_bytes(b[i:i + k], "big"), i + k
    return tag, i, i + n


def spki_sha256(der):
    """Base64 SHA-256 of a DER certificate's SubjectPublicKeyInfo (the format Chrome's SPKI pins use)."""
    _, i, _ = _tlv(der, 0)              # Certificate
    _, i, _ = _tlv(der, i)              # tbsCertificate
    if der[i] == 0xA0:                  # [0] version
        i = _tlv(der, i)[2]
    for _ in range(5):                  # serial, signature, issuer, validity, subject
        i = _tlv(der, i)[2]
    tag, _, end = _tlv(der, i)
    if tag != 0x30:
        raise ValueError("not an X.509 certificate: no SubjectPublicKeyInfo")
    return base64.b64encode(hashlib.sha256(der[i:end]).digest()).decode()


def live_cert(host, port):
    """The DER leaf certificate host:port presents. Unverified on purpose: the pin is the check."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), HANDSHAKE_TIMEOUT) as s, \
            ctx.wrap_socket(s, server_hostname=host) as t:
        return t.getpeercert(binary_form=True)


class Pins:
    def __init__(self, path=None):
        self.path = path or store_path()
        self._lock = threading.Lock()

    def load(self):
        try:
            with open(self.path) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def _save(self, pins):
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".trusted-certs-")
        with os.fdopen(fd, "w") as f:
            json.dump(pins, f, indent=2, sort_keys=True)
        os.replace(tmp, self.path)

    def add(self, url):
        """Pin the key host:port presents now. Returns the record, plus the key it replaced."""
        host, port = endpoint(url)
        local_only(host)
        der = live_cert(host, port)
        k = key(host, port)
        rec = {"spki_sha256": spki_sha256(der), "cert_sha256": hashlib.sha256(der).hexdigest(),
               "added": datetime.now(UTC).isoformat(timespec="seconds")}
        with self._lock:
            pins = self.load()
            old = pins.get(k)
            pins[k] = rec
            self._save(pins)
        replaced = old["spki_sha256"] if old and old["spki_sha256"] != rec["spki_sha256"] else None
        return {"pinned": k, **rec, "replaced": replaced}

    def remove(self, url):
        k = key(*endpoint(url))
        with self._lock:
            pins = self.load()
            gone = pins.pop(k, None) is not None
            if gone:
                self._save(pins)
        return {"removed": k if gone else None}

    def allows(self, url):
        """(ok, why) for a certificate error on `url`: pinned, and the live key still matches. A
        handshake per error, no cache: a LAN round trip is ms, and a cache is a window to swap keys."""
        try:
            host, port = endpoint(url)
        except ValueError as e:
            return False, str(e)
        k = key(host, port)
        pin = self.load().get(k)
        if not pin:
            return False, f"{k} is not pinned"
        try:
            live = spki_sha256(live_cert(host, port))
        except (OSError, ValueError) as e:
            return False, f"{k}: could not re-check its key: {e}"
        if live != pin["spki_sha256"]:
            return False, (f"{k} now presents a DIFFERENT key than the one pinned on {pin['added']}. "
                           f"Re-pin only if you changed its certificate yourself.")
        return True, f"{k} pinned"
