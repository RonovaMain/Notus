"""Main window: sidebar (chats + navigation), pages and status bar."""
from __future__ import annotations

import time
from collections import deque

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QGuiApplication, QIcon, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (QApplication, QButtonGroup, QFileDialog, QFrame, QInputDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow,
                             QMenu, QPushButton, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__, paths
from ..backend import ServerManager
from ..chats import ChatStore, export_markdown
from ..context import AppContext
from ..hardware import detect_hardware
from ..i18n import tr
from . import adaptive
from .widgets import elide_flat, scroll_page
from ..monitor import DeviceProbe, StatsPoller
from ..assistants import ensure_seeded
from ..share import ShareController
from .about_page import AboutPage
from .assistants_page import AssistantsPage
from .chat_page import ChatPage
from .dialogs import LogDialog
from .models_page import ModelsPage
from .settings_page import SettingsPage
from .share_page import SharePage

PAGE_CHAT, PAGE_ASSISTANTS, PAGE_MODELS, PAGE_SHARE, PAGE_SETTINGS, PAGE_ABOUT = range(6)


def _screen_area() -> tuple:
    """x, y, width, height of the usable screen (taskbar excluded); a safe default if Qt cannot tell."""
    try:
        g = QGuiApplication.primaryScreen().availableGeometry()
        vals = (g.x(), g.y(), g.width(), g.height())
        if all(isinstance(v, int) for v in vals) and vals[2] > 0 and vals[3] > 0:
            return vals
    except Exception:
        pass
    return 0, 0, 1366, 768


class MainWindow(QMainWindow):
    def __init__(self, store, colors: dict) -> None:
        super().__init__()
        self.store = store
        self.setWindowTitle(APP_NAME)
        ax, ay, aw, ah = _screen_area()                 # start no bigger than the screen; shrinkable down to a small window
        self.setMinimumSize(*adaptive.min_size(aw, ah))
        w, h = adaptive.fit_window(aw, ah)
        self.resize(w, h)
        self.move(ax + (aw - w) // 2, ay + (ah - h) // 2)
        self._sidebar_mode = ""
        self.setAcceptDrops(True)
        self._quitting = False                  # True = the next close really quits (not "hide to tray")
        self.tray: QSystemTrayIcon | None = None
        hw = detect_hardware()
        self.server = ServerManager(self)
        self.chats = ChatStore()
        self.ctx = AppContext(store, self.server, self.chats, hw, colors)
        self.log = deque(maxlen=4000)
        self.log_dialog: LogDialog | None = None
        self._chat_list = self.chats.list_all()
        ensure_seeded(store)
        self.share = ShareController(self.ctx, self)
        self._build()
        self.server.log_line.connect(self._on_log)
        self.server.failed.connect(self._on_failed)
        self.server.state_changed.connect(self._on_state)
        self.share.status_changed.connect(self._refresh_tray)
        store.models_changed.connect(self.chat_page.refresh_models)
        self.poller = StatsPoller(hw, self)
        self.poller.updated.connect(self._on_stats)
        self.poller.start()
        self._probe = None
        self.refresh_devices()
        self.idle_timer = QTimer(self)
        self.idle_timer.timeout.connect(self._check_idle)
        self.idle_timer.start(30000)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.new_chat)
        self.apply_modules()
        self._setup_tray()
        if self._chat_list:
            self._open_chat(self._chat_list[0].id)
        else:
            self.new_chat()

    # ---- construction --------------------------------------------------
    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(250)
        self.side = side
        sl = QVBoxLayout(side)
        self.side_layout = sl
        sl.setContentsMargins(14, 16, 14, 12)
        sl.setSpacing(8)
        brand = QHBoxLayout()
        logo = QLabel()
        pm = QPixmap(str(paths.asset("icon.png")))
        if not pm.isNull():
            logo.setPixmap(pm.scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        name = QLabel("NOTUS")
        name.setObjectName("Brand")
        self.brand_name = name
        brand.addWidget(logo)
        brand.addWidget(name)
        brand.addStretch(1)
        sl.addLayout(brand)
        sl.addSpacing(6)
        self.btn_new = QPushButton("+  " + tr("New chat"))
        self.btn_new.setObjectName("Primary")
        self.btn_new.clicked.connect(self.new_chat)
        sl.addWidget(self.btn_new)
        self.chat_list = QListWidget()
        self.chat_list.currentItemChanged.connect(self._on_chat_item)
        self.chat_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.chat_list.customContextMenuRequested.connect(self._chat_menu)
        sl.addWidget(self.chat_list, 1)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = []
        self._nav_full = (tr("Chat"), tr("Assistants"), tr("Models"), tr("Remote & API"), tr("Settings"), tr("About"))
        self._nav_icons = ("💬", "🧩", "📦", "🌐", "⚙", "ℹ")
        for i, text in enumerate(self._nav_full):
            b = QPushButton(text)
            b.setObjectName("Nav")
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, idx=i: self.show_page(idx))
            self.nav_group.addButton(b)
            self.nav_buttons.append(b)
            sl.addWidget(b)
        ver = QLabel("v%s" % __version__)
        ver.setObjectName("Muted")
        self.ver_lbl = ver
        sl.addWidget(ver)
        h.addWidget(side)

        self.stack = QStackedWidget()
        self.chat_page = ChatPage(self.ctx)
        self.models_page = ModelsPage(self.ctx)
        self.settings_page = SettingsPage(self.ctx)
        self.about_page = AboutPage(self.ctx)
        self.assistants_page = AssistantsPage(self.ctx)
        self.share_page = SharePage(self.ctx, self.share)
        self.stack.addWidget(self.chat_page)
        # the other pages scroll instead of clipping or overlapping their controls when the window is small
        for p in (self.assistants_page, self.models_page, self.share_page, self.settings_page, self.about_page):
            self.stack.addWidget(scroll_page(p))
        h.addWidget(self.stack, 1)
        self.chat_page.chat_changed.connect(self._on_chat_changed)
        self.chat_page.open_models.connect(lambda: self.show_page(PAGE_MODELS))
        self.assistants_page.assistants_changed.connect(self.chat_page.refresh_assistants)
        self.store.models_changed.connect(self.share_page.refresh_models)
        self.chat_page.show_log.connect(self.open_log)
        self.models_page.load_requested.connect(self._load_from_models)
        self.settings_page.theme_changed.connect(self._on_theme)
        self.settings_page.devices_requested.connect(self.refresh_devices)
        self.settings_page.modules_changed.connect(self.apply_modules)

        self.lbl_state = QLabel("")
        self.lbl_ram = QLabel("")
        self.lbl_gpu = QLabel("")
        self.lbl_be = QLabel("")
        elide_flat(self.lbl_state)
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        sb.addWidget(self.lbl_state)
        for w in (self.lbl_be, self.lbl_ram, self.lbl_gpu):
            sb.addPermanentWidget(w)
        self.show_page(0)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._adapt()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._adapt()

    def _adapt(self) -> None:
        """Folds the sidebar and the status bar to what fits the current window width."""
        if not hasattr(self, "nav_buttons"):
            return
        w = self.width()
        mode = adaptive.sidebar_mode(w)
        if mode != self._sidebar_mode:
            self._sidebar_mode = mode
            compact = mode == "compact"
            self.side.setFixedWidth(adaptive.SIDEBAR_WIDTH[mode])
            self.side_layout.setContentsMargins(*((6, 16, 6, 12) if compact else (14, 16, 14, 12)))
            self.brand_name.setVisible(not compact)
            self.chat_list.setVisible(not compact)
            self.ver_lbl.setVisible(not compact)
            self.btn_new.setText("+" if compact else "+  " + tr("New chat"))
            self.btn_new.setToolTip(tr("New chat") if compact else "")
            for b, full, icon in zip(self.nav_buttons, self._nav_full, self._nav_icons):
                b.setText(icon if compact else full)
                b.setToolTip(full if compact else "")
                b.setStyleSheet("text-align: center; padding: 9px 0;" if compact else "")
        self.lbl_be.setVisible(w >= 900)
        self.lbl_gpu.setVisible(w >= 820)
        self.lbl_ram.setVisible(w >= 700)

    def show_page(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        self.nav_buttons[idx].setChecked(True)
        if idx == PAGE_MODELS:
            self.models_page.on_show()
        elif idx == PAGE_SETTINGS:
            self.settings_page.refresh_hw()
        elif idx == PAGE_ASSISTANTS:
            self.assistants_page.refresh_list()

    # ---- chats ---------------------------------------------------------
    def _refresh_chat_list(self, select_id: str | None = None) -> None:
        self.chat_list.blockSignals(True)
        self.chat_list.clear()
        for c in self._chat_list:
            it = QListWidgetItem(c.title or tr("New chat"))
            it.setData(Qt.ItemDataRole.UserRole, c.id)
            self.chat_list.addItem(it)
            if c.id == select_id:
                self.chat_list.setCurrentItem(it)
        self.chat_list.blockSignals(False)

    def new_chat(self) -> None:
        cur = self.chat_page.chat
        if cur is not None and not cur.messages:
            self.show_page(0)
            return
        c = self.chats.new(tr("New chat"))
        self._chat_list.insert(0, c)
        self._refresh_chat_list(c.id)
        self.chat_page.set_chat(c)
        self.show_page(0)

    def _open_chat(self, chat_id: str) -> None:
        for c in self._chat_list:
            if c.id == chat_id:
                self._refresh_chat_list(chat_id)
                self.chat_page.set_chat(c)
                self.show_page(0)
                return

    def _on_chat_item(self, item, _prev) -> None:
        if item is not None:
            self._open_chat(item.data(Qt.ItemDataRole.UserRole))

    def _on_chat_changed(self, chat) -> None:
        if chat in self._chat_list:
            self._chat_list.remove(chat)
        self._chat_list.insert(0, chat)
        self._refresh_chat_list(chat.id)

    def _chat_menu(self, pos) -> None:
        item = self.chat_list.itemAt(pos)
        if item is None:
            return
        menu = QMenu(self)
        act_ren = menu.addAction(tr("Rename…"))
        act_exp = menu.addAction(tr("Export as Markdown…"))
        act = menu.addAction(tr("Delete chat"))
        chosen = menu.exec(self.chat_list.mapToGlobal(pos))
        cid = item.data(Qt.ItemDataRole.UserRole)
        chat = next((c for c in self._chat_list if c.id == cid), None)
        if chosen is act_ren and chat is not None:
            title, ok = QInputDialog.getText(self, tr("Rename…"), tr("Chat title"), text=chat.title)
            if ok and title.strip():
                chat.title = title.strip()[:80]
                self.chats.save(chat)
                self._refresh_chat_list(self.chat_page.chat.id if self.chat_page.chat else None)
        elif chosen is act_exp and chat is not None:
            path, _ = QFileDialog.getSaveFileName(self, tr("Export as Markdown…"), (chat.title or "chat") + ".md", "Markdown (*.md)")
            if path:
                export_markdown(chat, path, tr("You"), "Notus")
        elif chosen is act:
            was_current = self.chat_page.chat is not None and self.chat_page.chat.id == cid
            self.chats.delete(cid)
            self._chat_list = [c for c in self._chat_list if c.id != cid]
            self._refresh_chat_list()
            if was_current:
                self.chat_page.chat = None
                if self._chat_list:
                    self._open_chat(self._chat_list[0].id)
                else:
                    self.new_chat()

    # ---- backend events ------------------------------------------------
    def _load_from_models(self, model_id: str) -> None:
        e = self.store.get_model(model_id)
        if e:
            self.show_page(PAGE_CHAT)
            self.chat_page.refresh_models()
            self.server.load(e, self.store.s, self.ctx.hw)

    def _on_log(self, line: str) -> None:
        self.log.append(line)
        if self.log_dialog is not None:
            self.log_dialog.append(line)

    def open_log(self) -> None:
        if self.log_dialog is None:
            self.log_dialog = LogDialog(list(self.log), self)
            self.log_dialog.finished.connect(lambda _=0: setattr(self, "log_dialog", None))
        self.log_dialog.show()
        self.log_dialog.raise_()

    def _on_failed(self, message: str) -> None:
        self.lbl_state.setText(message.splitlines()[0] if message else "")

    def _on_state(self, state: str) -> None:
        self.poller.pid = self.server.pid if state != "unloaded" else 0
        if state == "unloaded":
            self.refresh_devices()          # free VRAM changed after unloading
        e = self.server.entry
        self.lbl_state.setText({"unloaded": tr("Model unloaded — memory is free"),
                                "loading": tr("Loading {name}…").format(name=e.name if e else ""),
                                "ready": tr("{name} is ready").format(name=e.name if e else "")}[state])
        self._refresh_tray()

    def _on_stats(self, hw, rss_mb: int) -> None:
        self.ctx.hw = hw
        self.lbl_ram.setText("RAM %.1f / %.1f GB" % ((hw.ram_total_mb - hw.ram_free_mb) / 1024, hw.ram_total_mb / 1024))
        if hw.gpus:
            g = hw.gpus[0]
            self.lbl_gpu.setText("VRAM %.1f / %.1f GB" % (g.used_mb / 1024, g.total_mb / 1024))
        else:
            self.lbl_gpu.setText("")
        self.lbl_be.setText((tr("Backend") + " %.1f GB" % (rss_mb / 1024)) if rss_mb else "")

    def apply_modules(self) -> None:
        s = self.store.s
        self.nav_buttons[PAGE_ASSISTANTS].setVisible(s.mod_assistants)
        self.nav_buttons[PAGE_SHARE].setVisible(s.mod_share)
        self.poller.enabled = s.mod_monitor
        if not s.mod_monitor:
            self.lbl_ram.setText("")
            self.lbl_gpu.setText("")
            self.lbl_be.setText("")
        self.chat_page.apply_modules()
        if (self.stack.currentIndex() == PAGE_ASSISTANTS and not s.mod_assistants) or \
                (self.stack.currentIndex() == PAGE_SHARE and not s.mod_share):
            self.show_page(PAGE_CHAT)
        self.share.apply()
        self._refresh_tray()

    def refresh_devices(self) -> None:
        if self._probe is not None and self._probe.isRunning():
            return
        self._probe = DeviceProbe(self.store.s.backend_dir, self)
        self._probe.found.connect(self._on_devices)
        self._probe.start()

    def _on_devices(self, devices: list) -> None:
        self.ctx.devices = devices
        self.settings_page.populate_devices()
        self.settings_page.refresh_hw()
        if self.stack.currentIndex() == PAGE_MODELS:
            self.models_page.on_show()

    def _check_idle(self) -> None:
        minutes = self.store.s.auto_unload_minutes
        cp = self.chat_page
        last = max(cp.last_activity, self.share.api_activity)
        if minutes > 0 and self.server.state == "ready" and cp.worker is None and time.time() - last > minutes * 60:
            self.server.unload()

    def _on_theme(self, colors: dict) -> None:
        self.ctx.colors = colors
        self.chat_page.view.c = colors

    # ---- drag & drop ---------------------------------------------------
    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        models = [f for f in files if f.lower().endswith(".gguf")]
        if models:                              # .gguf = new models, everything else = attachments for the chat
            self.show_page(PAGE_MODELS)
            self.models_page.add_paths(models)
        elif files:
            self.show_page(PAGE_CHAT)
            self.chat_page.attach_paths(files)

    # ---- system tray ---------------------------------------------------
    def _setup_tray(self) -> None:
        """Tray icon with «Open» / «Quit». Without a tray (some Linux desktops) the close button just quits."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        QApplication.setQuitOnLastWindowClosed(False)       # hiding the window to the tray must not end the program
        icon = QIcon(str(paths.asset("icon.png")))
        tray = QSystemTrayIcon(icon, self)
        menu = QMenu(self)
        self.act_open = menu.addAction(tr("Open Notus"))
        self.act_open.triggered.connect(self.show_from_tray)
        menu.addSeparator()
        self.act_tray_model = menu.addAction("")
        self.act_tray_model.setEnabled(False)
        self.act_tray_share = menu.addAction("")
        self.act_tray_share.setEnabled(False)
        menu.addSeparator()
        self.act_quit = menu.addAction(tr("Quit Notus"))
        self.act_quit.triggered.connect(self.quit_app)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        self._tray_menu = menu                              # keep a reference
        self.tray = tray
        try:                                                # Windows log-off / shutdown must not be blocked by "hide to tray"
            QApplication.instance().commitDataRequest.connect(lambda *_: setattr(self, "_quitting", True))
        except Exception:
            pass
        self._refresh_tray()

    def _refresh_tray(self) -> None:
        if self.tray is None:
            return
        self.tray.setVisible(bool(self.store.s.close_to_tray))
        srv, e = self.server, self.server.entry
        if srv.state == "ready" and e is not None:
            model = tr("Model: {name}").format(name=e.name)
        elif srv.state == "loading":
            model = tr("Loading {name}…").format(name=e.name if e else "")
        else:
            model = tr("No model loaded")
        gw = self.share.gw
        share = tr("Web chat / API: port {port}").format(port=self.store.s.share_port) if gw is not None else tr("Web chat / API: off")
        self.act_tray_model.setText(model)
        self.act_tray_share.setText(share)
        self.tray.setToolTip("%s\n%s\n%s" % (APP_NAME, model, share))

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_from_tray()

    def show_from_tray(self) -> None:
        """Bring the window back (also used when a second copy of Notus is started)."""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _hide_to_tray_ok(self) -> bool:
        return (not self._quitting) and self.tray is not None and bool(self.store.s.close_to_tray)

    def quit_app(self) -> None:
        """Really quit: stop the server and the model, save everything."""
        self._quitting = True
        self.close()
        QApplication.quit()

    # ---- shutdown ------------------------------------------------------
    def closeEvent(self, e) -> None:
        if self._hide_to_tray_ok():
            e.ignore()
            self.hide()
            if not self.store.s.tray_hint_shown:
                self.store.s.tray_hint_shown = True
                self.store.save_later()
                self.tray.showMessage(APP_NAME, tr("Notus keeps running in the system tray: the web chat and API stay available. "
                                                   "Click the tray icon to open the window, or choose «Quit Notus» in its menu."),
                                      QSystemTrayIcon.MessageIcon.Information, 7000)
            return
        self.poller.stop()
        self.share.stop()
        if self._probe is not None:
            self._probe.wait(5000)
        self.chat_page.shutdown()
        self.server.unload()
        self.poller.wait(3000)
        if self.tray is not None:
            self.tray.hide()
        self.store.save()
        super().closeEvent(e)
        QApplication.quit()
