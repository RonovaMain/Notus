"""Sharing gateway: OpenAI-compatible API + built-in web chat (standard library only, no Qt).

One stable address (host:port) in front of the internal llama-server:
  * /v1/chat/completions, /v1/completions, /v1/models   - for VS Code, Continue, scripts ...
  * /                                                     - mobile-friendly web chat (phone / laptop browser)
  * /api/info, /api/load, /api/unload, /api/stop          - used by the web chat and Notus Link
  * /api/jobs                                              - background generation for Notus Link (see jobs.py)
The gateway can load / switch models on demand through the controller (the Qt side).
A small UDP responder (discovery.py) lets Notus Link find the computer on the local network.
"""
from __future__ import annotations

import hmac
import http.client
import json
import os
import socket
import ssl
import threading
import time
from urllib.parse import parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import paths
from .discovery import DiscoveryResponder
from .jobs import JobManager

MAX_BODY = 64 * 1024 * 1024
PROXY_PATHS = {
    "/v1/chat/completions": "/v1/chat/completions",
    "/chat/completions": "/v1/chat/completions",
    "/v1/completions": "/v1/completions",
    "/completions": "/v1/completions",
}
LOAD_TIMEOUT = 900.0
AUTH_FAILS, AUTH_WINDOW, AUTH_BLOCK = 8, 60.0, 60.0    # 8 wrong keys within a minute: that address is paused for a minute
FEATURES = ["jobs", "stop", "discovery", "tls"]       # what Notus Link may rely on (reported by /health and /api/info)


class Controller:
    """What the gateway needs from the application (implemented on the Qt side)."""

    def info(self) -> dict:                     # models, assistants, state ...
        raise NotImplementedError

    def ensure_model(self, requested, allow_switch: bool, autoload: bool, timeout: float):
        """Make sure a model is ready. Returns (internal_port or None, error_message)."""
        raise NotImplementedError

    def unload_model(self) -> None:
        raise NotImplementedError

    def touch(self) -> None:                    # remote activity (for the idle auto-unload)
        pass

    def web_theme(self) -> tuple[str, str]:
        """(CSS that overrides the web chat colours, browser theme colour). Empty = the page's built-in light/dark."""
        return "", "#0d0f15"


