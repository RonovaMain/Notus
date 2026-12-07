"""Gateway tests for Notus Link: background jobs, stop, discovery, richer /health + /api/info. No Qt, no real model.

    python tests/test_gateway.py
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
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["NOTUS_DATA_DIR"] = tempfile.mkdtemp()

from notus import discovery, tls                 # noqa: E402
from notus.gateway import Controller, Gateway    # noqa: E402


def free_port(kind=socket.SOCK_STREAM):
    s = socket.socket(socket.AF_INET, kind)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FakeBackend:
    """Stands in for llama-server: streams a few words per request, can be slow or fail."""

    def __init__(self):
        self.aborted = 0
        backend = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n))
                text = body["messages"][-1]["content"]
                if text == "fail":
                    data = json.dumps({"error": {"message": "backend exploded"}}).encode()
                    self.send_response(500)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                words = 60 if text == "slow" else 5
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    first = {"choices": [{"delta": {"reasoning_content": "hmm "}}]}
                    self.wfile.write(("data: %s\n\n" % json.dumps(first)).encode())
                    self.wfile.flush()
                    for i in range(words):
                        chunk = {"choices": [{"delta": {"content": "w%d " % i}}]}
                        self.wfile.write(("data: %s\n\n" % json.dumps(chunk)).encode())
                        self.wfile.flush()
                        time.sleep(0.05)
                    self.wfile.write(b"data: [DONE]\n\n")
                except (BrokenPipeError, ConnectionResetError, OSError):
                    backend.aborted += 1

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class FakeController(Controller):
    def __init__(self, backend_port):
        self.backend_port = backend_port

    def info(self):
        return {"state": "ready", "loaded": "demo", "models": [{"id": "1", "name": "demo", "loaded": True, "vision": False, "size": 123, "ctx": 4096}],
                "assistants": [], "image_side": 768, "ctx": 4096, "hardware": {}}

    def ensure_model(self, requested, allow_switch, autoload, timeout):
        return self.backend_port, ""

    def unload_model(self):
        pass


KEY = "secret"
PORT = 0


def call(method, path, body=None, key=KEY, timeout=15):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    headers = {"Authorization": "Bearer " + key} if key else {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    c.request(method, path, data, headers)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        return r.status, json.loads(raw)
    except ValueError:
        return r.status, raw


def poll_until_done(job_id, limit=20.0):
    c = r = 0
    content, reasoning, last = "", "", None
    end = time.time() + limit
    while time.time() < end:
        st, snap = call("GET", "/api/jobs/%s?c=%d&r=%d&wait=2" % (job_id, c, r))
        assert st == 200, snap
        content += snap["content"]
        reasoning += snap["reasoning"]
        c, r, last = snap["c"], snap["r"], snap
        if snap["done"]:
            return content, reasoning, last
    raise AssertionError("job did not finish")


def main():
    global PORT
    backend = FakeBackend()
    PORT = free_port()
    disc_port = free_port(socket.SOCK_DGRAM)
    discovery.DISCOVERY_PORT = disc_port
    pair = tls.ensure_cert()
    assert pair is not None, "the 'cryptography' package is needed for this test"
    fp = tls.fingerprint(pair[0])
    gw = Gateway(FakeController(backend.port), "0.0.0.0", PORT, KEY, True, True, True, "9.9.9",
                 tls_context=tls.server_context(*pair), tls_fingerprint=fp)
    gw.start()
    try:
        # health: no key needed, no secrets in it
        st, h = call("GET", "/health", key="")
        assert st == 200 and h["status"] == "ok" and h["app"] == "notus" and h["auth"] is True and "jobs" in h["features"], h
        assert h["version"] == "9.9.9" and "secret" not in json.dumps(h)
        print("PASS  /health: name, version, auth flag, features")

        st, _ = call("GET", "/api/info", key="wrong")
        assert st == 401
        st, info = call("GET", "/api/info")
        assert st == 200 and info["generating"] is False and info["jobs"] == 0 and info["models"][0]["size"] == 123 and "stop" in info["features"], info
        print("PASS  /api/info: key required, size / ctx / generating / features")

        # background job: fetch the answer in pieces with long polling
        st, j = call("POST", "/api/jobs", {"model": "demo", "messages": [{"role": "user", "content": "short"}]})
        assert st == 202 and j["id"], (st, j)
        content, reasoning, last = poll_until_done(j["id"])
        assert content == "w0 w1 w2 w3 w4 " and reasoning == "hmm " and last["status"] == "done" and last["tokens"] == 5, (content, last)
        st, again = call("GET", "/api/jobs/%s?c=0&r=0" % j["id"])                  # a finished job can be fetched again later
        assert again["content"] == content and again["done"], again
        print("PASS  background job: long poll delivers the whole answer, result stays available")

        # the phone is gone: nobody polls, the job still finishes on the PC
        st, j2 = call("POST", "/api/jobs", {"messages": [{"role": "user", "content": "short"}]})
        time.sleep(1.2)
        st, snap = call("GET", "/api/jobs/%s" % j2["id"])
        assert snap["done"] and snap["status"] == "done" and snap["content"].startswith("w0"), snap
        print("PASS  background job finishes without anyone polling")

        # cancel
        st, j3 = call("POST", "/api/jobs", {"messages": [{"role": "user", "content": "slow"}]})
        st, snap = call("GET", "/api/jobs/%s?wait=5" % j3["id"])
        assert snap["content"] or snap["reasoning"], snap
        st, info = call("GET", "/api/info")
        assert info["generating"] is True and info["jobs"] == 1, info
        st, res = call("POST", "/api/jobs/%s/cancel" % j3["id"], {})
        assert st == 200
        content, _r, last = poll_until_done(j3["id"])
        assert last["status"] == "cancelled" and len(content.split()) < 60, last
        time.sleep(0.3)
        assert backend.aborted >= 1                                                 # the model backend really stopped
        print("PASS  job cancel stops the generation on the backend")

        # backend error -> job error with the message
        st, j4 = call("POST", "/api/jobs", {"messages": [{"role": "user", "content": "fail"}]})
        _c, _r, last = poll_until_done(j4["id"])
        assert last["status"] == "error" and "exploded" in last["error"], last
        print("PASS  backend error reaches the phone")

        st, _ = call("POST", "/api/jobs", {"messages": []})
        assert st == 400
        st, _ = call("GET", "/api/jobs/nope")
        assert st == 404
        st, lst = call("GET", "/api/jobs")
        assert st == 200 and len(lst["jobs"]) >= 4
        print("PASS  job validation: empty request, unknown id, listing")

        # /api/stop ends a streaming answer cleanly
        lines = []
        started = threading.Event()

        def stream():
            c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=15)
            c.request("POST", "/v1/chat/completions", json.dumps({"stream": True, "messages": [{"role": "user", "content": "slow"}]}).encode(),
                      {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
            r = c.getresponse()
            while True:
                ln = r.readline()
                if not ln:
                    break
                lines.append(ln.decode().strip())
                started.set()
            c.close()
        t = threading.Thread(target=stream)
        t.start()
        assert started.wait(5)
        time.sleep(0.2)
        before = backend.aborted
        st, res = call("POST", "/api/stop", {})
        assert st == 200 and res["stopped"] >= 1, res
        t.join(8)
        assert not t.is_alive() and "data: [DONE]" in lines, lines[-3:]
        time.sleep(0.3)
        assert backend.aborted > before
        st, info = call("GET", "/api/info")
        assert info["generating"] is False, info
        print("PASS  /api/stop ends a running stream with [DONE] and stops the backend")

        # discovery over UDP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(3)
        s.sendto(b"NOTUS?", ("127.0.0.1", disc_port))
        data, _addr = s.recvfrom(2048)
        s.close()
        d = json.loads(data)
        assert d["app"] == "notus" and d["port"] == PORT and d["auth"] is True and d["version"] == "9.9.9" and "secret" not in data.decode(), d
        print("PASS  UDP discovery answers with port / version, never with the key")

        # ---- encryption: TLS and plain HTTP on the same port --------------------------------------------
        def tls_call(method, path, body=None, key=KEY):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE                     # the phone pins the fingerprint instead; checked below
            c = http.client.HTTPSConnection("127.0.0.1", PORT, timeout=15, context=ctx)
            c.connect()
            peer = c.sock.getpeercert(binary_form=True)
            c.request(method, path, json.dumps(body).encode() if body is not None else None,
                      {"Authorization": "Bearer " + key, "Content-Type": "application/json"} if key else {})
            r = c.getresponse()
            raw = r.read()
            c.close()
            return r.status, json.loads(raw), hashlib.sha256(peer).hexdigest()

        st, h, seen = tls_call("GET", "/health", key="")
        assert st == 200 and h["tls"] is True and h["fp"] == fp and seen == fp, (h, seen, fp)
        st, info, _ = tls_call("GET", "/api/info")
        assert st == 200 and info["encrypted"] is True and info["fp"] == fp, info
        st, info = call("GET", "/api/info")
        assert info["encrypted"] is False                     # plain HTTP still works while encryption is optional
        st, j5, _ = tls_call("POST", "/api/jobs", {"messages": [{"role": "user", "content": "short"}]})
        assert st == 202
        content, _r, last = poll_until_done(j5["id"])         # the whole job flow also works over plain; here just check TLS fetch
        st, snap, _ = tls_call("GET", "/api/jobs/%s?c=0&r=0" % j5["id"])
        assert snap["content"] == content == "w0 w1 w2 w3 w4 ", snap
        print("PASS  TLS and plain HTTP share one port; the certificate matches the advertised fingerprint")

        # garbage that looks like a TLS handshake must not hurt the server
        g = socket.create_connection(("127.0.0.1", PORT), timeout=3)
        g.sendall(b"\x16\x03\x01\x00\x10garbage-garbage")
        g.close()
        st, _ = call("GET", "/health", key="")
        assert st == 200
        print("PASS  a broken TLS handshake is ignored")

        # encryption required: plain HTTP from other devices is refused (this PC itself stays exempt)
        gw.require_tls, gw.loopback_exempt = True, False
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        c.request("GET", "/health")
        r = c.getresponse()
        body = r.read().decode()
        assert r.status == 426 and "https" in body, (r.status, body)
        st, h, _ = tls_call("GET", "/health", key="")
        assert st == 200
        gw.loopback_exempt = True
        st, _ = call("GET", "/health", key="")
        assert st == 200
        gw.require_tls = False
        print("PASS  'accept only encrypted connections': plain HTTP gets 426, TLS works, this PC stays exempt")

        # a new certificate changes the fingerprint
        pair2 = tls.ensure_cert(regenerate=True)
        assert tls.fingerprint(pair2[0]) != fp
        print("PASS  a new certificate has a different fingerprint")
    finally:
        gw.stop()

    # stopping the gateway also stops the responder
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0.8)
    s.sendto(b"NOTUS?", ("127.0.0.1", disc_port))
    try:
        s.recvfrom(2048)
        raise AssertionError("responder still answers after stop")
    except (socket.timeout, ConnectionResetError):
        pass
    s.close()

    link = discovery.make_link("192.168.1.20", 8080, "a b&c", "My PC", "AB" * 32)
    u = urlparse(link)
    q = parse_qs(u.query)
    assert u.scheme == "notuslink" and q["host"] == ["192.168.1.20"] and q["port"] == ["8080"] and q["key"] == ["a b&c"] and q["name"] == ["My PC"], link
    assert q["fp"] == ["ab" * 32]
    assert "key=" not in discovery.make_link("10.0.0.2", 8080, "", "")
    print("PASS  connection link round-trips (key and name are URL-encoded)")


if __name__ == "__main__":
    main()
