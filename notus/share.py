"""Glue between the Qt application and the sharing gateway (runs the gateway, switches models on request)."""
from __future__ import annotations

import ipaddress
import os
import socket
import threading
import time

import psutil
from PyQt6.QtCore import QObject, pyqtSignal

from . import __version__
from .config import image_cap, image_side, vision_active
from . import tls
from .gateway import Controller, Gateway


def lan_addresses() -> list[tuple[str, str]]:
    """[(interface, ipv4)] of this computer, private networks first."""
    out = []
    try:
        for iface, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family != socket.AF_INET:
                    continue
                ip = ipaddress.ip_address(a.address)
                if ip.is_loopback or ip.is_link_local:
                    continue
                out.append((iface, a.address, ip.is_private))
    except Exception:
        return []
    out.sort(key=lambda x: not x[2])
    return [(i, a) for i, a, _ in out]


class ShareController(QObject, Controller):
    load_requested = pyqtSignal(str)
    unload_requested = pyqtSignal()
    status_changed = pyqtSignal()

    def __init__(self, ctx, parent=None) -> None:
        QObject.__init__(self, parent)
        self.ctx = ctx
        self.gw: Gateway | None = None
        self.error = ""
        self.api_activity = 0.0
        self._lock = threading.Lock()
        self._fail_seq = 0
        self._fail_msg = ""
        self.load_requested.connect(self._do_load)
        self.unload_requested.connect(ctx.server.unload)
        ctx.server.failed.connect(self._on_failed)

    # ---- main-thread slots ---------------------------------------------
    def _do_load(self, model_id: str) -> None:
        entry = self.ctx.store.get_model(model_id)
        if entry is not None:
            self.ctx.server.load(entry, self.ctx.store.s, self.ctx.hw)

    def _on_failed(self, message: str) -> None:
        self._fail_msg = message.strip().splitlines()[0] if message.strip() else "The model failed to load."
        self._fail_seq += 1

    def apply(self) -> None:
        """(Re)start the gateway according to the saved settings."""
        self.stop()
        s = self.ctx.store.s
        self.error = ""
        if not (s.share_enabled and s.mod_share):
            self.status_changed.emit()
            return
        if s.share_port == s.port:
            self.error = "The sharing port must differ from the internal backend port."
            self.status_changed.emit()
            return
        tls_ctx, fp = None, ""
        if s.share_lan:                                   # encryption only matters beyond this computer
            pair = tls.ensure_cert()
            if pair is not None:
                try:
                    tls_ctx, fp = tls.server_context(*pair), tls.fingerprint(pair[0])
                except (OSError, ValueError):
                    tls_ctx, fp = None, ""
        self.tls_fp = fp
        gw = Gateway(self, "0.0.0.0" if s.share_lan else "127.0.0.1", s.share_port, s.share_key,
                     s.share_allow_switch, s.share_autoload, s.share_webui, __version__,
                     tls_context=tls_ctx, tls_fingerprint=fp, require_tls=bool(s.share_require_tls and tls_ctx is not None))
        try:
            gw.start()
            self.gw = gw
        except OSError as e:
            self.error = "Cannot use port %d: %s" % (s.share_port, e)
        self.status_changed.emit()

    tls_fp = ""

    def new_certificate(self) -> str:
        """Replaces the certificate (phones that pinned the old one must be paired again). Returns the new fingerprint."""
        pair = tls.ensure_cert(regenerate=True)
        self.apply()
        return tls.fingerprint(pair[0]) if pair else ""

    def stop(self) -> None:
        if self.gw is not None:
            self.gw.stop()
            self.gw = None

    # ---- Controller (called from gateway threads) ----------------------
    def info(self) -> dict:
        s, srv = self.ctx.store.s, self.ctx.server
        cur = srv.entry if srv.state != "unloaded" else None
        ready = srv.state == "ready"
        models = [{"id": m.id, "name": m.name, "loaded": bool(ready and cur and cur.id == m.id), "vision": bool(vision_active(m, s) and cur is not None and cur.id == m.id and srv.vision_loaded)}
                  for m in list(s.models)]
        assistants = [] if not s.mod_assistants else [{"id": a.id, "name": a.name, "system_prompt": a.system_prompt, "temperature": a.temperature,
                       "think": a.think} for a in list(s.assistants)]
        side = image_side(image_cap(cur.load, srv._vram)) if cur is not None else 768
        for row, m in zip(models, list(s.models)):
            row["size"] = self._file_size(m.path)
            row["ctx"] = m.load.n_ctx
        hw = getattr(self.ctx, "hw", None)
        hardware = {}
        if hw is not None:
            hardware = {"cpu": hw.cpu_name, "ram_mb": hw.ram_total_mb, "gpu": hw.gpus[0].name if hw.gpus else "",
                        "vram_mb": hw.vram_total_mb}
        return {"state": srv.state, "loaded": cur.name if (ready and cur) else None, "models": models,
                "assistants": assistants, "image_side": side, "ctx": cur.load.n_ctx if (ready and cur) else 0,
                "hardware": hardware}

    _sizes: dict = {}

    @classmethod
    def _file_size(cls, path: str) -> int:
        """Model file size in bytes (cached: /api/info is polled by phones every few seconds)."""
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return 0
        hit = cls._sizes.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
        try:
            size = os.path.getsize(path)
        except OSError:
            return 0
        cls._sizes[path] = (mtime, size)
        return size

    def stop_generation(self) -> int:
        """Stop button in the Notus window: ends answers that phones / VS Code are waiting for."""
        return self.gw.stop_generation() if self.gw is not None else 0

    def _find(self, requested):
        if not requested:
            return None
        key = str(requested).strip().lower()
        for m in list(self.ctx.store.s.models):
            if m.id.lower() == key or m.name.lower() == key:
                return m
        return None

    def ensure_model(self, requested, allow_switch: bool, autoload: bool, timeout: float):
        srv, store = self.ctx.server, self.ctx.store
        with self._lock:
            entry = self._find(requested)
            cur = srv.entry if srv.state in ("loading", "ready") else None
            if cur is None:
                if not autoload:
                    return None, "No model is loaded in Notus (automatic loading is switched off)."
                models = list(store.s.models)
                target = entry or store.get_model(store.s.last_model_id) or (models[0] if models else None)
                if target is None:
                    return None, "The Notus model library is empty."
            elif entry is not None and entry.id != cur.id and allow_switch:
                target = entry
            else:
                target = cur
            need_load = cur is None or target.id != cur.id
            seq = self._fail_seq
            if need_load:
                self.load_requested.emit(target.id)
            deadline = time.time() + timeout
            seen_loading = not need_load
            while time.time() < deadline:
                if srv.state == "ready" and srv.entry is not None and srv.entry.id == target.id:
                    return srv.port, ""
                if self._fail_seq != seq:
                    return None, self._fail_msg
                if srv.state == "loading":
                    seen_loading = True
                elif srv.state == "unloaded" and seen_loading:
                    return None, "The model was unloaded."
                time.sleep(0.25)
            return None, "Timed out while loading the model."

    def unload_model(self) -> None:
        self.unload_requested.emit()
        for _ in range(40):
            if self.ctx.server.state == "unloaded":
                break
            time.sleep(0.25)

    def touch(self) -> None:
        self.api_activity = time.time()

    def web_theme(self) -> tuple[str, str]:
        """The web chat wears the same theme as the desktop window."""
        c = self.ctx.colors
        try:
            vars_ = [("bg", c["bg"]), ("s1", c["surface"]), ("s2", c["surface2"]), ("bd", c["border"]), ("tx", c["text"]),
                     ("mu", c["muted"]), ("ub", c["user_bubble"]), ("ac", c["accent"]), ("cb", c["code_bg"]), ("dg", c["danger"]),
                     ("ap", c.get("primary_text", c["accent_text"]))]
            if c.get("grad"):
                vars_.append(("pg", "linear-gradient(90deg,%s)" % ",".join(c["grad"])))
            css = ":root{%s;color-scheme:%s}" % (";".join("--%s:%s" % kv for kv in vars_), "dark" if c.get("dark") else "light")
            return css, c["bg"]
        except (KeyError, TypeError):
            return "", "#0d0f15"
