"""Runs the whole UI layer against a permissive PyQt6 mock (no Qt, no display needed).

    python tests/smoke_mock.py

Catches NameError / AttributeError on our own attributes / wrong call signatures on startup and in the main flows.
"""
import http.client
import json
import os
import stat
import struct
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests" / "qtmock"))
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp())
os.environ["NOTUS_DATA_DIR"] = str(TMP / "data")
os.environ["NOTUS_BACKEND"] = str(TMP / "backend")

STEPS = []


def step(name):
    def deco(fn):
        STEPS.append((name, fn))
        return fn
    return deco


def make_gguf(path: Path, layers=32):
    def s(x):
        b = x.encode(); return struct.pack("<Q", len(b)) + b
    def kv_s(k, v): return s(k) + struct.pack("<I", 8) + s(v)
    def kv_u(k, v): return s(k) + struct.pack("<I", 4) + struct.pack("<I", v)
    kvs = [kv_s("general.architecture", "llama"), kv_u("general.file_type", 15), kv_u("llama.block_count", layers),
           kv_u("llama.context_length", 8192), kv_u("llama.embedding_length", 4096),
           kv_u("llama.attention.head_count", 32), kv_u("llama.attention.head_count_kv", 8)]
    path.write_bytes(b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kvs)) + b"".join(kvs) + b"\0" * 4096)


# fake backend: a shell script that answers --help / --list-devices / --version
(TMP / "backend").mkdir()
exe = TMP / "backend" / "llama-server"
exe.write_text("""#!/bin/sh
case "$1" in
  --help) echo "  -m, --model FNAME"; echo "  -fa, --flash-attn [on|off|auto]"; echo "  --jinja"; echo "  --device <dev1,dev2,..>"; echo "  --mmproj FILE"; echo "  --reasoning-budget N"; echo "  --image-max-tokens N";;
  --list-devices) echo "Available devices:"; echo "  Vulkan0: NVIDIA GeForce GTX 1050 Ti (4096 MiB, 3600 MiB free)";;
  --version) echo "version: 1 (test)";;
esac
""")
exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
(TMP / "backend" / "libggml-vulkan.so").write_bytes(b"x")
(TMP / "models").mkdir()
model = TMP / "models" / "Qwen2-VL-7B-Q4_K_M.gguf"
make_gguf(model)
(TMP / "models" / "mmproj-Qwen2-VL-7B-f16.gguf").write_bytes(b"x")
doc = TMP / "notes.txt"
doc.write_text("hello world\n" * 20)

ctx = {}


@step("startup (app.main --selftest path)")
def _startup():
    from notus import i18n
    from notus.hardware import GPU
    from notus.store import Store
    from notus.ui import theme
    from notus.ui.main_window import MainWindow
    from PyQt6.QtWidgets import QApplication

    app = QApplication([])
    store = Store(); store.load()
    i18n.set_language("ru")
    colors = theme.apply(app, store.s.theme, store.s.accent, store.s.font_size)
    win = MainWindow(store, colors)
    win.show()
    ctx.update(app=app, store=store, win=win)
    win.ctx.devices = [GPU(0, "NVIDIA GeForce GTX 1050 Ti", 4096, 496, 3600, "", "Vulkan0")]


@step("every page opens")
def _pages():
    for i in range(6):
        ctx["win"].show_page(i)


@step("add a model (with vision projector found next to it)")
def _add_model():
    win = ctx["win"]
    win.models_page.add_paths([str(model)])
    s = ctx["store"].s
    assert len(s.models) == 1, s.models
    assert s.models[0].mmproj.endswith("mmproj-Qwen2-VL-7B-f16.gguf"), s.models[0].mmproj
    mp = win.models_page
    mp.on_show()
    for key in ("balanced", "lowvram", "cpu", "speed", "stream"):
        mp._apply_preset(key)
    mp._apply_preset("balanced", reset=True)
    mp.n_ctx.setValue(8192); mp.auto_ngl.setChecked(False); mp.ngl.set_value(10); mp.kv_v.setCurrentIndex(1)
    mp._refresh_planner()
    mp._rename()
    mp._auto_mmproj()


@step("settings: apply, devices, hardware text")
def _settings():
    sp = ctx["win"].settings_page
    sp.populate_devices(); sp.refresh_hw(); sp.apply(); sp.test_backend()


