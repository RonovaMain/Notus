"""Reusable widgets: chat bubbles, chat view, slider+spin, memory bar."""
from __future__ import annotations

import base64
import html

from PyQt6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (QApplication, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QMenu,
                             QLayout, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QVBoxLayout, QWidget)

from .. import codefiles, markdown_lite
from ..i18n import tr


class SliderSpin(QWidget):
    """A slider and a spin box kept in sync; works for ints and floats."""
    valueChanged = pyqtSignal(float)

    def __init__(self, minimum: float, maximum: float, step: float = 1.0, decimals: int = 0, parent=None) -> None:
        super().__init__(parent)
        self._scale = 10 ** decimals
        self._step = step
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.spin = QDoubleSpinBox()
        self.spin.setDecimals(decimals)
        self.spin.setSingleStep(step)
        self.spin.setFixedWidth(92)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.spin)
        self.set_range(minimum, maximum)
        self.slider.valueChanged.connect(self._from_slider)
        self.spin.valueChanged.connect(self._from_spin)

    def set_range(self, mn: float, mx: float) -> None:
        for w in (self.slider, self.spin):
            w.blockSignals(True)
        self.spin.setRange(mn, mx)
        self.slider.setRange(int(round(mn * self._scale)), int(round(mx * self._scale)))
        self.slider.setSingleStep(max(1, int(round(self._step * self._scale))))
        self.slider.setPageStep(max(1, int(round((mx - mn) * self._scale / 10))))
        for w in (self.slider, self.spin):
            w.blockSignals(False)

    def _from_slider(self, v: int) -> None:
        val = v / self._scale
        self.spin.blockSignals(True)
        self.spin.setValue(val)
        self.spin.blockSignals(False)
        self.valueChanged.emit(val)

    def _from_spin(self, val: float) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(val * self._scale)))
        self.slider.blockSignals(False)
        self.valueChanged.emit(val)

    def value(self) -> float:
        return self.spin.value()

    def set_value(self, v: float) -> None:
        for w in (self.slider, self.spin):
            w.blockSignals(True)
        self.spin.setValue(v)
        self.slider.setValue(int(round(self.spin.value() * self._scale)))
        for w in (self.slider, self.spin):
            w.blockSignals(False)


def flash(btn: QPushButton, text: str, back: str) -> None:
    """Show a short confirmation on a button ('Copied ✓') and restore its label afterwards."""
    btn.setText(text)

    def restore() -> None:
        try:
            btn.setText(back)
        except RuntimeError:                      # the bubble was deleted in the meantime
            pass

    QTimer.singleShot(1500, restore)


class CodeBlock(QFrame):
    """A fenced code block: header with the language / file name and 'Save' + 'Copy' buttons at the top right."""

    def __init__(self, colors: dict, parent=None) -> None:
        super().__init__(parent)
        self.c = colors
        self.lang, self.code, self.name = "", "", ""
        self.setObjectName("CodeBlock")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QFrame()
        head.setObjectName("CodeHead")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(12, 2, 6, 2)
        hl.setSpacing(2)
        self.lbl = QLabel()
        self.lbl.setObjectName("Muted")
        self.btn_save = QPushButton(tr("Save"))
        self.btn_copy = QPushButton(tr("Copy"))
        self.btn_save.setToolTip(tr("Save this code as a file"))
        self.btn_copy.setToolTip(tr("Copy the code"))
        for b in (self.btn_save, self.btn_copy):
            b.setObjectName("CodeBtn")
            b.setFlat(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save.clicked.connect(self._save)
        self.btn_copy.clicked.connect(self._copy)
        hl.addWidget(self.lbl)
        hl.addStretch(1)
        hl.addWidget(self.btn_save)
        hl.addWidget(self.btn_copy)
        self.body = QLabel()
        self.body.setTextFormat(Qt.TextFormat.RichText)
        self.body.setWordWrap(True)
        self.body.setContentsMargins(12, 8, 12, 10)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(head)
        lay.addWidget(self.body)

    def set_code(self, lang: str, code: str, name: str = "") -> None:
        label = (lang or "code") + (("  ·  " + name) if name else "")
        if label != self.lbl.text():
            self.lbl.setText(label)
        if code != self.code:
            self.code = code
            self.body.setText(markdown_lite.render_code(code, self.c))
        self.lang, self.name = lang, name

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.code)
        flash(self.btn_copy, tr("Copied ✓"), tr("Copy"))

    def _save(self) -> None:
        suggested = codefiles.suggest_filename(codefiles.Block(self.lang, self.code, self.name))
        path, _ = QFileDialog.getSaveFileName(self, tr("Save this code as a file"), suggested, tr("All files") + " (*)")
        if not path:
            return
        try:
            codefiles.write_text(path, self.code)
            flash(self.btn_save, tr("Saved ✓"), tr("Save"))
        except OSError as e:
            QMessageBox.warning(self, tr("Save"), str(e))