class Gateway:
    def __init__(self, controller: Controller, host: str, port: int, api_key: str = "", allow_switch: bool = True,
                 autoload: bool = True, webui: bool = True, version: str = "", tls_context: ssl.SSLContext | None = None,
                 tls_fingerprint: str = "", require_tls: bool = False) -> None:
        self.controller = controller
        # TLS and plain HTTP share one port (the first byte tells them apart). With require_tls other devices must use TLS.
        self.tls_context, self.tls_fp, self.require_tls = tls_context, tls_fingerprint, require_tls
        self.loopback_exempt = True
        self._auth_lock = threading.Lock()
        self._auth_fail: dict[str, list[float]] = {}
        self._auth_block: dict[str, float] = {}
        self.host, self.port, self.api_key = host, port, api_key
        self.allow_switch, self.autoload, self.webui, self.version = allow_switch, autoload, webui, version
        self.stats = {"requests": 0, "errors": 0, "last_client": "", "last_time": 0.0}
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.jobs = JobManager(self)
        self.discovery: DiscoveryResponder | None = None
        self._active: dict[int, dict] = {}          # generations that stream through this gateway right now
        self._active_lock = threading.Lock()
        self._active_seq = 0

    # ---- guessing the access key: slowed down to nothing -------------------
    def auth_blocked(self, ip: str) -> int:
        """Seconds left of the pause for this address (0 = free). This computer itself is never paused."""
        if self.loopback_exempt and ip in ("127.0.0.1", "::1"):
            return 0
        with self._auth_lock:
            left = self._auth_block.get(ip, 0.0) - time.time()
            if left > 0:
                return int(left) + 1
            self._auth_block.pop(ip, None)
            return 0

    def auth_failed(self, ip: str) -> None:
        now = time.time()
        with self._auth_lock:
            recent = [t for t in self._auth_fail.get(ip, []) if now - t < AUTH_WINDOW] + [now]
            if len(recent) >= AUTH_FAILS:
                self._auth_block[ip] = now + AUTH_BLOCK
                recent = []
            self._auth_fail[ip] = recent

    def auth_ok(self, ip: str) -> None:
        with self._auth_lock:
            self._auth_fail.pop(ip, None)

    # ---- generations that are running ------------------------------------
    def register(self, sock, client: str) -> int:
        """sock = the connection to the model backend (kept separately: http.client forgets it for HTTP/1.0 answers)."""
        with self._active_lock:
            self._active_seq += 1
            self._active[self._active_seq] = {"sock": sock, "client": client, "stopped": False, "since": time.time()}
            return self._active_seq

    def unregister(self, token: int) -> bool:
        """Forget the generation; True if it was stopped on purpose."""
        with self._active_lock:
            entry = self._active.pop(token, None)
        return bool(entry and entry["stopped"])

    def was_stopped(self, token: int) -> bool:
        with self._active_lock:
            e = self._active.get(token)
            return bool(e and e["stopped"])

    def stop_generation(self) -> int:
        """Stops every running answer (streams and background jobs). Returns how many were stopped."""
        with self._active_lock:
            entries = list(self._active.values())
            for e in entries:
                e["stopped"] = True
        for e in entries:
            sock = e["sock"]
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)        # wakes the handler thread blocked on the model backend
                except OSError:
                    pass
        return len(entries) + self.jobs.cancel_all()

    @property
    def generating(self) -> bool:
        with self._active_lock:
            if self._active:
                return True
        return self.jobs.generating_count() > 0

    def active_clients(self) -> list[str]:
        with self._active_lock:
            return [e["client"] for e in self._active.values()]

    def _discovery_info(self) -> dict:
        try:
            model = self.controller.info().get("loaded")
        except Exception:
            model = None
        return {"app": "notus", "name": socket.gethostname(), "port": self.port, "version": self.version,
                "auth": bool(self.api_key), "model": model, "tls": self.tls_context is not None, "fp": self.tls_fp}

    # ---- lifecycle -----------------------------------------------------
    def start(self) -> None:
        """Raises OSError if the port is busy."""
        gw = self

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = os.name != "nt"     # on Windows SO_REUSEADDR would hide port conflicts

            def finish_request(self, request, client_address):
                """Runs in the connection's own thread: TLS handshake or plain HTTP, decided by the first byte."""
                sock = request
                try:
                    request.settimeout(10)
                    first = request.recv(1, socket.MSG_PEEK)
                    if not first:
                        return
                    if first == b"\x16" and gw.tls_context is not None:
                        sock = gw.tls_context.wrap_socket(request, server_side=True)
                    elif gw.require_tls and not (gw.loopback_exempt and client_address[0] in ("127.0.0.1", "::1")):
                        body = b'{"error": {"message": "Encryption is required: connect with https:// (Notus Link does this by itself)."}}'
                        request.sendall(b"HTTP/1.1 426 Upgrade Required\r\nContent-Type: application/json\r\nConnection: close\r\n"
                                        b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                        return
                    sock.settimeout(None)
                except (OSError, ssl.SSLError):
                    return                                # port scanner, wrong protocol, handshake refused
                try:
                    self.RequestHandlerClass(sock, client_address, self)
                finally:
                    if sock is not request:
                        try:
                            sock.close()
                        except OSError:
                            pass

        self._server = Server((self.host, self.port), _make_handler(self))
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.3},
                                        name="notus-gateway", daemon=True)
        self._thread.start()
        if self.host not in ("127.0.0.1", "localhost"):
            self.discovery = DiscoveryResponder(self._discovery_info)
            if not self.discovery.start():
                self.discovery = None

    def stop(self) -> None:
        if self.discovery is not None:
            self.discovery.stop()
            self.discovery = None
        self.jobs.cancel_all()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None

    @property
    def running(self) -> bool:
        return self._server is not None

    def _note(self, client: str, error: bool = False) -> None:
        self.stats["requests"] += 1
        self.stats["errors"] += 1 if error else 0
        self.stats["last_client"], self.stats["last_time"] = client, time.time()