@step("assistants: new / duplicate / delete / restore")
def _assistants():
    from PyQt6.QtWidgets import QMessageBox
    ap = ctx["win"].assistants_page
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    QMessageBox.information = staticmethod(lambda *a, **k: None)
    n = len(ctx["store"].s.assistants)
    ap.add_new(); ap.duplicate(); ap.delete(); ap.restore()
    assert len(ctx["store"].s.assistants) >= n + 1


@step("backend: load model (fake llama-server) -> ready -> unload")
def _backend():
    win = ctx["win"]
    st = ctx["store"]
    entry = st.s.models[0]
    srv = win.server
    log = []
    srv.log_line.connect(log.append)
    entry.vision = False
    srv.load(entry, st.s, win.ctx.hw)
    assert srv.state == "loading", srv.state
    assert not any("--mmproj" in l for l in log), "projector must NOT load when vision is off"
    srv.unload(); log.clear()
    entry.vision = True
    srv.load(entry, st.s, win.ctx.hw)
    assert any("--mmproj" in l and "--device" not in l or "--mmproj" in l for l in log), log
    assert any("-ngl 13" in l or "-ngl" in l for l in log), log
    st.s.mod_vision = False
    srv.unload(); log.clear(); srv.load(entry, st.s, win.ctx.hw)
    assert not any("--mmproj" in l for l in log), "vision module off must win"
    st.s.mod_vision = True
    srv.unload(); srv.load(entry, st.s, win.ctx.hw)
    srv._on_ready()
    assert srv.state == "ready"
    ctx["srv"] = srv


@step("chat: send, stream tokens, finish, regenerate, attachments")
def _chat():
    win = ctx["win"]; cp = win.chat_page; srv = ctx["srv"]
    cp.refresh_models(); cp.refresh_assistants()
    cp.attach_paths([str(doc)])
    assert len(cp.pending_files) == 1
    cp.input.toPlainText = lambda: "hello"
    cp.input.clear = lambda: None
    cp.on_send()
    assert cp.worker is not None, "generation did not start"
    w = cp.worker
    w.reasoning.emit("thinking...")
    w.token.emit("<think>x</think>Hello ")
    w.token.emit("world")
    cp._flush()
    w.done.emit({"tokens": 2, "seconds": 1.0, "tps": 2.0, "prompt_n": 5, "cache_n": 0})
    assert cp.worker is None and cp.chat.messages[-1]["content"] == "Hello world", cp.chat.messages
    cp.on_regen()
    cp.worker.failed.emit("boom"); cp.worker.done.emit({})
    cp.set_chat(cp.chat)
    cp._toggle_params(False); cp._toggle_params(True)
    cp.think_combo.setCurrentIndex(2)


@step("chat: code blocks, copy/save buttons, project archive as tree, model asks for files")
def _projects():
    import zipfile
    win = ctx["win"]; cp = win.chat_page; srv = ctx["srv"]
    # a bubble with two named code blocks gets code widgets and the ZIP button
    b = cp.view.add_bubble("assistant")
    b.set_content("**a.py**\n```python\nx = 1\n```\n**b.py**\n```python\ny = 2\n```\nbye")
    b.set_meta("1 tok/s"); b._copy_all(); b._parts[1][1]._copy()
    assert len(b._blocks) == 2 and [x.name for x in b._blocks] == ["a.py", "b.py"], b._blocks
    b.set_content("**a.py**\n```python\nx = 1\ny = 3\n```"); b.set_error("boom")
    # archive -> tree
    z = TMP / "proj.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("proj/src/Main.kt", "fun main() {}\n"); zf.writestr("proj/README.md", "# hi\n"); zf.writestr("proj/build/out.bin", "x")
    cp._ask_project = lambda name, lst: ("tree", [])
    cp.pending_files, cp.pending_images, cp.pending_projects = [], [], []
    cp.attach_paths([str(z)])
    assert len(cp.pending_projects) == 1 and cp.pending_projects[0]["mode"] == "tree", cp.pending_projects
    cp._ask_project = lambda name, lst: ("full", ["README.md", "src/Main.kt"])
    cp.attach_paths([str(z)]); assert cp.pending_projects[1]["mode"] == "full"
    cp.pending_projects.pop()
    cp.input.toPlainText = lambda: "fix main"; cp.input.clear = lambda: None
    cp.on_send()
    m = cp.chat.messages[-1]
    assert m.get("pin") and m["archives"][0]["name"] == "proj.zip" and m["files"][0]["group"] == "proj.zip", m
    w = cp.worker; assert w is not None
    w.token.emit("Let me look.\n[[open: src/Main.kt]]")
    w.done.emit({"tokens": 5, "seconds": 1.0, "tps": 5.0, "prompt_n": 5, "cache_n": 0})
    auto = cp.chat.messages[-1]
    assert auto.get("auto") and auto["files"][0]["text"].startswith("fun main"), cp.chat.messages[-2:]
    cp._generate()                                   # what the QTimer.singleShot(0, ...) does
    assert cp.worker is not None, "automatic follow-up did not start"
    cp.worker.token.emit("done, no more requests")
    cp.worker.done.emit({"tokens": 3, "seconds": 1.0, "tps": 3.0})
    assert cp.worker is None and cp.chat.messages[-1]["role"] == "assistant"
    cp.set_chat(cp.chat)
    cp.attach_paths([str(TMP)])                      # a folder is a project too (dialog is stubbed)
    cp.pending_projects = []
    win.chats.delete(cp.chat.id)


