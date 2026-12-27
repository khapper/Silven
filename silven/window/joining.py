"""Работа со списком склейки и редактирование кусков в плеере."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .. import join
from ..export import Segment
from ..images import read_image
from .common import same_file
from .edit_state import Snapshot, merge_cuts

if TYPE_CHECKING:
    from .ports import JoinHost


def _merged(cuts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Объединить пересекающиеся вырезки (те же правила, что у mark_cut)."""
    return merge_cuts([(a, b) for a, b in cuts if b - a > 1e-3])


class JoinController:
    """Добавление кусков из плеера и восстановление их правок."""

    def __init__(self, host: JoinHost, invalidate_preview_speed: Callable[[], None]) -> None:
        self.host = host
        self._invalidate_preview_speed = invalidate_preview_speed
        self._join_win: Any = None
        self._join_count: int | None = None
        self.join_editing: str | None = None
        self._pending_piece: join.JoinPiece | None = None
        self._pending_audio: join.JoinPiece | None = None

    def update_summary_if_open(self) -> None:
        if self._join_win is not None:
            self._join_win.update_summary()

    def shutdown_thumbnails(self) -> None:
        if self._join_win is not None:
            self._join_win.close()
            self._join_win.thumbs.shutdown()

    # --- окно склейки ---------------------------------------------------------------
    def join_window(self):
        h = self.host
        if self._join_win is None:
            from ..joinwindow import JoinWindow

            jw = JoinWindow(h)
            jw.pieces_changed.connect(self._update_join_link)
            jw.piece_removed.connect(self._on_piece_removed)
            jw.pieces_cleared.connect(self._on_pieces_cleared)
            jw.edit_piece_requested.connect(self.edit_join_piece)
            self._join_win = jw
        return self._join_win

    def _on_piece_removed(self, pid: str) -> None:
        if self.join_editing == pid:
            self.join_editing = None
            self.host._update_edit()

    def _on_pieces_cleared(self) -> None:
        if self.join_editing is not None:
            self.join_editing = None
            self.host._update_edit()

    def open_join(self) -> None:
        w = self.join_window()
        w.update_summary()
        w.show()
        w.raise_()
        w.activateWindow()

    def _join_pieces(self) -> list:
        if self._join_win is not None:
            return self._join_win.pieces
        from ..joinwindow import join_file

        return join.load(join_file())[0]

    def _update_join_link(self) -> None:
        h = self.host
        if self._join_win is not None:
            self._join_count = len(self._join_win.pieces)
        elif self._join_count is None:
            self._join_count = len(self._join_pieces())
        if h.existing_edit is not None:
            h.existing_edit.set_join(self._join_count, self._editing_piece() is not None)

    def _editing_piece(self):
        """Кусок склейки, открытый сейчас в плеере (если этот файл всё ещё открыт)."""
        h = self.host
        if not self.join_editing or self._join_win is None:
            return None
        p = self._join_win.piece(self.join_editing)
        return p if p is not None and same_file(p.path, h.current_path) else None

    # --- кусок из плеера ------------------------------------------------------------
    def add_to_join(self) -> None:
        """Ctrl+J: этот клип с правками — в склейку. Если открыт кусок склейки — обновить его."""
        h = self.host
        st = h.edit_state
        if h.idle or not h.current_path or not h.duration:
            h.player.osd("Open a video first")
            return
        if self._editing_piece() is not None:
            self.update_join_piece()
            return
        w = self.join_window()
        if w.importing:
            h.player.osd("Wait for the current files to finish loading", 2000)
            return
        if st.inserts:
            main = h.export_builder.capture_piece()
            inserts = deepcopy(st.inserts)
            snapshot = st.snapshot()
            ff = h._ffmpeg_path() or "ffmpeg"

            def prepare(cancelled):
                pieces = []
                for ins in inserts:
                    if cancelled():
                        return [], []
                    pieces.append((ins.at, ins.make_piece(ff, read_image)))
                return join.with_inserts(main, pieces), []

            def on_done():
                if same_file(main.path, h.current_path):
                    st.mark_saved(snapshot)
                    h._update_title()

            w.prepare_addition(prepare, on_done)
        elif w.add(h.export_builder.capture_piece()):
            st.mark_saved()
            h._update_title()
            h.player.osd(f"Added to join ({len(w.pieces)} pieces)", 1800)
        if not w.isVisible():
            self.open_join()

    def edit_join_piece(self, pid: str) -> None:
        h = self.host
        p = self.join_window().piece(pid)
        if p is None:
            return
        if p.missing():
            self.join_window().set_status(f"{Path(p.path).name}: file not found", bad=True)
            return
        h._guard(lambda: self._open_piece(p))
        h.show_main()

    def _open_piece(self, p: join.JoinPiece) -> None:
        h = self.host
        self.join_editing = p.id
        self._pending_piece = p
        if same_file(p.path, h.current_path) and not h.idle and h.duration:
            h.reset_edit()
            self._restore_pending_piece()
            h._update_audio_tracks()
        else:
            h.open_files([p.path])

    def _restore_pending_piece(self) -> None:
        """Файл куска открылся (известна длительность) — вернуть его правки."""
        h = self.host
        st = h.edit_state
        p = self._pending_piece
        if p is None or not h.duration or not same_file(p.path, h.current_path):
            return
        self._pending_piece = None
        trim_in, trim_out = st.norm_in(p.start), st.norm_out(p.end, h.duration)
        cuts = [tuple(c) for c in p.cuts]
        if trim_in is None and p.start > 1e-3:
            cuts.append((0.0, p.start))
        if trim_out is None and p.end < h.duration - 1e-3:
            cuts.append((p.end, h.duration))
        st.restore(Snapshot(
            trim_in, trim_out, [Segment(a, b, sp) for a, b, sp in p.slows],
            tuple(p.crop) if p.crop else None, _merged(cuts), p.rotate, p.hflip,
            st.inserts, st.zoom,
        ))
        h._preview_crop()
        self._pending_audio = p
        tracks = h._audio_tracks()
        if tracks:
            self.restore_pending_audio(tracks)
        self._invalidate_preview_speed()
        h._apply_speed(h.now())
        st.mark_saved()
        h._show_edit()
        h._update_edit()
        self._update_join_link()
        n = next((i for i, q in enumerate(self.join_window().pieces, 1) if q.id == p.id), 0)
        h.player.osd(f"Join piece {n}: edit it, then “Update join piece” (Ctrl+J)", 3000)

    def restore_pending_audio(self, tracks: list) -> None:
        """Звук куска: громкости, очистка голоса, выбранная дорожка — когда дорожки известны."""
        h = self.host
        st = h.edit_state
        p = self._pending_audio
        if p is None or len(tracks) != p.audio_count or not tracks:
            return
        self._pending_audio = None
        if len(tracks) > 1:
            h._restore_audio_mix(len(tracks), p.audio_volumes, p.voice_clean)
            if p.audio_mode != h.cfg.export_audio:
                h.cfg.set("export_audio", p.audio_mode)
                if h.existing_edit is not None:
                    h.existing_edit.set_audio(mode=p.audio_mode)
            if p.audio_index is not None and p.audio_index < len(tracks):
                h._select_audio_for_preview(tracks[p.audio_index].get("id"))
            h._push_mix()
        if p.audio_index is None and not st.mute_export:
            h._set_mute(True)
            if h.existing_edit is not None:
                h.existing_edit.set_export(mute=True)
        h._apply_audio_preview()
        h._update_summary()

    def update_join_piece(self) -> None:
        h = self.host
        st = h.edit_state
        p = self._editing_piece()
        if p is None:
            return
        w = self.join_window()
        n = next((i for i, q in enumerate(w.pieces, 1) if q.id == p.id), 0)
        if not w.replace_piece(h.export_builder.capture_piece(p.id)):
            return
        self.join_editing = None
        st.mark_saved()
        h._update_title()
        self._update_join_link()
        h.player.osd(f"Join piece {n} updated", 1800)

    def _join_path_changed(self, path: str) -> None:
        """Открыли другой файл — правка куска закончилась (кусок в списке остался прежним)."""
        p = self._join_win.piece(self.join_editing) if (self.join_editing and self._join_win) else None
        if p is None or not same_file(p.path, path):
            if self._pending_piece is None or not same_file(self._pending_piece.path, path):
                self.join_editing = None
                self._pending_piece = None
                self._pending_audio = None