def _make_handler(gw: Gateway):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Notus"
        protocol_version = "HTTP/1.0"            # responses end by closing the connection (works for SSE streams)

        def log_message(self, *args) -> None:
            pass

        # ---- helpers ---------------------------------------------------
        def _cors(self) -> None:
            if not gw.api_key:           # without a key no web page may read answers: any site could otherwise use your model
                return
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "authorization, content-type, x-api-key")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _error(self, status: int, message: str) -> None:
            gw._note(self.client_address[0], True)
            self._json(status, {"error": {"message": message, "type": "notus_error", "code": status}})

        @property
        def is_tls(self) -> bool:
            return isinstance(self.connection, ssl.SSLSocket)

        def _authorized(self) -> bool:
            if not gw.api_key:
                return True
            ip = self.client_address[0]
            if gw.auth_blocked(ip):                       # too many wrong keys: do not even compare
                return False
            auth = self.headers.get("Authorization", "")
            token = auth[7:].strip() if auth.lower().startswith("bearer ") else self.headers.get("x-api-key", "")
            ok = hmac.compare_digest(token.encode("utf-8"), gw.api_key.encode("utf-8"))      # constant time
            if ok:
                gw.auth_ok(ip)
            return ok

        def _reject_auth(self) -> None:
            ip = self.client_address[0]
            wait = gw.auth_blocked(ip)
            if wait:
                body = json.dumps({"error": {"message": "too many wrong keys, try again in %d s" % wait, "type": "notus_error", "code": 429}}).encode()
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Retry-After", str(wait))
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            gw.auth_failed(ip)
            self._error(401, "invalid or missing API key")

        def _body(self) -> bytes | None:
            try:
                n = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._error(411, "Content-Length required")
                return None
            if n > MAX_BODY:
                self._error(413, "request too large")
                return None
            return self.rfile.read(n)

        # ---- routes ----------------------------------------------------
        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                if not gw.webui:
                    return self._error(404, "the web chat is disabled in Notus settings")
                from .webui import HTML
                css, bar = gw.controller.web_theme()
                page = HTML.replace("__VERSION__", gw.version).replace("/*__THEME__*/", css).replace("__THEMECOLOR__", bar)
                return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/health":
                info = gw.controller.info()
                return self._json(200, {"status": "ok", "state": info.get("state"), "model": info.get("loaded"), "app": "notus",
                                        "name": socket.gethostname(), "version": gw.version, "auth": bool(gw.api_key),
                                        "features": FEATURES, "tls": gw.tls_context is not None, "fp": gw.tls_fp})
            if path in ("/favicon.ico", "/icon.png"):
                name, ctype = ("icon.ico", "image/x-icon") if path == "/favicon.ico" else ("icon.png", "image/png")
                try:
                    data = paths.asset(name).read_bytes()
                except OSError:
                    data = b""
                if not data:
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self._send(200, data, ctype)
            if not self._authorized():
                return self._reject_auth()
            if path in ("/v1/models", "/models"):
                info = gw.controller.info()
                data = [{"id": m["name"], "object": "model", "created": 0, "owned_by": "notus"} for m in info["models"]]
                return self._json(200, {"object": "list", "data": data})
            if path == "/api/info":
                info = gw.controller.info()
                info.update(version=gw.version, allow_switch=gw.allow_switch, name=socket.gethostname(), features=FEATURES,
                            generating=gw.generating, jobs=gw.jobs.running_count(), tls=gw.tls_context is not None, fp=gw.tls_fp,
                            encrypted=self.is_tls)
                return self._json(200, info)
            if path == "/api/jobs":
                return self._json(200, {"jobs": gw.jobs.listing()})
            if path.startswith("/api/jobs/"):
                job = gw.jobs.get(path[len("/api/jobs/"):].strip("/"))
                if job is None:
                    return self._error(404, "unknown job (it may have expired)")
                q = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}

                def num(name: str, default: float = 0) -> float:
                    try:
                        return float(q.get(name, [default])[0])
                    except (TypeError, ValueError):
                        return float(default)
                gw.controller.touch()
                return self._json(200, gw.jobs.snapshot(job, int(num("c")), int(num("r")), num("wait")))
            self._error(404, "unknown endpoint")

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if not self._authorized():
                return self._reject_auth()
            body = self._body()
            if body is None:
                return
            if path == "/api/load":
                if not gw.allow_switch:
                    return self._error(403, "model switching is disabled in Notus settings")
                try:
                    requested = json.loads(body or b"{}").get("model")
                except (ValueError, AttributeError):
                    requested = None
                port, err = gw.controller.ensure_model(requested, True, True, LOAD_TIMEOUT)
                if port is None:
                    return self._error(503, err)
                gw.controller.touch()
                return self._json(200, {"ok": True, "info": gw.controller.info()})
            if path == "/api/unload":
                if not gw.allow_switch:
                    return self._error(403, "model switching is disabled in Notus settings")
                gw.controller.unload_model()
                return self._json(200, {"ok": True})
            if path == "/api/stop":
                return self._json(200, {"ok": True, "stopped": gw.stop_generation()})
            if path == "/api/jobs":
                try:
                    data = json.loads(body or b"{}")
                except ValueError:
                    return self._error(400, "invalid JSON")
                if not isinstance(data, dict) or not isinstance(data.get("messages"), list) or not data["messages"]:
                    return self._error(400, "the request needs a non-empty \"messages\" list")
                job = gw.jobs.submit(data, self.client_address[0])
                return self._json(202, {"id": job.id, "status": job.status})
            if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                jid = path[len("/api/jobs/"):-len("/cancel")].strip("/")
                if not gw.jobs.cancel(jid):
                    return self._error(404, "unknown job (it may have expired)")
                return self._json(200, {"ok": True})
            target = PROXY_PATHS.get(path)
            if target is None:
                return self._error(404, "unknown endpoint")
            self._proxy(target, body)

        def _proxy(self, target: str, body: bytes) -> None:
            try:
                data = json.loads(body or b"{}")
                requested = data.get("model") if isinstance(data, dict) else None
            except ValueError:
                return self._error(400, "invalid JSON")
            port, err = gw.controller.ensure_model(requested, gw.allow_switch, gw.autoload, LOAD_TIMEOUT)
            if port is None:
                return self._error(503, err)
            gw.controller.touch()
            gw._note(self.client_address[0])
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3600)
            token = None
            started = False
            try:
                conn.connect()
                token = gw.register(conn.sock, self.client_address[0])
                conn.request("POST", target, body, {"Content-Type": "application/json"})
                resp = conn.getresponse()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.getheader("Content-Type") or "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self._cors()
                self.end_headers()
                started = True
                while True:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
                if gw.was_stopped(token):
                    self._end_stopped()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # either the client left (closing the backend connection stops the generation), or the backend
                # connection was cut on purpose by "Stop": then the client still gets a clean end of the stream
                if gw.was_stopped(token):
                    self._end_stopped()
            except (OSError, http.client.HTTPException) as e:      # includes IncompleteRead (backend crashed)
                if gw.was_stopped(token):         # stopped on purpose (Stop in Notus or POST /api/stop)
                    self._end_stopped()
                elif not started:
                    self._error(502, "the model backend is not reachable: %s" % e)
                else:                         # the stream was already open: finish it with an error event
                    gw._note(self.client_address[0], True)
                    try:
                        msg = {"error": {"message": "The model on the computer stopped while answering (%s)." % e}}
                        self.wfile.write(("data: %s\n\n" % json.dumps(msg)).encode("utf-8"))
                        self.wfile.flush()
                    except OSError:
                        pass
            finally:
                gw.unregister(token)
                conn.close()

        def _end_stopped(self) -> None:
            try:
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except OSError:
                pass

    return Handler