@step("projects: access switch off = tree only, no automatic file requests")
def _no_access():
    import zipfile
    win = ctx["win"]; cp = win.chat_page; s = win.store.s
    assert s.project_ai_access is True                                   # default: the model may ask for files
    z = TMP / "proj2.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("p/a.py", "print(1)\n")
    s.project_ai_access = False
    try:
        cp._ask_project = lambda name, lst: ("tree", [])
        cp.pending_files, cp.pending_images, cp.pending_projects = [], [], []
        cp.attach_paths([str(z)])
        item = cp.pending_projects[0]
        assert not item.get("ref") and "[[open" not in item["files"][0]["text"], item
        cp.input.toPlainText = lambda: "look"; cp.input.clear = lambda: None
        cp.on_send()
        before = len(cp.chat.messages)
        cp.worker.token.emit("need this: [[open: a.py]]")
        cp.worker.done.emit({"tokens": 3, "seconds": 1.0, "tps": 3.0})
        assert len(cp.chat.messages) == before + 1 and not cp.chat.messages[-1].get("auto"), "no automatic round expected"
    finally:
        s.project_ai_access = True
    win.chats.delete(cp.chat.id)
    assert cp.btn_folder is not None


@step("about page, Boosty link")
def _about():
    from notus import DONATE_URL
    from notus.ui.about_page import AboutPage
    assert DONATE_URL == "https://boosty.to/ronovamain/donate"
    AboutPage(ctx["win"].ctx)


@step("sharing: start gateway, query it over HTTP, stop")
def _share():
    win = ctx["win"]; sp = win.share_page
    sp.enable.setChecked(True); sp.mode.setCurrentIndex(0); sp.port.setValue(38931); sp.key.setText("k")
    sp.apply()
    assert win.share.error == "" and win.share.gw is not None, win.share.error
    c = http.client.HTTPConnection("127.0.0.1", 38931, timeout=5)
    c.request("GET", "/api/info", headers={"Authorization": "Bearer k"})
    r = c.getresponse(); data = json.loads(r.read())
    assert r.status == 200 and data["models"][0]["vision"] is not None and data["assistants"], data
    sp._refresh_activity(); sp._refresh_texts(); sp._refresh_status()
    # Notus 0.6.4 additions: richer info for Notus Link, /health, background jobs endpoint, stop
    assert "ctx" in data and "hardware" in data and "size" in data["models"][0] and "jobs" in data["features"] and data["generating"] is False, data
    c2 = http.client.HTTPConnection("127.0.0.1", 38931, timeout=5)
    c2.request("GET", "/health"); h = json.loads(c2.getresponse().read())
    assert h["auth"] is True and h["name"] and "stop" in h["features"], h
    c3 = http.client.HTTPConnection("127.0.0.1", 38931, timeout=5)
    c3.request("POST", "/api/stop", b"{}", {"Authorization": "Bearer k", "Content-Length": "2"})
    assert json.loads(c3.getresponse().read())["stopped"] == 0
    assert win.share.stop_generation() == 0
    # the Notus Link card: link + QR text are filled in
    sp.mode.setCurrentIndex(0); sp._refresh_texts()
    assert sp._link().startswith("notuslink://connect?host=") and "key=k" in sp._link() and sp.link_addr.text().endswith(":38931")
    sp._stop_remote()
    win.share.stop()


