"""Dialog shown when a project archive (or folder) is attached: give the model a file tree, or the whole archive as text."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPushButton, QRadioButton, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout)

from .. import projects
from ..i18n import tr

MAX_SHOWN = 8000          # rows in the tree (a QTreeWidget with more is sluggish)


class ProjectDialog(QDialog):
    def __init__(self, name: str, lst, budget_chars: int, n_ctx: int, colors: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Attach project"))
        self.resize(680, 620)
        self.lst, self.budget, self.c = lst, budget_chars, colors
        self._files: list = []                    # [(tree item, Entry)] - files that can be sent as text
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        hidden = (" " + tr("%d build / VCS files are hidden.") % lst.skipped) if lst.skipped else ""
        head = QLabel("<b>%s</b><br>%s%s" % (name, tr("%d files, %s.") % (len(lst.entries), projects.fmt_size(lst.size)), hidden))
        head.setTextFormat(Qt.TextFormat.RichText)
        head.setWordWrap(True)
        lay.addWidget(head)

        self.rb_tree = QRadioButton(tr("File tree — the model sees the structure and asks for the files it needs (best for big projects)"))
        self.rb_full = QRadioButton(tr("The whole archive as text — only for small projects that fit into the context"))
        for rb in (self.rb_tree, self.rb_full):
            lay.addWidget(rb)

        hint = QLabel(tr("Tick files below to send them right away. In tree mode the model can ask for more by itself."))
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        if n_ctx < 12000:
            tip = QLabel(tr("Tip: for code projects use a context of 16k tokens or more (Models → Context size)."))
            tip.setObjectName("Muted")
            tip.setWordWrap(True)
            lay.addWidget(tip)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("File"), tr("Size")])
        self.tree.setColumnWidth(0, 460)
        self.tree.setUniformRowHeights(True)
        self._fill_tree()
        lay.addWidget(self.tree, 1)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        ok = QPushButton(tr("Attach"))
        ok.setObjectName("Primary")
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)

        text_size = sum(e.size for _it, e in self._files)
        small = 0 < text_size <= budget_chars * 0.6
        self.rb_full.setChecked(small)
        self.rb_tree.setChecked(not small)
        if small:
            self._select_greedy()
        self.rb_full.toggled.connect(self._on_mode)
        self.tree.itemChanged.connect(self._on_item_changed)
        self._update_summary()

    # ---- tree ----------------------------------------------------------
    def _fill_tree(self) -> None:
        muted = QBrush(QColor(self.c["muted"]))
        self.tree.blockSignals(True)
        dirs: dict = {}
        for e in self.lst.entries[:MAX_SHOWN]:
            parts = e.path.split("/")
            parent = self.tree.invisibleRootItem()
            key = ""
            for d in parts[:-1]:
                key += d + "/"
                node = dirs.get(key)
                if node is None:
                    node = QTreeWidgetItem(parent)
                    node.setText(0, d)
                    node.setFlags(node.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    node.setCheckState(0, Qt.CheckState.Unchecked)
                    dirs[key] = node
                parent = node
            it = QTreeWidgetItem(parent)
            it.setText(0, parts[-1])
            it.setText(1, projects.fmt_size(e.size))
            it.setTextAlignment(1, Qt.AlignmentFlag.AlignRight)
            if projects.is_text_name(e.path):
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Unchecked)
                self._files.append((it, e))
            else:
                it.setForeground(0, muted)
                it.setForeground(1, muted)
        self.tree.blockSignals(False)
        self.tree.expandToDepth(0)

    def _set_children(self, item, state) -> None:
        for i in range(item.childCount()):
            ch = item.child(i)
            if ch.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                ch.setCheckState(0, state)
                if ch.childCount():
                    self._set_children(ch, state)

    def _update_parents(self, item) -> None:
        p = item.parent()
        while p is not None:
            states = [p.child(i).checkState(0) for i in range(p.childCount())
                      if p.child(i).flags() & Qt.ItemFlag.ItemIsUserCheckable]
            if states and all(s == Qt.CheckState.Checked for s in states):
                p.setCheckState(0, Qt.CheckState.Checked)
            elif states and all(s == Qt.CheckState.Unchecked for s in states):
                p.setCheckState(0, Qt.CheckState.Unchecked)
            else:
                p.setCheckState(0, Qt.CheckState.PartiallyChecked)
            p = p.parent()

    def _on_item_changed(self, item, _col) -> None:
        self.tree.blockSignals(True)
        if item.childCount() and item.checkState(0) != Qt.CheckState.PartiallyChecked:
            self._set_children(item, item.checkState(0))
        self._update_parents(item)
        self.tree.blockSignals(False)
        self._update_summary()

    def _set_all(self, state, only: set | None = None) -> None:
        self.tree.blockSignals(True)
        for it, e in self._files:
            it.setCheckState(0, state if (only is None or e.path in only) else Qt.CheckState.Unchecked)
            self._update_parents(it)
        self.tree.blockSignals(False)

    def _select_greedy(self) -> None:
        """Tick files in tree order until the context budget is used up."""
        chosen, used = set(), 0
        for _it, e in self._files:
            if used + e.size > self.budget:
                continue
            chosen.add(e.path)
            used += e.size
        self._set_all(Qt.CheckState.Checked, chosen)

    def _on_mode(self, _checked: bool = False) -> None:
        if self.rb_full.isChecked():
            self._select_greedy()
        else:
            self._set_all(Qt.CheckState.Unchecked)
        self._update_summary()

    # ---- result --------------------------------------------------------
    def mode(self) -> str:
        return "full" if self.rb_full.isChecked() else "tree"

    def selected_paths(self) -> list:
        return [e.path for it, e in self._files if it.checkState(0) == Qt.CheckState.Checked]

    def _update_summary(self) -> None:
        sel = [e for it, e in self._files if it.checkState(0) == Qt.CheckState.Checked]
        size = sum(e.size for e in sel)
        over = size > self.budget
        text = tr("Selected: %d files, %s (≈%d of ≈%d tokens that fit into the context)") % (
            len(sel), projects.fmt_size(size), size // 3, self.budget // 3)
        if over:
            text += " — " + tr("too much, the end will be cut off")
        self.summary.setText(text)
        self.summary.setStyleSheet("color:%s;" % (self.c["danger"] if over else self.c["muted"]))
