"""Диалог управления именованными ветками видео-очереди."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QStyle,
    QVBoxLayout,
)

from .. import theme
from ..media import VIDEO_ONLY_EXTS
from ..widgets import fmt_time, set_prop
from .queue_store import VideoQueueStore, _same_path


class _BranchItemDelegate(QStyledItemDelegate):
    """Карточка ветки: название, маркер активности и счётчик видео."""

    ROLE_ACTIVE = Qt.UserRole + 1
    ROLE_BADGE = Qt.UserRole + 2

    def sizeHint(self, option, index) -> QSize:
        return QSize(180, 40)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(2, 2, -2, -2)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        is_active = bool(index.data(self.ROLE_ACTIVE))

        if selected:
            painter.setBrush(QColor(theme.ELEVATED_HI))
            painter.setPen(QColor(theme.ACCENT) if is_active else QColor(255, 255, 255, 28))
        elif hovered:
            painter.setBrush(QColor(theme.ELEVATED))
            painter.setPen(Qt.NoPen)
        else:
            painter.setBrush(Qt.NoBrush)
            painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(rect, 8, 8)

        if is_active:
            dot_rect = QRect(rect.left() + 10, rect.center().y() - 4, 8, 8)
            painter.setBrush(QColor(theme.ACCENT))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(dot_rect)
            text_left = rect.left() + 24
        else:
            text_left = rect.left() + 10

        badge = str(index.data(self.ROLE_BADGE) or "")
        badge_w = 0
        if badge:
            bf = QFont(option.font)
            bf.setPointSize(max(8, bf.pointSize() - 1))
            painter.setFont(bf)
            fm = painter.fontMetrics()
            badge_w = fm.horizontalAdvance(badge) + 12
            badge_rect = QRect(rect.right() - badge_w - 8, rect.center().y() - 9, badge_w, 18)
            painter.setBrush(QColor(theme.ACCENT if is_active else "#2f2f35"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(badge_rect, 6, 6)
            painter.setPen(QColor("#ffffff" if is_active else theme.SECONDARY))
            painter.drawText(badge_rect, Qt.AlignCenter, badge)

        name = str(index.data(Qt.DisplayRole) or "")
        nf = QFont(option.font)
        nf.setBold(is_active or selected)
        painter.setFont(nf)
        painter.setPen(QColor(theme.TEXT))
        avail_w = max(20, rect.right() - text_left - (badge_w + 16 if badge else 10))
        elided = painter.fontMetrics().elidedText(name, Qt.ElideRight, avail_w)
        painter.drawText(
            QRect(text_left, rect.top(), avail_w, rect.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            elided,
        )
        painter.restore()


class _VideoItemDelegate(QStyledItemDelegate):
    """Строка видео: аккуратный индекс, имя файла, статус текущей серии и разделитель."""

    ROLE_INDEX = Qt.UserRole + 1
    ROLE_CURRENT = Qt.UserRole + 2
    ROLE_MISSING = Qt.UserRole + 3
    ROLE_BADGE = Qt.UserRole + 4

    def sizeHint(self, option, index) -> QSize:
        return QSize(240, 36)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(2, 1, -2, -2)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        is_current = bool(index.data(self.ROLE_CURRENT))
        is_missing = bool(index.data(self.ROLE_MISSING))
        num_str = str(index.data(self.ROLE_INDEX) or "")

        if selected:
            painter.setBrush(QColor(theme.ELEVATED_HI))
            painter.setPen(QColor(theme.ACCENT) if is_current else QColor(255, 255, 255, 24))
            painter.drawRoundedRect(rect, 7, 7)
        elif hovered:
            painter.setBrush(QColor(theme.ELEVATED))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 7, 7)
        elif is_current:
            painter.setBrush(QColor(110, 123, 242, 22))
            painter.setPen(QColor(110, 123, 242, 70))
            painter.drawRoundedRect(rect, 7, 7)

        # Номер или стрелка текущей позиции слева
        num_font = QFont(option.font)
        num_font.setPointSize(max(8, num_font.pointSize() - 1))
        painter.setFont(num_font)
        painter.setPen(QColor(theme.ACCENT_HI if is_current else theme.TERTIARY))
        num_rect = QRect(rect.left() + 8, rect.top(), 26, rect.height())
        painter.drawText(num_rect, Qt.AlignCenter, "▶" if is_current else num_str)

        # Метка состояния справа (Missing / Now / Resume · время)
        badge_text = str(index.data(self.ROLE_BADGE) or "")
        tag = "Missing" if is_missing else (badge_text or ("Resume" if is_current else ""))
        tag_w = 0
        if tag:
            tf = QFont(option.font)
            tf.setPointSize(max(8, tf.pointSize() - 1))
            painter.setFont(tf)
            tag_w = painter.fontMetrics().horizontalAdvance(tag) + 12
            tag_rect = QRect(rect.right() - tag_w - 8, rect.center().y() - 9, tag_w, 18)
            painter.setBrush(QColor("#3a2224" if is_missing else "#272b45"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(tag_rect, 5, 5)
            painter.setPen(QColor(theme.DANGER if is_missing else theme.ACCENT_HI))
            painter.drawText(tag_rect, Qt.AlignCenter, tag)

        # Имя файла
        nf = QFont(option.font)
        nf.setBold(is_current)
        painter.setFont(nf)
        painter.setPen(QColor(theme.TERTIARY if is_missing else theme.TEXT))
        text_left = rect.left() + 38
        avail_w = max(20, rect.right() - text_left - (tag_w + 16 if tag else 10))
        name = str(index.data(Qt.DisplayRole) or "")
        elided = painter.fontMetrics().elidedText(name, Qt.ElideRight, avail_w)
        painter.drawText(
            QRect(text_left, rect.top(), avail_w, rect.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            elided,
        )

        # Тонкий нижний разделитель
        painter.setPen(QColor(255, 255, 255, 10))
        painter.drawLine(rect.left() + 10, option.rect.bottom(), rect.right() - 10, option.rect.bottom())
        painter.restore()


class VideoQueueDialog(QDialog):
    """Окно управления ветками видео-очереди."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setWindowTitle("Video Queue")
        self.resize(740, 480)
        self.setMinimumSize(620, 400)
        self.host = parent
        self.settings = parent.settings
        self.store = getattr(parent, "queue_store", None) or VideoQueueStore(self.settings)

        self.selection: list[str] = []
        self.start_index: int = 0
        self.branch_index: int = 0
        self.branch_index_map: list[int] = []
        self.selected_branch_id: str | None = None
        self.left_queue: bool = False
        self.resume_without_reload: bool = False
        self.resume_position: float = 0.0
        self.active_items_modified: bool = False
        self._reorder_pending = False

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        card_css = (
            f"QFrame#QueueCard {{ background: {theme.SURFACE}; "
            f"border: 1px solid rgba(255, 255, 255, 20); border-radius: 12px; }}"
        )
        list_css = (
            "QListWidget#QueueList { background: transparent; border: none; outline: none; padding: 0px; }"
        )
        self.setStyleSheet(f"{card_css}\n{list_css}")

        # --- Верхняя статус-плашка ---
        status_card = QFrame(objectName="QueueCard")
        status_row = QHBoxLayout(status_card)
        status_row.setContentsMargins(14, 10, 12, 10)
        status_row.setSpacing(10)
        self._status_dot = QLabel()
        self._status_dot.setFixedSize(8, 8)
        self._status_lbl = QLabel()
        self._status_lbl.setStyleSheet(f"color: {theme.TEXT}; font-weight: 600;")
        self.leave_btn = QPushButton("Exit queue")
        set_prop(self.leave_btn, "danger", "true")
        self.leave_btn.clicked.connect(self._leave_queue)
        status_row.addWidget(self._status_dot)
        status_row.addWidget(self._status_lbl, 1)
        status_row.addWidget(self.leave_btn)
        root.addWidget(status_card)

        # --- Две карточки: Ветки | Видео в ветке ---
        body = QHBoxLayout()
        body.setSpacing(12)

        # Левая карточка: ветки
        left_card = QFrame(objectName="QueueCard")
        left_card.setFixedWidth(248)
        left = QVBoxLayout(left_card)
        left.setContentsMargins(12, 12, 12, 12)
        left.setSpacing(10)

        left_hdr = QHBoxLayout()
        left_hdr.setContentsMargins(4, 0, 0, 0)
        left_title = QLabel("Branches")
        left_title.setStyleSheet(f"color: {theme.TEXT}; font-weight: 600; font-size: 13px;")
        self.new_branch_btn = QPushButton("+ New")
        self.new_branch_btn.clicked.connect(self._new_branch)
        left_hdr.addWidget(left_title, 1)
        left_hdr.addWidget(self.new_branch_btn)
        left.addLayout(left_hdr)

        sep_l = QFrame()
        sep_l.setFixedHeight(1)
        sep_l.setStyleSheet("background: rgba(255, 255, 255, 16);")
        left.addWidget(sep_l)

        self.branch_list = QListWidget(objectName="QueueList")
        self.branch_list.setItemDelegate(_BranchItemDelegate(self.branch_list))
        self.branch_list.setMouseTracking(True)
        self.branch_list.currentRowChanged.connect(self._on_branch_selected)
        self.branch_list.itemDoubleClicked.connect(lambda _item: self._continue_branch())
        left.addWidget(self.branch_list, 1)

        left_foot = QHBoxLayout()
        left_foot.setSpacing(8)
        self.rename_branch_btn = QPushButton("Rename")
        self.del_branch_btn = QPushButton("Delete")
        set_prop(self.del_branch_btn, "danger", "true")
        self.rename_branch_btn.clicked.connect(self._rename_branch)
        self.del_branch_btn.clicked.connect(self._delete_branch)
        left_foot.addWidget(self.rename_branch_btn, 1)
        left_foot.addWidget(self.del_branch_btn, 1)
        left.addLayout(left_foot)
        body.addWidget(left_card)

        # Правая карточка: элементы выбранной ветки
        right_card = QFrame(objectName="QueueCard")
        right = QVBoxLayout(right_card)
        right.setContentsMargins(12, 12, 12, 12)
        right.setSpacing(10)

        right_hdr = QHBoxLayout()
        right_hdr.setContentsMargins(4, 0, 0, 0)
        right_hdr.setSpacing(8)
        self._items_title = QLabel("Videos")
        self._items_title.setStyleSheet(f"color: {theme.TEXT}; font-weight: 600; font-size: 13px;")
        self.add_current_btn = QPushButton("+ Add current")
        self.add_files_btn = QPushButton("Add videos…")
        self.add_current_btn.clicked.connect(self._add_current)
        self.add_files_btn.clicked.connect(self._add_files)
        right_hdr.addWidget(self._items_title, 1)
        right_hdr.addWidget(self.add_current_btn)
        right_hdr.addWidget(self.add_files_btn)
        right.addLayout(right_hdr)

        sep_r = QFrame()
        sep_r.setFixedHeight(1)
        sep_r.setStyleSheet("background: rgba(255, 255, 255, 16);")
        right.addWidget(sep_r)

        self.item_list = QListWidget(objectName="QueueList")
        self.item_list.setItemDelegate(_VideoItemDelegate(self.item_list))
        self.item_list.setMouseTracking(True)
        self.item_list.setDragDropMode(QAbstractItemView.InternalMove)
        self.item_list.setDefaultDropAction(Qt.MoveAction)
        self.item_list.model().rowsMoved.connect(self._schedule_reorder)
        self.item_list.itemDoubleClicked.connect(lambda _item: self._activate_row(self.item_list.currentRow()))
        self.item_list.currentRowChanged.connect(lambda _r: self._sync_controls())
        right.addWidget(self.item_list, 1)

        right_foot = QHBoxLayout()
        right_foot.setSpacing(8)
        self.remove_item_btn = QPushButton("Remove")
        set_prop(self.remove_item_btn, "danger", "true")
        self.continue_btn = QPushButton("Resume")
        set_prop(self.continue_btn, "primary", "true")
        self.remove_item_btn.clicked.connect(self._remove_item)
        self.continue_btn.clicked.connect(self._primary_action)
        right_foot.addWidget(self.remove_item_btn)
        right_foot.addStretch(1)
        right_foot.addWidget(self.continue_btn)
        right.addLayout(right_foot)

        body.addWidget(right_card, 1)
        root.addLayout(body, 1)

        QShortcut(QKeySequence(Qt.Key_Delete), self.item_list).activated.connect(self._remove_item)
        self._reload_branches(select_id=self.store.active_id())

    def _current_branch(self) -> dict | None:
        item = self.branch_list.currentItem()
        if item is None:
            return None
        return self.store.get_branch(item.data(Qt.UserRole))

    def _reload_branches(self, select_id: str | None = None) -> None:
        self.branch_list.blockSignals(True)
        self.branch_list.clear()
        active_id = self.store.active_id()
        target_row = 0
        for idx, b in enumerate(self.store.branches()):
            total = len(b["items"])
            cur = b["current_index"]
            badge = f"{cur + 1}/{total}" if total else "0"
            item = QListWidgetItem(b["name"])
            item.setData(Qt.UserRole, b["id"])
            item.setData(_BranchItemDelegate.ROLE_ACTIVE, b["id"] == active_id)
            item.setData(_BranchItemDelegate.ROLE_BADGE, badge)
            self.branch_list.addItem(item)
            if select_id and b["id"] == select_id:
                target_row = idx
        self.branch_list.blockSignals(False)
        if self.branch_list.count():
            self.branch_list.setCurrentRow(target_row)
        self._on_branch_selected(self.branch_list.currentRow())
        self._sync_status()

    def _sync_status(self) -> None:
        active = self.store.active_branch()
        if active is not None:
            total = len(active["items"])
            pos = active["current_index"] + 1 if total else 0
            self._status_dot.setStyleSheet(f"background: {theme.ACCENT}; border-radius: 4px;")
            self._status_lbl.setText(f"Active branch: {active['name']}  ({pos} of {total})")
            self.leave_btn.setEnabled(True)
        else:
            self._status_dot.setStyleSheet(f"background: {theme.TERTIARY}; border-radius: 4px;")
            self._status_lbl.setText("Standalone playback  ·  no active branch")
            self.leave_btn.setEnabled(False)

    def _row_is_playing(self, branch: dict | None, row: int) -> bool:
        if branch is None or branch["id"] != self.store.active_id():
            return False
        if bool(getattr(self.host, "idle", True)):
            return False
        host_cur = getattr(self.host, "current_path", None)
        if not host_cur or not (0 <= row < len(branch["items"])):
            return False
        return _same_path(branch["items"][row], host_cur)

    def _on_branch_selected(self, _row: int) -> None:
        self.item_list.clear()
        b = self._current_branch()
        if b is None:
            self._items_title.setText("No branch selected")
            self._sync_controls()
            return
        total = len(b["items"])
        self._items_title.setText(f"{b['name']}  ({total})")
        cur_idx = b["current_index"]
        resume_on = getattr(getattr(self.host, "cfg", None), "video_resume_playback", True)
        pos = float(b.get("position", 0.0) or 0.0) if resume_on else 0.0
        for i, path in enumerate(b["items"]):
            p = Path(path)
            item = QListWidgetItem(p.name)
            # Запрещаем дроп НА сам элемент — перетаскивание только между строками, чтобы элемент не терялся.
            item.setFlags((item.flags() | Qt.ItemIsDragEnabled) & ~Qt.ItemIsDropEnabled)
            item.setData(Qt.UserRole, path)
            item.setData(Qt.UserRole + 3, i)
            item.setData(_VideoItemDelegate.ROLE_INDEX, str(i + 1))
            item.setData(_VideoItemDelegate.ROLE_CURRENT, i == cur_idx)
            item.setData(_VideoItemDelegate.ROLE_MISSING, not p.is_file())
            badge = ""
            if self._row_is_playing(b, i):
                badge = f"Now · {fmt_time(pos)}" if pos > 0 else "Now"
            elif i == cur_idx:
                badge = f"Resume · {fmt_time(pos)}" if pos > 0 else "Resume"
            item.setData(_VideoItemDelegate.ROLE_BADGE, badge)
            item.setToolTip(path)
            self.item_list.addItem(item)
        if self.item_list.count():
            self.item_list.setCurrentRow(max(0, min(cur_idx, self.item_list.count() - 1)))
        self._sync_controls()

    def _sync_controls(self) -> None:
        b = self._current_branch()
        has_branch = b is not None
        cur_path = getattr(self.host, "current_path", None)
        can_add_cur = bool(cur_path) and Path(cur_path).is_file()
        row = self.item_list.currentRow()
        has_items = has_branch and len(b["items"]) > 0
        self.rename_branch_btn.setEnabled(has_branch)
        self.del_branch_btn.setEnabled(has_branch)
        self.add_files_btn.setEnabled(True)
        self.add_current_btn.setEnabled(can_add_cur)
        self.remove_item_btn.setEnabled(has_branch and row >= 0)
        self.continue_btn.setEnabled(has_items)
        if not has_items:
            self.continue_btn.setText("Resume")
            return
        if self._row_is_playing(b, row):
            self.continue_btn.setText("Back to video")
            return
        if 0 <= row < len(b["items"]) and row != b["current_index"]:
            self.continue_btn.setText(f"Play #{row + 1}")
            return
        idx = b["current_index"] + 1
        resume_on = getattr(getattr(self.host, "cfg", None), "video_resume_playback", True)
        pos = float(b.get("position", 0.0) or 0.0) if resume_on else 0.0
        if pos > 0:
            self.continue_btn.setText(f"Resume #{idx} · {fmt_time(pos)}" if len(b["items"]) > 1 else f"Resume · {fmt_time(pos)}")
        else:
            self.continue_btn.setText(f"Resume #{idx}" if len(b["items"]) > 1 else "Play")

    def _new_branch(self) -> None:
        name, ok = QInputDialog.getText(self, "New branch", "Branch name (e.g. series or collection):")
        if not ok or not name.strip():
            return
        b = self.store.create_branch(name.strip())
        self._reload_branches(select_id=b["id"])

    def _rename_branch(self) -> None:
        b = self._current_branch()
        if b is None:
            return
        name, ok = QInputDialog.getText(self, "Rename branch", "Branch name:", text=b["name"])
        if not ok or not name.strip():
            return
        self.store.rename_branch(b["id"], name.strip())
        self._reload_branches(select_id=b["id"])

    def _delete_branch(self) -> None:
        b = self._current_branch()
        if b is None:
            return
        self.store.delete_branch(b["id"])
        self._reload_branches()

    def _ensure_branch(self) -> dict | None:
        b = self._current_branch()
        if b is not None:
            return b
        branches = self.store.branches()
        if branches:
            return branches[0]
        b = self.store.create_branch("Watch Later")
        self._reload_branches(select_id=b["id"])
        return self.store.get_branch(b["id"])

    def _add_current(self) -> None:
        cur = getattr(self.host, "current_path", None)
        if not cur or not Path(cur).is_file():
            return
        b = self._ensure_branch()
        if b is None:
            return
        self.store.add_items(b["id"], [cur])
        if b["id"] == self.store.active_id():
            self.active_items_modified = True
        self._reload_branches(select_id=b["id"])
        self.item_list.setCurrentRow(self.item_list.count() - 1)

    def _add_files(self) -> None:
        filters = " ".join(f"*.{ext}" for ext in sorted(VIDEO_ONLY_EXTS))
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Add videos to branch",
            str(self.settings.value("last_dir", "")),
            f"Videos ({filters})",
        )
        if not paths:
            return
        b = self._ensure_branch()
        if b is None:
            return
        self.store.add_items(b["id"], paths)
        if b["id"] == self.store.active_id():
            self.active_items_modified = True
        self._reload_branches(select_id=b["id"])

    def _schedule_reorder(self, *_args) -> None:
        if self._reorder_pending:
            return
        self._reorder_pending = True
        QTimer.singleShot(0, self._commit_reorder)

    def _commit_reorder(self) -> None:
        self._reorder_pending = False
        b = self._current_branch()
        if b is None or self.item_list.count() != len(b["items"]):
            return
        old_cur_idx = b["current_index"]
        old_cur_path = b["items"][old_cur_idx] if 0 <= old_cur_idx < len(b["items"]) else None
        new_paths = []
        new_indices = {}
        new_idx = None
        for i in range(self.item_list.count()):
            it = self.item_list.item(i)
            new_paths.append(it.data(Qt.UserRole))
            old_row = it.data(Qt.UserRole + 3)
            new_indices[old_row] = i
            if old_row == old_cur_idx:
                new_idx = i
        if new_idx is None:
            new_idx = new_paths.index(old_cur_path) if old_cur_path and old_cur_path in new_paths else 0
        self.store.set_items(b["id"], new_paths, current_index=new_idx)
        if b["id"] == self.store.active_id():
            self.active_items_modified = True
        if hasattr(self.host, "remap_queue_branch"):
            self.host.remap_queue_branch(b["id"], new_indices)
        self._reload_branches(select_id=b["id"])

    def _remove_item(self) -> None:
        b = self._current_branch()
        row = self.item_list.currentRow()
        if b is None or row < 0:
            return
        items = list(b["items"])
        items.pop(row)
        cur = b["current_index"]
        if row < cur:
            cur -= 1
        elif cur >= len(items):
            cur = max(0, len(items) - 1)
        self.store.set_items(b["id"], items, current_index=cur)
        if b["id"] == self.store.active_id():
            self.active_items_modified = True
        if hasattr(self.host, "remap_queue_branch"):
            new_indices = {i: i - int(i > row) for i in range(len(items) + 1) if i != row}
            self.host.remap_queue_branch(b["id"], new_indices)
        self._reload_branches(select_id=b["id"])

    def _leave_queue(self) -> None:
        if self.store.leave_active():
            self.left_queue = True
            if hasattr(self.host, "leave_video_queue"):
                self.host.leave_video_queue()
            self._reload_branches(select_id=(self._current_branch() or {}).get("id"))

    def _start_branch(self, start_index: int, *, use_saved_pos: bool = False) -> None:
        b = self._current_branch()
        if b is None or not b["items"]:
            return
        available = [(i, p) for i, p in enumerate(b["items"]) if Path(p).is_file()]
        if not available:
            QMessageBox.information(self, "Video Queue", "No available video files in this branch.")
            return
        target_idx = max(0, min(start_index, len(b["items"]) - 1))
        resolved_idx = 0
        branch_idx = available[0][0]
        for pos, (orig_idx, _p) in enumerate(available):
            if orig_idx == target_idx:
                resolved_idx = pos
                branch_idx = orig_idx
                break
        self.selected_branch_id = b["id"]
        self.selection = [p for _, p in available]
        self.branch_index_map = [orig_idx for orig_idx, _ in available]
        self.start_index = resolved_idx
        self.branch_index = branch_idx
        if self._row_is_playing(b, target_idx):
            self.resume_without_reload = True
            self.resume_position = 0.0
        else:
            self.resume_without_reload = False
            resume_on = getattr(getattr(self.host, "cfg", None), "video_resume_playback", True)
            self.resume_position = (
                float(b.get("position", 0.0) or 0.0)
                if (resume_on and use_saved_pos and target_idx == b["current_index"])
                else 0.0
            )
        self.accept()

    def _activate_row(self, row: int) -> None:
        b = self._current_branch()
        if b is None or row < 0 or row >= len(b["items"]):
            return
        self._start_branch(row, use_saved_pos=(row == b["current_index"]))

    def _primary_action(self) -> None:
        row = self.item_list.currentRow()
        if row >= 0:
            self._activate_row(row)
        else:
            self._continue_branch()

    def _continue_branch(self) -> None:
        b = self._current_branch()
        if b is None:
            return
        self._start_branch(b["current_index"], use_saved_pos=True)

    def _play_selected(self) -> None:
        self._activate_row(self.item_list.currentRow())