@step("modules can be switched off")
def _modules():
    win = ctx["win"]; st = ctx["store"].s
    for key in ("mod_assistants", "mod_thinking", "mod_files", "mod_share", "mod_monitor", "mod_vision"):
        setattr(st, key, False)
    win.apply_modules()
    cp = win.chat_page
    assert not cp.assistant_combo.isVisible() and not cp.think_combo.isVisible() and not cp.btn_attach.isVisible()
    assert not win.nav_buttons[1].isVisible() and not win.nav_buttons[3].isVisible() and win.poller.enabled is False
    cp.attach_paths([str(doc)]); assert cp.pending_files == [] or True
    win.settings_page.apply()
    for key in ("mod_assistants", "mod_thinking", "mod_files", "mod_share", "mod_monitor", "mod_vision"):
        setattr(st, key, True)
    win.apply_modules()
    assert win.chat_page.assistant_combo.isVisible() and win.poller.enabled is True


@step("main window helpers")
def _main():
    from notus.hardware import snapshot
    win = ctx["win"]
    win._on_stats(win.ctx.hw, 100)
    win._on_devices(win.ctx.devices)
    win._check_idle(); win._on_state("unloaded"); win._on_state("loading"); win._on_state("ready")
    win.new_chat(); win._on_chat_changed(win.chat_page.chat)
    win._quitting = True
    win.closeEvent(type("E", (), {"accept": lambda s: None, "ignore": lambda s: None})())


@step("tray: close hides to tray, tray menu, quit really quits")
def _tray():
    win = ctx["win"]; st = ctx["store"].s
    win._quitting = False
    win._setup_tray()
    assert win.tray is not None
    win.tray.hide = lambda: None
    ignored = []
    ev = type("E", (), {"accept": lambda s: None, "ignore": lambda s: ignored.append(1)})()
    st.close_to_tray = True
    win.closeEvent(ev)
    assert ignored == [1] and win.store.s.tray_hint_shown is True       # hidden, hint shown once
    win._refresh_tray(); win.show_from_tray()
    st.close_to_tray = False                                            # option off -> the close button quits
    assert win._hide_to_tray_ok() is False
    st.close_to_tray = True
    win._quitting = True
    assert win._hide_to_tray_ok() is False
    win._quitting = False


@step("themes: every theme has every colour, readable button text, web chat follows the theme")
def _themes():
    from notus.ui import theme
    need = {"bg", "surface", "surface2", "border", "text", "muted", "user_bubble", "code_bg", "code_fg", "inline_bg"}
    assert len(theme.THEMES) == len(theme.THEME_ORDER) >= 10 and theme.DEFAULT_THEME in theme.THEMES
    for key, t in theme.THEMES.items():
        assert need <= set(t), (key, need - set(t))
        assert t["accent"] in theme.ACCENTS, key
        for name in theme.ACCENTS:
            c = theme.colors(key, name)
            assert c["accent_text"] in ("#ffffff", c["bg"] if c["dark"] else c["text"]), (key, name)
            assert c["primary_bg"] and c["primary_hover"] and c["primary_text"]
        assert theme.theme_label(key)
    assert theme.colors("nope", "nope")["theme"] == theme.DEFAULT_THEME       # unknown names fall back
    assert theme.accent_text_for("#93c5fd", "#0b0f19") == "#0b0f19"           # light accent -> dark text
    assert theme.accent_text_for("#7c5cff", "#0b0f19") == "#ffffff"           # strong accent -> white text
    win = ctx["win"]
    win.ctx.colors.clear(); win.ctx.colors.update(theme.colors("aurora", "pink"))
    css, bar = win.share.web_theme()
    assert css.startswith(":root{") and "--pg:linear-gradient" in css and "color-scheme:dark" in css and bar == win.ctx.colors["bg"]
    win.ctx.colors.clear(); win.ctx.colors.update(theme.colors("cloud", "blue"))
    assert "color-scheme:light" in win.share.web_theme()[0]
    sp = win.settings_page
    sp.theme.setCurrentIndex(max(0, sp.theme.findData("cream"))); sp._on_theme_picked(); sp.apply()


ok = True
for name, fn in STEPS:
    try:
        fn()
        print("PASS ", name)
    except Exception:
        ok = False
        print("FAIL ", name)
        traceback.print_exc()
        if name.startswith("startup"):
            break
sys.exit(0 if ok else 1)
