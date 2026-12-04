"""Colour tokens, palette and Qt style sheet."""
from __future__ import annotations

from string import Template

from PyQt6.QtGui import QColor, QPalette

from ..i18n import tr

ACCENTS = {
    "violet": "#7c5cff", "cyan": "#1fb6d4", "green": "#2fbf71", "orange": "#ff8a3d", "pink": "#ff5c9d",
    "coral": "#e8664d", "sky": "#93c5fd", "blue": "#4f8cff", "teal": "#1fbfae", "amber": "#f5a524", "rose": "#ff5c7a",
}

# Every theme: surface colours + `dark` flag + the accent it looks best with (picked automatically in Settings,
# you can still change the accent afterwards). Optional keys: `grad` (3 colours, used for primary buttons) and
# `primary_text`.
THEMES = {
    # --- dark ---
    "notus": dict(dark=True, accent="sky", bg="#0b0f19", surface="#111726", surface2="#171e36", border="#273153", text="#e6ecf7",
                  muted="#8b97b3", user_bubble="#1b2544", code_bg="#080b13", code_fg="#d6e0f5", inline_bg="#1a2240"),
    "graphite": dict(dark=True, accent="sky", bg="#121316", surface="#181a1e", surface2="#202328", border="#30343b", text="#e8e9ec",
                     muted="#8d929c", user_bubble="#262a31", code_bg="#0e0f12", code_fg="#d9dce2", inline_bg="#25282e"),
    "ash": dict(dark=True, accent="coral", bg="#1a1918", surface="#222120", surface2="#2b2a28", border="#3b3936", text="#ece8e4",
                muted="#9b958d", user_bubble="#302e2b", code_bg="#141312", code_fg="#e3ded8", inline_bg="#2e2c29"),
    "amoled": dict(dark=True, accent="sky", bg="#000000", surface="#07080b", surface2="#101217", border="#20242c", text="#eceef2",
                   muted="#8a909c", user_bubble="#14171e", code_bg="#000000", code_fg="#d9dde6", inline_bg="#14171e"),
    "ocean": dict(dark=True, accent="blue", bg="#0a1420", surface="#0f1c2c", surface2="#152739", border="#223f5a", text="#e3eefa",
                  muted="#7f9bb8", user_bubble="#173049", code_bg="#07101a", code_fg="#d6e6f7", inline_bg="#14283c"),
    "forest": dict(dark=True, accent="green", bg="#0b1410", surface="#101c16", surface2="#16261f", border="#24402e", text="#e4f2ea",
                   muted="#85a595", user_bubble="#193225", code_bg="#070f0b", code_fg="#d6eadd", inline_bg="#162f23"),
    "rose": dict(dark=True, accent="rose", bg="#190f13", surface="#21141a", surface2="#2b1a21", border="#462b35", text="#f8e8ee",
                 muted="#b58d9c", user_bubble="#34202a", code_bg="#11090c", code_fg="#f0dce3", inline_bg="#321e27"),
    "aurora": dict(dark=True, accent="pink", grad=("#ff7ac0", "#a98bff", "#59c8ff"), primary_text="#1b1230",
                   bg="#120e1f", surface="#191428", surface2="#221b36", border="#382e56", text="#efeaff",
                   muted="#a59cc4", user_bubble="#2b2246", code_bg="#0d0918", code_fg="#e6e0fa", inline_bg="#292043"),
    "dark": dict(dark=True, accent="violet", bg="#0d0f15", surface="#141720", surface2="#1b1f2b", border="#2a3040", text="#e7eaf3",
                 muted="#8b94aa", user_bubble="#252a3d", code_bg="#0a0c11", code_fg="#d7dcec", inline_bg="#232838"),
    # --- light ---
    "cloud": dict(dark=False, accent="blue", bg="#eef3fb", surface="#ffffff", surface2="#e6edf8", border="#d1dbed", text="#0f1730",
                  muted="#5f6c8a", user_bubble="#dbe6fa", code_bg="#e9eff9", code_fg="#0f1730", inline_bg="#e0e8f6"),
    "cream": dict(dark=False, accent="coral", bg="#f8f0dc", surface="#fffaf0", surface2="#f1e7cf", border="#e3d6b6", text="#2b2418",
                  muted="#7d705a", user_bubble="#f0e3c2", code_bg="#f3ead3", code_fg="#2b2418", inline_bg="#eee2c3"),
    "light": dict(dark=False, accent="violet", bg="#f3f4f8", surface="#ffffff", surface2="#eceff6", border="#d9deea", text="#1b2030",
                  muted="#667089", user_bubble="#e4e8f6", code_bg="#eef0f7", code_fg="#1b2030", inline_bg="#e6e9f3"),
}
THEME_ORDER = list(THEMES)      # order of the selector in Settings (dark ones first, then light)
DEFAULT_THEME = "notus"