class Bubble(QFrame):
    def __init__(self, role: str, colors: dict) -> None:
        super().__init__()
        self.role, self.c = role, colors
        self._raw = ""
        self._think_open = False
        self._think_text = ""
        self._streaming = False
        self._blocks: list = []
        self._parts: list = []                 # [(item, widget)] - the paragraphs and code blocks currently shown
        self.setObjectName("UserBubble" if role == "user" else "BotBubble")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(6)
        self.attach = QWidget()
        self.attach_lay = QHBoxLayout(self.attach)
        self.attach_lay.setContentsMargins(0, 0, 0, 0)
        self.attach_lay.setSpacing(8)
        self.attach.hide()
        self.think_btn = QPushButton()
        self.think_btn.setObjectName("Chip")
        self.think_btn.setFlat(True)
        self.think_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.think_btn.clicked.connect(self._toggle_think)
        self.think_btn.hide()
        self.think = self._make_label()
        self.think.hide()
        self.parts_lay = QVBoxLayout()
        self.parts_lay.setContentsMargins(0, 0, 0, 0)
        self.parts_lay.setSpacing(6)
        # footer under the whole answer: statistics on the left, "Save as ZIP" and "Copy" on the right
        self.foot = QWidget()
        fl = QHBoxLayout(self.foot)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(6)
        self.meta = QLabel()
        self.meta.setObjectName("Muted")
        self.btn_zip = QPushButton()
        self.btn_copy = QPushButton(tr("Copy"))
        self.btn_copy.setToolTip(tr("Copy the whole answer, including the code"))
        self.btn_zip.setToolTip(tr("Pack the code blocks that have file names into a ZIP archive"))
        for b in (self.btn_zip, self.btn_copy):
            b.setObjectName("CodeBtn")
            b.setFlat(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_zip.hide()
        self.btn_zip.clicked.connect(self._zip)
        self.btn_copy.clicked.connect(self._copy_all)
        fl.addWidget(self.meta, 1)
        fl.addWidget(self.btn_zip)
        fl.addWidget(self.btn_copy)
        self.foot.hide()
        lay.addWidget(self.attach)
        lay.addWidget(self.think_btn, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.think)
        lay.addLayout(self.parts_lay)
        lay.addWidget(self.foot)

    def _make_label(self) -> QLabel:
        lbl = QLabel()
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                    | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        lbl.setOpenExternalLinks(True)
        return lbl

    # ---- actions -------------------------------------------------------
    def _menu(self, pos) -> None:
        menu = QMenu(self)
        act = menu.addAction(tr("Copy message"))
        if menu.exec(self.mapToGlobal(pos)) is act:
            QApplication.clipboard().setText(self._raw)

    def _copy_all(self) -> None:
        QApplication.clipboard().setText(self._raw)
        flash(self.btn_copy, tr("Copied ✓"), tr("Copy"))

    def _zip(self) -> None:
        members = codefiles.zip_members(self._blocks)
        if not members:
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("Save as ZIP"), "notus-files.zip", "ZIP (*.zip)")
        if not path:
            return
        try:
            codefiles.pack_zip(members, path)
            flash(self.btn_zip, tr("Saved ✓"), self.btn_zip.text())
        except OSError as e:
            QMessageBox.warning(self, tr("Save as ZIP"), str(e))

    def _toggle_think(self) -> None:
        self._think_open = not self._think_open
        self._refresh_think()

    def _refresh_think(self) -> None:
        self.think_btn.setText(("▾ " if self._think_open else "▸ ") + tr("Thinking") + " (%d)" % len(self._think_text))
        self.think.setVisible(self._think_open)

    # ---- content -------------------------------------------------------
    def set_attachments(self, files, images) -> None:
        while self.attach_lay.count():
            w = self.attach_lay.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
        for u in images or []:
            pm = QPixmap()
            if pm.loadFromData(base64.b64decode(u.split(",", 1)[-1])):
                lbl = QLabel()
                lbl.setPixmap(pm.scaledToHeight(110, Qt.TransformationMode.SmoothTransformation))
                self.attach_lay.addWidget(lbl)
        groups: dict = {}                         # files that belong to one project archive share one chip
        chips: list = []
        for f in files or []:
            g = f.get("group")
            if g:
                if g not in groups:
                    groups[g] = [0]
                    chips.append(("\U0001F5C2 ", g, groups[g]))
                groups[g][0] += 1
            else:
                chips.append(("📎 ", f.get("name", "file"), None))
        for icon, name, cnt in chips:
            lbl = QLabel(icon + name + ((" · %d" % cnt[0]) if cnt and cnt[0] > 1 else ""))
            lbl.setStyleSheet("background:%s; border-radius:8px; padding:3px 8px;" % self.c["inline_bg"])
            self.attach_lay.addWidget(lbl)
        self.attach_lay.addStretch(1)
        self.attach.setVisible(bool(images or files))

    def _apply_parts(self, items: list) -> None:
        """Show items = [("text", markdown) | ("html", rich text) | ("code", lang, code, name)], touching only what changed."""
        keep = 0
        while (keep < min(len(items), len(self._parts))
               and (items[keep][0] == "code") == isinstance(self._parts[keep][1], CodeBlock)):
            keep += 1
        for _item, w in self._parts[keep:]:
            self.parts_lay.removeWidget(w)
            w.setParent(None)
            w.deleteLater()
        del self._parts[keep:]
        for i, item in enumerate(items):
            if i < len(self._parts):
                if self._parts[i][0] == item:
                    continue
                w = self._parts[i][1]
            else:
                w = CodeBlock(self.c) if item[0] == "code" else self._make_label()
                self.parts_lay.addWidget(w)
                self._parts.append(None)
            if item[0] == "code":
                w.set_code(item[1], item[2], item[3])
            elif item[0] == "text":
                w.setText(markdown_lite.render_text(item[1], self.c))
            else:
                w.setText(item[1])
            self._parts[i] = (item, w)

    def set_content(self, text: str, reasoning: str = "", show_reasoning: bool = True) -> None:
        self._raw = text
        if self.role == "user":
            self._apply_parts([("html", html.escape(text).replace("\n", "<br>"))] if text else [])
            return
        muted = self.c["muted"]
        items: list = []
        blocks: list = []
        if text:
            for seg in codefiles.split_segments(text):
                if seg.kind == "text":
                    items.append(("text", seg.text))
                else:
                    name = codefiles.guess_name(seg)
                    items.append(("code", seg.lang, seg.text, name))
                    blocks.append(codefiles.Block(seg.lang, seg.text, name))
        elif reasoning:
            items.append(("html", "<span style='color:%s'><i>%s</i></span>" % (muted, html.escape(tr("Thinking…")))))
        else:
            items.append(("html", "<span style='color:%s'>…</span>" % muted))
        self._apply_parts(items)
        self._blocks = blocks
        self._think_text = reasoning
        if reasoning and show_reasoning:
            self.think.setText("<span style='color:%s'><i>%s</i></span>" % (muted, html.escape(reasoning).replace("\n", "<br>")))
            self.think_btn.show()
            self._refresh_think()
        else:
            self.think_btn.hide()
            self.think.hide()
        self._refresh_footer()

    def set_error(self, text: str) -> None:
        self._raw = ""
        self._blocks = []
        self._apply_parts([("html", "<span style='color:%s'>%s</span>" % (self.c["danger"], html.escape(text).replace("\n", "<br>")))])
        self._refresh_footer()

    def set_meta(self, text: str) -> None:
        self.meta.setText(text)
        self._refresh_footer()

    def set_streaming(self, on: bool) -> None:
        """While an answer is being generated the footer (Copy ...)"""
        self._streaming = on
        self._refresh_footer()

    def _refresh_footer(self) -> None:
        if self.role == "user":
            return
        n = len(codefiles.zip_members(self._blocks))
        self.btn_zip.setVisible(n >= 2)
        if n >= 2:
            self.btn_zip.setText(tr("Save as ZIP") + " (%d)" % n)
        self.foot.setVisible(bool(self._raw) and not self._streaming)


