"""cert_pin_test.py — LAN certificate pins (`trust`) against real self-signed HTTPS servers.

- An unpinned self-signed site is refused with an error naming the fix, not a blank page.
- A public host cannot be pinned (no network: an IP literal is refused before any connection).
- Pinned: the site loads. Pins are per host:port: a second unpinned port is still refused.
- The device's key changes under the same host:port: refused, the pin is not silently updated.
- Unpin: refused again. The store is PH_TRUST_FILE under tmp/, never your real pins.
- Isolated engine on :8739, headed on its own Xvfb (`--headed` for the desktop).

    python scripts/cert_pin_test.py

Results: tmp/logs/cert-pin-test.log
"""
import argparse
import http.server
import os
import shutil
import ssl
import subprocess
import sys
import threading

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from engine import connect  # noqa: E402

LOG = os.path.join(REPO, "tmp", "logs", "cert-pin-test.log")
WORK = os.path.join(REPO, "tmp", "cert-pin-test")

PASS, FAIL = [], []
_fh = None


def say(*a):
    line = " ".join(str(x) for x in a)
    print(line, flush=True)
    if _fh:
        _fh.write(line + "\n"); _fh.flush()


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    say(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


class Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        b = b"<title>device</title><p>admin ui</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def selfsigned(name):
    """A key + certificate for CN=localhost only, like a stock NAS: wrong name AND unknown issuer."""
    key, crt = os.path.join(WORK, f"{name}.key"), os.path.join(WORK, f"{name}.crt")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-keyout", key, "-out", crt, "-days", "2", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
    return crt, key


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass                # the engine's key check hangs up straight after the handshake


def serve(cert, port=0):
    srv = Server(("127.0.0.1", port), Site)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*cert)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def goto(p, url):
    """(title, None) or (None, error text)."""
    try:
        return connect.call("goto", port=p, url=url, timeout=60).get("title"), None
    except connect.EngineError as e:
        return None, str(e)


def trust(p, **kw):
    try:
        return connect.call("trust", port=p, timeout=30, **kw), None
    except connect.EngineError as e:
        return None, str(e)


def main():
    global _fh
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8739, help="isolated engine port (never 8731)")
    ap.add_argument("--headed", action="store_true", help="show the browser on your desktop")
    a = ap.parse_args()
    if a.port == 8731:
        sys.exit("refusing to run on 8731: use an isolated engine")
    if connect.reachable(a.port):
        sys.exit(f"an engine is already on :{a.port}; stop it first (the pin store is fixed at spawn)")
    if not a.headed:
        os.environ["PH_DISPLAY"] = "xvfb"
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    _fh = open(LOG, "w")
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK)
    os.environ["PH_TRUST_FILE"] = os.path.join(WORK, "trusted-certs.json")
    first, second = selfsigned("first"), selfsigned("second")
    dev, other = serve(first), serve(first)
    url = f"https://127.0.0.1:{dev.server_address[1]}/"
    other_url = f"https://127.0.0.1:{other.server_address[1]}/"
    p = a.port
    try:
        connect.ensure(p, want_browser=True)
        st = connect.call("status", port=p, method="GET")
        ok("Chrome hands certificate errors to the engine", st.get("cert_override") is True,
           f"cert_override={st.get('cert_override')}")

        title, err = goto(p, url)
        ok("unpinned self-signed site is refused by name", title is None and "certificate refused" in
           (err or "") and "trust" in err, (err or title or "")[:120])

        r, err = trust(p, url="https://1.1.1.1/")
        ok("a public host cannot be pinned", r is None and "public address" in (err or ""),
           (err or "")[:80])

        r, err = trust(p, url=url)
        ok("pin a LAN device", r is not None and r.get("spki_sha256"), (err or str(r))[:120])
        title, err = goto(p, url)
        ok("the pinned device loads", title == "device", (err or title or "")[:120])
        title, err = goto(p, other_url)
        ok("a pin covers one host:port only", title is None and "certificate refused" in (err or ""),
           (err or title or "")[:80])

        # Same host:port, new key: an impostor, or a device whose certificate was replaced.
        port = dev.server_address[1]
        dev.shutdown(); dev.server_close()
        dev = serve(second, port)
        title, err = goto(p, url)
        ok("a changed key is refused, not re-pinned", title is None and "DIFFERENT key" in (err or ""),
           (err or title or "")[:120])

        r, err = trust(p, url=url)
        ok("re-pinning reports the key it replaced", r is not None and r.get("replaced"),
           (err or str(r))[:120])
        title, _ = goto(p, url)
        ok("the re-pinned device loads", title == "device", title)

        r, err = trust(p, url=url, remove=True)
        ok("unpin", r is not None and r.get("removed"), (err or str(r))[:80])
        title, err = goto(p, url)
        ok("refused again after unpin", title is None and "certificate refused" in (err or ""),
           (err or title or "")[:80])
        r, _ = trust(p)
        ok("list shows the store", r is not None and r.get("pins") == {}, str(r)[:120])
    finally:
        try:
            connect.call("shutdown", port=p, timeout=15.0)
        except Exception as e:
            say(f"  shutdown: {str(e)[:80]}")
        dev.shutdown(); other.shutdown()
        say(f"\n{len(PASS)} passed, {len(FAIL)} failed")
        say(f"log: {LOG}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
