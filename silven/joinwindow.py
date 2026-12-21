"""Окно «Join clips»: список кусков для склейки и её параметры.

Куски добавляются из плеера (со всеми правками) или целыми файлами и фото. Порядок —
перетаскиванием. Список сохраняется на диск при каждом изменении и переживает
перезапуск программы. Сохраняет склейку главное окно (там ffmpeg, папка клипов
и параметры сохранения), сюда — только ход работы."""
from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path
from threading import Event, Thread

from PySide6.QtCore import QSize, Qt, Signal, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import join
from .images import read_image
from .media import AUDIO_EXTS, PHOTO_EXTS, VIDEO_ONLY_EXTS, is_photo
from .settings import data_dir
from .settings_ui import Card, _combo
from .widgets import ElidedLabel, fmt_time

THUMB = QSize(96, 54)


def join_file() -> Path:
    return data_dir() / "join.json"


def describe(p: join.JoinPiece) -> str:
    """Что в куске: «00:20 – 00:24 · 1 cut · speed · crop»."""
    if p.kind == "photo":
        return f"Photo · {p.size[0]} × {p.size[1]}"
    parts = []
    if p.is_whole():
        parts.append("whole file")
    else:
        parts.append(f"{fmt_time(p.start)} – {fmt_time(p.end)}")
    if p.cuts:
        parts.append(f"{len(p.cuts)} cut" + ("s" if len(p.cuts) > 1 else ""))
    if p.slows:
        parts.append("speed")
    if p.crop:
        parts.append("crop")
    if p.rotate or p.hflip:
        parts.append("rotated")
    if p.audio_index is None:
        parts.append("no audio")
    elif p.audio_count > 1:
        parts.append({"mix": "tracks mixed", "all": "all tracks"}.get(
            p.audio_mode, f"audio track {(p.audio_index or 0) + 1}"))
    return " · ".join(parts)