def theme_label(key: str) -> str:
    return {"notus": tr("Notus (navy)"), "graphite": tr("Graphite"), "ash": tr("Ash"), "amoled": tr("AMOLED black"),
            "ocean": tr("Ocean"), "forest": tr("Forest"), "rose": tr("Rose"), "aurora": tr("Aurora (gradient)"),
            "dark": tr("Violet night"), "cloud": tr("Cloud (light)"), "cream": tr("Cream (light)"),
            "light": tr("Light")}.get(key, key.capitalize())


def accent_label(key: str) -> str:
    return {"violet": tr("Violet"), "cyan": tr("Cyan"), "green": tr("Green"), "orange": tr("Orange"), "pink": tr("Pink"),
            "coral": tr("Coral"), "sky": tr("Sky blue"), "blue": tr("Blue"), "teal": tr("Teal"), "amber": tr("Amber"),
            "rose": tr("Raspberry")}.get(key, key.capitalize())


def _luminance(hex_colour: str) -> float:
    def lin(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_colour[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def accent_text_for(accent_hex: str, dark_ink: str) -> str:
    """White text on strong colours, dark text on light ones (sky blue, amber, teal) so buttons stay readable."""
    return dark_ink if _luminance(accent_hex) > 0.40 else "#ffffff"


def colors(theme: str, accent: str) -> dict:
    if theme not in THEMES:
        theme = DEFAULT_THEME
    t = dict(THEMES[theme])
    grad, primary_text = t.pop("grad", None), t.pop("primary_text", None)
    c = t
    c["theme"] = theme
    c["grad"] = list(grad) if grad else []
    c["accent"] = ACCENTS.get(accent, ACCENTS[THEMES[theme]["accent"]])
    c["accent_hover"] = QColor(c["accent"]).lighter(115).name()
    c["accent_text"] = accent_text_for(c["accent"], c["bg"] if c["dark"] else c["text"])
    c["danger"], c["ok"], c["warn"] = "#e5484d", "#2fbf71", "#f5a524"
    if grad:
        c["primary_bg"] = "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 %s, stop:0.5 %s, stop:1 %s)" % grad
        c["primary_hover"] = "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 %s, stop:0.5 %s, stop:1 %s)" % tuple(
            QColor(g).lighter(110).name() for g in grad)
        c["primary_text"] = primary_text or c["accent_text"]
    else:
        c["primary_bg"], c["primary_hover"], c["primary_text"] = c["accent"], c["accent_hover"], c["accent_text"]
    return c


QSS = Template("""
QWidget { color: $text; font-size: ${fs}pt; }
QMainWindow, QDialog, #Root, #Page, QStackedWidget, QScrollArea, #ScrollInner { background: $bg; }
QScrollArea { border: none; }
#Sidebar, #Topbar, #InputBar, #ParamsPanel { background: $surface; }
#Sidebar { border-right: 1px solid $border; }
#ParamsPanel { border-left: 1px solid $border; }
#Topbar { border-bottom: 1px solid $border; }
#InputBar { border-top: 1px solid $border; }
#Card { background: $surface; border: 1px solid $border; border-radius: 12px; }
QLabel { background: transparent; }
QLabel#Muted { color: $muted; font-size: ${fs_small}pt; }
QLabel#Title { font-size: ${fs_big}pt; font-weight: 700; }
QLabel#H2 { font-size: ${fs_h2}pt; font-weight: 700; }
QLabel#Brand { font-size: ${fs_big}pt; font-weight: 800; }
QFrame#UserBubble { background: $user_bubble; border-radius: 14px; }
QFrame#BotBubble { background: $surface; border: 1px solid $border; border-radius: 14px; }
QPushButton { background: $surface2; border: 1px solid $border; border-radius: 8px; padding: 7px 14px; }
QPushButton:hover { border-color: $accent; }
QPushButton:pressed { background: $border; }
QPushButton:disabled { color: $muted; border-color: $border; }
QPushButton#Primary { background: $primary_bg; color: $primary_text; border: none; font-weight: 600; }
QPushButton#Primary:hover { background: $primary_hover; }
QPushButton#Primary:disabled { background: $border; color: $muted; }
QPushButton#Danger { color: $danger; }
QPushButton#Nav { text-align: left; padding: 9px 14px; border: none; background: transparent; }
QPushButton#Nav:hover { background: $surface2; }
QPushButton#Nav:checked { background: $surface2; color: $accent; font-weight: 600; }
QPushButton#Chip { padding: 4px 10px; border-radius: 12px; }
QFrame#CodeBlock { background: $code_bg; border: 1px solid $border; border-radius: 10px; }
QFrame#CodeHead { background: $surface2; border: none; border-bottom: 1px solid $border; border-top-left-radius: 9px; border-top-right-radius: 9px; }
QFrame#CodeBlock QLabel { background: transparent; }
QPushButton#CodeBtn { background: transparent; border: none; color: $muted; padding: 3px 9px; border-radius: 6px; font-size: ${fs_small}pt; }
QPushButton#CodeBtn:hover { background: $border; color: $text; }
QPushButton:checked { border-color: $accent; }
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: $surface2; border: 1px solid $border; border-radius: 8px; padding: 5px 8px;
    selection-background-color: $accent; selection-color: $accent_text; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: $accent; }
QComboBox QAbstractItemView { background: $surface2; border: 1px solid $border; selection-background-color: $accent; outline: 0; }
QListWidget { background: transparent; border: none; outline: 0; }
QListWidget::item { padding: 8px 10px; border-radius: 8px; }
QListWidget::item:hover { background: $surface2; }
QListWidget::item:selected { background: $surface2; color: $accent; }
QScrollBar:vertical { width: 10px; background: transparent; margin: 2px; }
QScrollBar::handle:vertical { background: $border; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { height: 10px; background: transparent; margin: 2px; }
QScrollBar::handle:horizontal { background: $border; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QSlider::groove:horizontal { height: 4px; background: $border; border-radius: 2px; }
QSlider::sub-page:horizontal { background: $accent; border-radius: 2px; }
QSlider::handle:horizontal { background: $accent; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
QSlider::handle:horizontal:disabled { background: $border; }
QCheckBox { spacing: 8px; background: transparent; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid $border; background: $surface2; }
QCheckBox::indicator:checked { background: $accent; border-color: $accent; }
QToolTip { background: $surface2; color: $text; border: 1px solid $border; padding: 4px; }
QStatusBar { background: $surface; border-top: 1px solid $border; }
QStatusBar QLabel { color: $muted; font-size: ${fs_small}pt; padding: 0 8px; }
QMenu { background: $surface2; border: 1px solid $border; padding: 4px; }
QMenu::item { padding: 6px 18px; border-radius: 6px; }
QMenu::item:selected { background: $accent; color: $accent_text; }
""")


def apply(app, theme: str, accent: str, font_size: int) -> dict:
    c = colors(theme, accent)
    app.setStyle("Fusion")
    pal = QPalette()
    for role, key in (
        (QPalette.ColorRole.Window, "bg"), (QPalette.ColorRole.WindowText, "text"),
        (QPalette.ColorRole.Base, "surface2"), (QPalette.ColorRole.AlternateBase, "surface"),
        (QPalette.ColorRole.Text, "text"), (QPalette.ColorRole.Button, "surface2"),
        (QPalette.ColorRole.ButtonText, "text"), (QPalette.ColorRole.Highlight, "accent"),
        (QPalette.ColorRole.HighlightedText, "accent_text"), (QPalette.ColorRole.ToolTipBase, "surface2"),
        (QPalette.ColorRole.ToolTipText, "text"), (QPalette.ColorRole.PlaceholderText, "muted"),
        (QPalette.ColorRole.Link, "accent"),
    ):
        pal.setColor(role, QColor(c[key]))
    app.setPalette(pal)
    fs = max(8, min(16, int(font_size)))
    app.setStyleSheet(QSS.substitute(c, fs=fs, fs_small=max(7, fs - 1), fs_h2=fs + 2, fs_big=fs + 6))
    return c