class ChatView(QScrollArea):
    def __init__(self, colors: dict) -> None:
        super().__init__()
        self.c = colors
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inner = QWidget()
        self.inner.setObjectName("ScrollInner")
        self.col = QVBoxLayout(self.inner)
        self.col.setContentsMargins(24, 16, 24, 16)
        self.col.setSpacing(12)
        self.hint = QLabel()
        self.hint.setObjectName("Muted")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setWordWrap(True)
        self.col.addWidget(self.hint)
        self.col.addStretch(1)
        self.setWidget(self.inner)
        self.bubbles: list[Bubble] = []
        self._rows: list[QWidget] = []
        self._stick = True
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.verticalScrollBar().rangeChanged.connect(self._on_range)

    def set_hint(self, text: str) -> None:
        self.hint.setText(text)
        self.hint.setVisible(bool(text) and not self.bubbles)

    def _on_scroll(self, v: int) -> None:
        # follow the stream only while the view sits exactly at the bottom
        self._stick = v >= self.verticalScrollBar().maximum() - 2

    def wheelEvent(self, e) -> None:
        if e.angleDelta().y() > 0:          # the user scrolls up: stop following immediately
            self._stick = False
        super().wheelEvent(e)

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key.Key_Up, Qt.Key.Key_PageUp, Qt.Key.Key_Home):
            self._stick = False
        super().keyPressEvent(e)

    def _on_range(self, _mn: int, mx: int) -> None:
        if self._stick:
            self.verticalScrollBar().setValue(mx)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        w = max(320, int(self.viewport().width() * 0.88) - 48)
        for b in self.bubbles:
            b.setMaximumWidth(w)

    def add_bubble(self, role: str) -> Bubble:
        b = Bubble(role, self.c)
        b.setMaximumWidth(max(320, int(self.viewport().width() * 0.88) - 48))
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        if role == "user":
            h.addStretch(1)
            h.addWidget(b)
        else:
            h.addWidget(b)
            h.addStretch(1)
        self.col.insertWidget(self.col.count() - 1, row)
        self.bubbles.append(b)
        self._rows.append(row)
        self.hint.hide()
        self._stick = True
        return b

    def remove_last(self) -> None:
        if self._rows:
            row = self._rows.pop()
            self.bubbles.pop()
            row.setParent(None)
            row.deleteLater()

    def clear(self) -> None:
        while self._rows:
            self.remove_last()
        self.hint.setVisible(bool(self.hint.text()))