class PieceRow(QWidget):
    remove = Signal(str)
    edit = Signal(str)
    seconds = Signal(str, float)

    def __init__(self, piece: join.JoinPiece, number: int, parent=None):
        super().__init__(parent)
        self.piece = piece
        self.setObjectName("JoinRow")
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 6, 8, 6)
        h.setSpacing(10)
        self.number = QLabel(str(number), objectName="RowHint")
        self.number.setFixedWidth(18)
        self.thumb = QLabel()
        self.thumb.setFixedSize(THUMB)
        self.thumb.setObjectName("JoinThumb")
        self.thumb.setAlignment(Qt.AlignCenter)
        text = QVBoxLayout()
        text.setSpacing(1)
        self.name = ElidedLabel(Path(piece.path).name)  # длинное имя — с многоточием
        self.name.setObjectName("RowLabel")
        self.name.setToolTip(piece.path)
        self.info = ElidedLabel()
        self.info.setObjectName("RowHint")
        text.addWidget(self.name)
        text.addWidget(self.info)
        h.addWidget(self.number)
        h.addWidget(self.thumb)
        h.addLayout(text, 1)
        if piece.kind == "photo":
            self.secs = QDoubleSpinBox(minimum=0.5, maximum=600, decimals=1, singleStep=0.5,
                                       suffix=" s", value=piece.seconds)
            self.secs.setFixedWidth(80)
            self.secs.setToolTip("How long the photo is shown")
            self.secs.valueChanged.connect(lambda v: self.seconds.emit(piece.id, v))
            h.addWidget(self.secs)
        else:
            self.length = QLabel(objectName="RowLabel")
            self.length.setObjectName("JoinLength")
            h.addWidget(self.length)
            ed = QPushButton("Edit")
            ed.setCursor(Qt.PointingHandCursor)
            ed.setToolTip("Open this piece in the player with its edits; then press "
                          "“Update join piece” in the edit panel")
            ed.clicked.connect(lambda: self.edit.emit(piece.id))
            h.addWidget(ed)
        rm = QToolButton(text="✕", objectName="JoinRemove")
        rm.setCursor(Qt.PointingHandCursor)
        rm.setToolTip("Remove from the join")
        rm.clicked.connect(lambda: self.remove.emit(piece.id))
        h.addWidget(rm)
        self.refresh()

    def refresh(self):
        p = self.piece
        if p.missing():
            self.info.setText("File not found — moved or deleted")
            self.info.setProperty("bad", "true")
        else:
            self.info.setText(describe(p))
            self.info.setProperty("bad", "false")
        self.info.style().unpolish(self.info)
        self.info.style().polish(self.info)
        if p.kind == "video":
            self.length.setText(fmt_time(p.out_duration()) if not p.missing() else "")

    def set_image(self, img: QImage):
        if img is None or img.isNull():
            return
        pm = QPixmap.fromImage(img).scaled(THUMB, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.thumb.setPixmap(pm)


class JoinWindow(QWidget):
    """pieces / opts — модель; главное окно (win) добавляет куски и сохраняет склейку."""

    pieces_changed = Signal()
    piece_removed = Signal(str)
    pieces_cleared = Signal()
    edit_piece_requested = Signal(str)

    def __init__(self, win, parent=None):
        super().__init__(parent or win, Qt.Window)
        self.win = win
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("Join clips")
        self.resize(640, 640)
        self.setAcceptDrops(True)
        path = join_file()
        self._join_mtime_ns = join.saved_version(path)
        self.pieces, self.opts = join.load(path)
        self._import_queue = []
        self._photo_thumbs = {}
        self._import_gen = 0
        self._import_future = None
        self._import_done = None
        self._import_cancel = Event()
        self._import_timer = QTimer(self, interval=25)
        self._import_timer.timeout.connect(self._finish_import)
        self._rows: dict[str, PieceRow] = {}

        from .thumbs import Thumbnailer

        self.thumbs = Thumbnailer(self)
        self.thumbs.ffmpeg = win.ffmpeg_path()
        self.thumbs.ready.connect(self._thumb_ready)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)
        hint = QLabel("Pieces are joined top to bottom — drag to reorder. Add the clip open in "
                      "the player with its edits (Ctrl+J), whole files or photos.", objectName="RowHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self.list = QListWidget(objectName="JoinList")
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setSpacing(2)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # строки — по ширине окна
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.model().rowsMoved.connect(self._reordered)
        lay.addWidget(self.list, 1)
        self.empty = QLabel("Nothing to join yet", objectName="RowHint", alignment=Qt.AlignCenter)
        lay.addWidget(self.empty)

        adds = QHBoxLayout()
        self.add_clip_btn = QPushButton("+ Clip from player")
        self.add_clip_btn.setToolTip("The video open in the player, with its trim, cuts, speed, "
                                     "crop and audio choice (Ctrl+J)")
        self.add_clip_btn.clicked.connect(win.add_to_join)
        add_files = QPushButton("+ Files or photos…")
        add_files.clicked.connect(self._add_files_dialog)
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(self.clear)
        adds.addWidget(self.add_clip_btn)
        adds.addWidget(add_files)
        adds.addStretch(1)
        adds.addWidget(self.clear_btn)
        lay.addLayout(adds)

        card = Card()
        self.transition = _combo(join.TRANSITIONS, self.opts.transition)
        self.trans_dur = _combo(join.TRANSITION_SECONDS, self.opts.trans_dur)
        self.trans_dur.setMinimumWidth(80)
        trans = QWidget()
        th = QHBoxLayout(trans)
        th.setContentsMargins(0, 0, 0, 0)
        th.setSpacing(8)
        th.addWidget(self.trans_dur)
        th.addWidget(self.transition)
        card.add_row("Transition", trans, "Between pieces; each one gets a little shorter")
        self.fill = _combo(join.FILLS, self.opts.fill)
        card.add_row("Different shape", self.fill,
                     "The size of the first video is used; vertical in horizontal (and so on) "
                     "gets a blurred background or black bars")
        self.audio = _combo(join.JOIN_AUDIO, self.opts.audio)
        self.audio_row = card.add_row("Audio", self.audio, " ")
        out = QWidget()
        oh = QHBoxLayout(out)
        oh.setContentsMargins(0, 0, 0, 0)
        settings_btn = QPushButton("Export Settings…")
        settings_btn.setToolTip("Codec, size limit, quality, enhancements — the same as for a single clip")
        settings_btn.clicked.connect(lambda: win.open_custom_export(allow_idle=True))
        oh.addWidget(settings_btn)
        self.output_row = card.add_row("Output", out, " ")
        lay.addWidget(card)

        self.status = QLabel("", objectName="ExportWarning")
        self.status.setWordWrap(True)
        self.save_warning = QLabel("", objectName="ExportWarning")
        self.save_warning.setWordWrap(True)
        self.save_warning.setProperty("bad", "true")
        self.save_warning.hide()
        self.progress = QProgressBar(textVisible=False, maximum=1000)
        self.progress.setFixedHeight(4)
        self.progress.hide()
        lay.addWidget(self.status)
        lay.addWidget(self.save_warning)
        lay.addWidget(self.progress)

        foot = QHBoxLayout()
        self.total = QLabel("", objectName="ExportSummary")
        self.reveal_btn = QPushButton("Show in Folder")
        self.reveal_btn.hide()
        self.reveal_btn.clicked.connect(win.reveal_last_saved)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.hide()
        self.stop_btn.clicked.connect(win.exporter.cancel)
        self.save_btn = QPushButton("Save Joined")
        self.save_btn.setProperty("primary", True)
        self.save_btn.setMinimumWidth(120)
        self.save_btn.clicked.connect(win.save_joined)
        foot.addWidget(self.total, 1)
        foot.addWidget(self.reveal_btn)
        foot.addWidget(self.stop_btn)
        foot.addWidget(self.save_btn)
        lay.addLayout(foot)

        for w in (self.transition, self.trans_dur, self.fill, self.audio):
            w.currentIndexChanged.connect(self._options_changed)
        self._rebuild()

    # --- модель ----------------------------------------------------------------
    def piece(self, pid: str) -> join.JoinPiece | None:
        return next((p for p in self.pieces if p.id == pid), None)

    def add(self, piece: join.JoinPiece) -> bool:
        self.pieces.append(piece)
        saved = self._changed(rebuild=True)
        self.list.scrollToBottom()
        return saved

    def replace_piece(self, piece: join.JoinPiece) -> bool:
        for i, p in enumerate(self.pieces):
            if p.id == piece.id:
                self.pieces[i] = piece
                return self._changed(rebuild=True)
        return False

    def split(self, pid: str, first: join.JoinPiece, second: join.JoinPiece) -> bool:
        """Кусок pid → две половинки на его месте."""
        for i, p in enumerate(self.pieces):
            if p.id == pid:
                self.pieces[i:i + 1] = [first, second]
                self._changed(rebuild=True)
                return True
        return False

    def remove(self, pid: str):
        self.pieces = [p for p in self.pieces if p.id != pid]
        self.piece_removed.emit(pid)
        self._changed(rebuild=True)

    def clear(self):
        self._import_queue.clear()
        if self.importing:
            self._import_cancel.set()
            self.set_status("Stopping file import…")
        self.pieces = []
        self.pieces_cleared.emit()
        self._changed(rebuild=True)

    def add_paths(self, paths: list[str]):
        """Целые файлы и фото (из диалога или перетаскиванием)."""
        ff = self.win.ffmpeg_path()
        batch = tuple(paths)
        def prepare(cancelled, *, cancel_event):
            return JoinWindow._read_pieces(batch, ff, cancelled, cancel_event)

        self.prepare_addition(prepare, with_event=True)

    @property
    def importing(self) -> bool:
        return self._import_future is not None

    def prepare_addition(self, prepare, on_done=None, *, with_event=False):
        if self.importing:
            self._import_queue.append((prepare, on_done, with_event))
            return
        future = Future()
        cancelled = self._import_cancel = Event()
        self._import_gen += 1
        gen = self._import_gen

        def worker():
            try:
                options = {"cancel_event": cancelled} if with_event else {}
                future.set_result(prepare(cancelled.is_set, **options))
            except Exception as exc:
                future.set_exception(exc)

        self._import_future, self._import_done, self._import_active_gen = future, on_done, gen
        self.set_status("Reading files…")
        self.update_summary()
        Thread(target=worker, daemon=True).start()
        self._import_timer.start()

    def _finish_import(self):
        future = self._import_future
        if future is None or not future.done():
            return
        self._import_timer.stop()
        on_done = self._import_done
        gen = getattr(self, "_import_active_gen", None)
        self._import_future = self._import_done = None
        if self._import_cancel.is_set() or gen != getattr(self, "_import_gen", None):
            self.update_summary()
            self.set_status("")
            return
        try:
            res = future.result()
            if isinstance(res, tuple) and len(res) == 3:
                pieces, bad, thumbs = res
                self._photo_thumbs.update(thumbs)
            else:
                pieces, bad = res
        except Exception as exc:
            self.set_status(f"Not added: {exc}", bad=True)
            self.update_summary()
            self._drain_import_queue()
            return
        saved = False
        if pieces:
            self.pieces.extend(pieces)
            saved = self._changed(rebuild=True)
        else:
            self.update_summary()
        self.set_status("Not added: " + "; ".join(bad) if bad else "", bad=bool(bad))
        if saved and on_done is not None:
            on_done()
        self._drain_import_queue()

    def _drain_import_queue(self):
        if self._import_queue and not self._import_cancel.is_set():
            nxt_prepare, nxt_done, with_event = self._import_queue.pop(0)
            self.prepare_addition(nxt_prepare, nxt_done, with_event=with_event)

    def closeEvent(self, e):
        self._import_cancel.set()
        self._import_timer.stop()
        self._import_future = self._import_done = None
        self._import_queue.clear()
        self._import_gen += 1
        super().closeEvent(e)

    @staticmethod
    def _read_pieces(paths, ff, cancelled, cancel_event=None):
        pieces = []
        bad = []
        thumbs: dict[str, QImage] = {}
        for path in paths:
            if cancelled():
                break
            try:
                if is_photo(path):
                    img, err = read_image(Path(path), cancel=cancel_event)
                    if cancelled():
                        break
                    if img.isNull():
                        raise ValueError(err or "can’t read the picture")
                    pieces.append(join.JoinPiece(kind="photo", path=str(path),
                                                 size=[img.width(), img.height()]))
                    thumbs[str(path)] = img.scaled(128, 72, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                elif ff:
                    try:
                        piece = join.piece_from_file(ff, str(path), cancel_event=cancel_event)
                    except TypeError:
                        piece = join.piece_from_file(ff, str(path))
                    pieces.append(piece)
                else:
                    raise ValueError("ffmpeg not found")
            except ValueError as exc:
                if str(exc) == "Cancelled":
                    break
                bad.append(f"{Path(path).name}: {exc}")
        return pieces, bad, thumbs

    def _add_files_dialog(self):
        start = self.win.settings.value("last_dir", str(Path.home()))
        videos = " ".join(f"*.{e}" for e in sorted(VIDEO_ONLY_EXTS | AUDIO_EXTS))
        photos = " ".join(f"*.{e}" for e in sorted(PHOTO_EXTS))
        files, _ = QFileDialog.getOpenFileNames(
            self, "Add to join", start,
            f"Videos and photos ({videos} {photos});;Videos ({videos});;Photos ({photos})")
        if files:
            self.add_paths(files)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        if paths:
            self.add_paths(paths)

    def _reordered(self, *args):
        # Читаем порядок, устраняя возможные дубликаты от InternalMove в PySide6
        order = list(dict.fromkeys(self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())))
        by_id = {p.id: p for p in self.pieces}
        self.pieces = [by_id[i] for i in order if i in by_id]
        for n, p in enumerate(self.pieces, 1):
            if p.id in self._rows:
                self._rows[p.id].number.setText(str(n))
        self._changed(rebuild=False)
        # Откладываем полную пересборку виджетов строк до завершения внутренней операции InternalMove в Qt
        QTimer.singleShot(0, self._sync_order)

    def _sync_order(self):
        # Повторно валидируем порядок после завершения InternalMove и пересобираем виджеты строк
        order = list(dict.fromkeys(self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())))
        by_id = {p.id: p for p in self.pieces}
        self.pieces = [by_id[i] for i in order if i in by_id]
        self._changed(rebuild=True)

    def _options_changed(self):
        self.opts = join.JoinOptions(self.transition.currentData(), self.trans_dur.currentData(),
                                     self.fill.currentData(), self.audio.currentData())
        self._changed()

    def _set_seconds(self, pid: str, secs: float):
        p = self.piece(pid)
        if p is not None:
            p.seconds = secs
            self._changed()

    def _changed(self, rebuild: bool = False) -> bool:
        try:
            self._join_mtime_ns = join.save(
                join_file(), self.pieces, self.opts, expected_mtime_ns=self._join_mtime_ns,
            )
        except OSError as exc:
            self.save_warning.setText(f"Join list changes were not saved to disk: {exc}")
            self.save_warning.show()
            saved = False
        else:
            self.save_warning.hide()
            saved = True
        if rebuild:
            self._rebuild()
        self.update_summary()
        self.pieces_changed.emit()
        return saved

    # --- вид ---------------------------------------------------------------------
    def _rebuild(self):
        self.list.clear()
        self._rows = {}
        for n, p in enumerate(self.pieces, 1):
            item = QListWidgetItem()
            item.setData(Qt.UserRole, p.id)
            row = PieceRow(p, n)
            row.remove.connect(self.remove)
            row.edit.connect(self.edit_piece_requested)
            row.seconds.connect(self._set_seconds)
            item.setSizeHint(row.sizeHint())
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
            self._rows[p.id] = row
            self._request_thumb(p)
        self.list.setVisible(bool(self.pieces))
        self.empty.setVisible(not self.pieces)
        self.clear_btn.setEnabled(bool(self.pieces))
        self.update_summary()

    def _request_thumb(self, p: join.JoinPiece):
        if p.missing():
            return
        if p.kind == "photo":
            cached = getattr(self, "_photo_thumbs", {}).get(p.path)
            if cached is not None and not cached.isNull():
                self._rows[p.id].set_image(cached)
                return

            def _load_photo_thumb(pid=p.id, path=p.path):
                img, _ = read_image(Path(path))
                if not img.isNull():
                    thumb = img.scaled(128, 72, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                    if not hasattr(self, "_photo_thumbs"):
                        self._photo_thumbs = {}
                    self._photo_thumbs[path] = thumb
                    QTimer.singleShot(0, self, lambda: self._thumb_ready(pid, thumb))

            Thread(target=_load_photo_thumb, daemon=True).start()
            return
        self.thumbs.request(p.id, p.path, p.start + min(0.5, max(p.end - p.start, 0) / 2))

    def _thumb_ready(self, slot: str, img: QImage):
        row = self._rows.get(slot)
        if row is not None:
            row.set_image(img)

    def update_summary(self):
        """Итог: длина, что получится на выходе, примерное время."""
        from .export.ffmpeg_graph import out_fps, out_height
        from .export.model import CODEC_NAMES, estimate_seconds
        from .export.naming import fmt_duration, fmt_mb

        self.add_clip_btn.setEnabled(not self.win.idle and not self.importing)
        k = join.same_tracks(self.pieces)
        self.audio.model().item(1).setEnabled(bool(k))
        self.audio_row.hint.setText(
            f"All pieces have {k} tracks — they can stay separate" if k else
            "Pieces have different audio tracks, so they are mixed into one")
        busy = self.win.exporter.running or self.importing
        self.save_btn.setEnabled(bool(self.pieces) and not busy)
        self.trans_dur.setEnabled(self.transition.currentData() != "cut")
        if not self.pieces:
            self.total.setText("")
            self.output_row.hint.setText(" ")
            return
        try:
            out = self.win.output_template(Path("joined.mp4"))
            pj, tracks = join.output_job(self.pieces, self.opts, out)
            h, fps = out_height(pj), out_fps(pj)
            w = round(pj.src_size[0] * h / pj.src_size[1] / 2) * 2
            parts = [f"{w} × {h} @ {round(fps):g} fps", CODEC_NAMES.get(pj.codec, pj.codec)]
            if pj.target_mb:
                parts.append(f"≤ {fmt_mb(pj.target_mb)}")
            if self.win.cfg.export_format != "mp4":
                parts.append("(joins are always MP4)")
            self.output_row.hint.setText("   ·   ".join(parts))
            n = len(self.pieces)
            self.total.setText(f"{n} piece{'s' if n > 1 else ''} · "
                               f"{fmt_time(join.total_duration(self.pieces, self.opts))} · "
                               f"≈ {fmt_duration(estimate_seconds(pj))} to save")
        except (ValueError, ZeroDivisionError) as exc:
            self.output_row.hint.setText(str(exc))
            self.total.setText("")

    # --- ход сохранения (сообщает главное окно) -----------------------------------
    def set_status(self, text: str, bad: bool = False):
        self.status.setText(text)
        self.status.setProperty("bad", "true" if bad else "false")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def busy(self, text: str):
        self.set_status(text)
        self.progress.setValue(0)
        self.progress.show()
        self.stop_btn.show()
        self.reveal_btn.hide()
        self.save_btn.setEnabled(False)

    def set_progress(self, f: float):
        self.progress.setValue(int(f * 1000))

    def done(self, text: str, ok: bool, can_reveal: bool = False):
        self.progress.hide()
        self.stop_btn.hide()
        self.reveal_btn.setVisible(can_reveal)
        self.set_status(text, bad=not ok)
        self.update_summary()
