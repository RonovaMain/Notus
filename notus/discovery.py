"""Lets Notus Link find this computer without knowing its port: a tiny UDP responder.

The phone broadcasts the text "NOTUS?" to UDP port 47862 of the local network; every Notus with LAN sharing turned
on answers that datagram with a JSON line (name, port, version, whether a key is needed). The access key is never sent.
"""
from __future__ import annotations

import json
import os
import socket
import threading
from urllib.parse import quote

DISCOVERY_PORT = 47862


def make_link(host: str, port: int, key: str, name: str = "", fp: str = "") -> str:
    """notuslink://connect?host=…&port=…&key=…&name=…&fp=…   (what the QR code in Notus contains).
    fp = SHA-256 fingerprint of the TLS certificate: the phone pins it, so nobody can pose as this computer."""
    q = "host=%s&port=%d" % (quote(host, safe=""), port)
    if fp:
        q += "&fp=" + fp.lower()
    if key:
        q += "&key=" + quote(key, safe="")
    if name:
        q += "&name=" + quote(name, safe="")
    return "notuslink://connect?" + q


class DiscoveryResponder:
    def __init__(self, info_fn) -> None:
        self._info_fn = info_fn
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> bool:
        """False if the port is taken (another Notus copy); discovery is a convenience, never an error."""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            if os.name != "nt":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", DISCOVERY_PORT))
        except OSError:
            s.close()
            return False
        s.settimeout(0.4)
        self._sock = s
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="notus-discovery", daemon=True)
        self._thread.start()
        return True

    def _loop(self) -> None:
        sock = self._sock
        while not self._stop.is_set() and sock is not None:
            try:
                data, addr = sock.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data.strip().upper().startswith(b"NOTUS?"):
                continue
            try:
                reply = json.dumps(self._info_fn(), ensure_ascii=False).encode("utf-8")
                sock.sendto(reply, addr)
            except (OSError, ValueError, TypeError):
                pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
