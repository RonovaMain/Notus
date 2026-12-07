"""Security checks of the remote API: what an attacker on the same Wi-Fi can and cannot do.

    python tests/test_security.py

Covers: TLS version and cipher suites (authenticated encryption only), tampered traffic is rejected (the MAC of the
record layer), nothing readable on the wire, certificate pinning input, guessing the access key is throttled, no open CORS
without a key, security headers. No Qt, no real model.
"""
import hashlib
import http.client
import json
import os
import socket
import ssl
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["NOTUS_DATA_DIR"] = tempfile.mkdtemp()

from notus import tls                                  # noqa: E402
from notus.gateway import Gateway                      # noqa: E402
from test_gateway import FakeBackend, FakeController, free_port   # noqa: E402

KEY = "KEY-MARKER-93f1c2a7"
PROMPT = "PROMPT-MARKER-7421"


def client_ctx(**kw) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                    # the phone pins the fingerprint instead
    return ctx


class Relay:
    """A man in the middle on the wire: copies every byte, records it, and can damage the server's answers."""

    def __init__(self, target_port: int) -> None:
        self.target = target_port
        self.armed = False
        self.up, self.down = bytearray(), bytearray()
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            up = socket.create_connection(("127.0.0.1", self.target))
            threading.Thread(target=self._pipe, args=(c, up, self.up, False), daemon=True).start()
            threading.Thread(target=self._pipe, args=(up, c, self.down, True), daemon=True).start()

    def _pipe(self, src, dst, log, from_server: bool) -> None:
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                log.extend(data)
                if from_server and self.armed:
                    data = data[:-1] + bytes([data[-1] ^ 0x01])        # one flipped bit
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (dst,):
                try:
                    s.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

    def close(self) -> None:
        self.srv.close()


def https_get(port, path="/health", key=""):
    c = http.client.HTTPSConnection("127.0.0.1", port, timeout=10, context=client_ctx())
    c.request("GET", path, headers={"Authorization": "Bearer " + key} if key else {})
    r = c.getresponse()
    body = r.read()
    headers = dict((k.lower(), v) for k, v in r.getheaders())
    c.close()
    return r.status, body, headers