class MemoryBar(QWidget):
    """Horizontal stacked bar: [(label, megabytes, colour)] against a capacity."""

    def __init__(self, colors: dict, parent=None) -> None:
        super().__init__(parent)
        self.c = colors
        self.title, self.segs, self.capacity = "", [], 0.0
        self.setMinimumHeight(62)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_data(self, title: str, segs: list, capacity_mb: float) -> None:
        self.title, self.segs, self.capacity = title, segs, capacity_mb
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        used = sum(s[1] for s in self.segs)
        over = self.capacity > 0 and used > self.capacity
        p.setPen(QColor(self.c["text"]))
        p.drawText(QRectF(0, 0, w, 18), (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value, self.title)
        right = "%.1f / %.1f GB" % (used / 1024, self.capacity / 1024) if self.capacity else "%.1f GB" % (used / 1024)
        p.setPen(QColor(self.c["danger"] if over else self.c["muted"]))
        p.drawText(QRectF(0, 0, w, 18), (Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter).value, right)
        bar = QRectF(0, 24, w, 12)
        path = QPainterPath()
        path.addRoundedRect(bar, 6, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.c["border"]))
        p.drawPath(path)
        scale = max(self.capacity, used, 1.0)
        p.save()
        p.setClipPath(path)
        x = 0.0
        for _label, mb, color in self.segs:
            sw = w * mb / scale
            p.setBrush(QColor(color))
            p.drawRect(QRectF(x, bar.top(), sw, bar.height()))
            x += sw
        if over:
            cx = w * self.capacity / scale
            p.setBrush(QColor(self.c["danger"]))
            p.drawRect(QRectF(cx - 1, bar.top(), 2, bar.height()))
        p.restore()
        fm = QFontMetrics(self.font())
        x = 0
        for label, mb, color in self.segs:
            p.setBrush(QColor(color))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(x, 46, 9, 9))
            text = "%s %.1f GB" % (label, mb / 1024)
            p.setPen(QColor(self.c["muted"]))
            p.drawText(QRectF(x + 14, 42, w, 18), (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter).value, text)
            x += 14 + fm.horizontalAdvance(text) + 16


class FlowLayout(QLayout):
    """Lays widgets out left to right and wraps them onto the next line when the window is narrow (buttons never
    overlap or stick out). The standard Qt "flow layout" example."""

    def __init__(self, parent=None, margin: int = 0, hspacing: int = 8, vspacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list = []
        self._h, self._v = hspacing, vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect) -> None:
        super().setGeometry(rect)
        self._layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _layout(self, rect, test_only: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = area.x(), area.y(), 0
        for item in self._items:
            if item.isEmpty():                    # hidden widgets take no room
                continue
            hint = item.sizeHint()
            w = min(hint.width(), max(area.width(), 1))
            if x > area.x() and x + w > area.right() + 1:
                x = area.x()
                y += line_h + self._v
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), QSize(w, hint.height())))
            x += w + self._h
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


def scroll_page(page: QWidget) -> QScrollArea:
    """Wraps a page so that a small window gets scroll bars instead of clipped or overlapping controls."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setObjectName("PageScroll")
    area.setWidget(page)
    return area


def elide_flat(label: QLabel) -> None:
    """A label that may be squeezed: it can shrink below its text instead of forcing the window wider."""
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setMinimumWidth(0)