def main() -> None:
    backend = FakeBackend()
    port = free_port()
    pair = tls.ensure_cert()
    assert pair is not None, "the 'cryptography' package is needed for this test"
    fp = tls.fingerprint(pair[0])
    gw = Gateway(FakeController(backend.port), "127.0.0.1", port, KEY, True, True, True, "t",
                 tls_context=tls.server_context(*pair), tls_fingerprint=fp)
    gw.start()
    try:
        # 1. protocol version and cipher: authenticated encryption only ---------------------------------------------
        s = client_ctx().wrap_socket(socket.create_connection(("127.0.0.1", port)))
        ver, cipher = s.version(), s.cipher()[0]
        s.close()
        assert ver in ("TLSv1.3", "TLSv1.2"), ver
        assert "GCM" in cipher or "CHACHA20" in cipher, cipher
        c12 = client_ctx()
        c12.maximum_version = ssl.TLSVersion.TLSv1_2
        s = c12.wrap_socket(socket.create_connection(("127.0.0.1", port)))
        assert s.version() == "TLSv1.2" and ("GCM" in s.cipher()[0] or "CHACHA20" in s.cipher()[0]) and s.cipher()[0].startswith("ECDHE"), s.cipher()
        s.close()
        print("PASS  negotiated %s / %s (AEAD, forward secrecy); TLS 1.2 fallback also AEAD + ECDHE" % (ver, cipher))

        # 2. old protocols and weak ciphers are refused ----------------------------------------------------------------
        def must_fail(configure) -> bool:
            ctx = client_ctx()
            try:
                configure(ctx)
            except (ValueError, ssl.SSLError):
                return None                                   # this Python cannot even try: skipped
            try:
                ctx.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5)).close()
            except (ssl.SSLError, OSError):
                return True
            return False

        def old_tls(ctx):
            ctx.set_ciphers("ALL:@SECLEVEL=0")
            ctx.minimum_version = ssl.TLSVersion.TLSv1
            ctx.maximum_version = ssl.TLSVersion.TLSv1_1

        def cbc_only(ctx):
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            ctx.set_ciphers("ECDHE-RSA-AES128-SHA:AES128-SHA:DES-CBC3-SHA:@SECLEVEL=0")

        r1, r2 = must_fail(old_tls), must_fail(cbc_only)
        assert r1 in (True, None) and r2 in (True, None), (r1, r2)
        print("PASS  TLS 1.0/1.1 and CBC/3DES/static-RSA suites are refused%s" % ("" if (r1 and r2) else " (some client options unavailable here: skipped)"))

        # 3. tampering on the wire is detected (the MAC of the record layer) -------------------------------------------
        relay = Relay(port)
        raw = b"GET /health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
        s = client_ctx().wrap_socket(socket.create_connection(("127.0.0.1", relay.port), timeout=10))
        s.sendall(raw)
        got = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            got += chunk
        s.close()
        assert b'"status": "ok"' in got, got[:200]            # control: an honest relay changes nothing
        s = client_ctx().wrap_socket(socket.create_connection(("127.0.0.1", relay.port), timeout=10))
        relay.armed = True                                    # the handshake is done: from now on the answers are damaged
        s.sendall(raw)
        try:
            while s.recv(65536):
                pass
            raise AssertionError("a modified answer was accepted")
        except ssl.SSLError as e:
            reason = str(e)
        s.close()
        relay.close()
        print("PASS  one flipped bit on the wire is rejected, not delivered (%s)" % reason.split("]")[-1].strip()[:60])

        # 4. nothing readable on the wire; the same capture shows plain HTTP in the clear -------------------------------
        relay = Relay(port)
        body = json.dumps({"messages": [{"role": "user", "content": PROMPT}]}).encode()
        c = http.client.HTTPSConnection("127.0.0.1", relay.port, timeout=10, context=client_ctx())
        c.request("POST", "/api/jobs", body, {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
        assert c.getresponse().status == 202
        c.close()
        wire = bytes(relay.up) + bytes(relay.down)
        assert PROMPT.encode() not in wire and KEY.encode() not in wire and b"Authorization" not in wire, "readable data on the wire!"
        relay.close()
        relay = Relay(port)
        c = http.client.HTTPConnection("127.0.0.1", relay.port, timeout=10)
        c.request("POST", "/api/jobs", body, {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
        c.getresponse().read()
        c.close()
        plain = bytes(relay.up)
        assert PROMPT.encode() in plain and KEY.encode() in plain                         # control: the capture works
        relay.close()
        print("PASS  over TLS neither the prompt nor the key appear on the wire (over plain HTTP both do)")

        # 5. pinning: a different certificate always has a different fingerprint -------------------------------------
        other = Path(tempfile.mkdtemp())
        tls._create(other / "c.pem", other / "k.pem")
        assert tls.fingerprint(other / "c.pem") != fp and len(fp) == 64
        assert len(tls.pretty_lines(fp)) == 4 and all(len(x) == 23 for x in tls.pretty_lines(fp))
        assert ":".join(tls.pretty_lines(fp)) == tls.pretty(fp)                      # nothing cut off
        print("PASS  fingerprint is 64 hex characters, shown whole in 4 lines of 8 bytes; another certificate differs")

        # 6. guessing the access key is throttled (also the right key during the pause) ---------------------------------
        gw.loopback_exempt = False
        codes = [https_get(port, "/api/info", "wrong-%d" % i)[0] for i in range(8)]
        assert codes == [401] * 7 + [401], codes
        st, body9, hdr = https_get(port, "/api/info", KEY)
        assert st == 429 and "retry-after" in hdr, (st, hdr)
        gw._auth_block.clear()
        gw._auth_fail.clear()
        assert https_get(port, "/api/info", KEY)[0] == 200
        gw.loopback_exempt = True
        print("PASS  8 wrong keys pause that address (HTTP 429 + Retry-After); this PC is never locked out")

        # 7. headers, CORS ---------------------------------------------------------------------------------------------
        st, _b, hdr = https_get(port, "/health")
        assert hdr.get("x-content-type-options") == "nosniff" and hdr.get("x-frame-options") == "DENY" and hdr.get("referrer-policy") == "no-referrer"
        assert hdr.get("access-control-allow-origin") == "*"                       # a key is set: fine
        gw.api_key = ""
        assert "access-control-allow-origin" not in https_get(port, "/health")[2]  # no key: no web page may read the answers
        gw.api_key = KEY
        print("PASS  security headers set; without an access key CORS is closed")
    finally:
        gw.stop()


if __name__ == "__main__":
    main()
