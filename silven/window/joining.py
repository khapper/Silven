"""Контроллер склейки со стороны плеера: кусок с правками в список, правка куска, сохранение склейки."""
from __future__ import annotations

import os
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .. import join
from ..export import Segment, fmt_bytes, next_numbered_name, next_suffixed_name
from ..export.contracts import ExportResult, ExportStatus, PreparedExport
from ..images import read_image
from ..media import find_ffmpeg
from ..paths import LIB_DIR
from ..winintegration import reveal_in_explorer
from .common import same_file
from .edit_state import Snapshot, merge_cuts
from .export_context import ExportContext

if TYPE_CHECKING:
    from .ports import JoinHost


def _merged(cuts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Объединить пересекающиеся вырезки (те же правила, что у mark_cut)."""
    return merge_cuts([(a, b) for a, b in cuts if b - a > 1e-3])


class JoinController:
    """Склейка: кусок из плеера, правка куска, сохранение склейки."""

    def __init__(self, host: JoinHost, invalidate_preview_speed: Callable[[], None]) -> None:
        self.host = host
        self._invalidate_preview_speed = invalidate_preview_speed
        self._join_win: Any = None
        self._join_count: int | None = None
        self.join_editing: str | None = None
        self._pending_piece: join.JoinPiece | None = None
        self._pending_audio: join.JoinPiece | None = None

    def _ffmpeg_path(self) -> str | None:
        return find_ffmpeg(LIB_DIR)

    def update_summary_if_open(self) -> None:
        if self._join_win is not None:
            self._join_win.update_summary()

    def shutdown_thumbnails(self) -> None:
        if self._join_win is not None:
            self._join_win.close()
            self._join_win.thumbs.shutdown()

    def reveal_last_saved(self) -> None:
        h = self.host
        if h.saving.last_saved:
            reveal_in_explorer(h.saving.last_saved)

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
        if h.editing.existing_panel is not None:
            h.editing.existing_panel.set_join(self._join_count, self._editing_piece() is not None)

    def _editing_piece(self):
        """Кусок склейки, открытый сейчас в плеере (если этот файл всё ещё открыт)."""
        h = self.host
        if not self.join_editing or self._join_win is None:
            return None
        p = self._join_win.piece(self.join_editing)
        return p if p is not None and same_file(p.path, h.current_path) else None

    # --- кусок из плеера ------------------------------------------------------------
    def capture_piece(self, pid: str | None = None) -> join.JoinPiece:
        h = self.host
        st = h.edit_state
        tracks = h._audio_tracks()
        w, h_px, _, _ = h._oriented_size()
        fps = h._num(h.player.get("container-fps")) or h._num(h.player.get("estimated-vf-fps"))
        piece = join.JoinPiece(
            kind="video", path=str(h.current_path),
            start=st.trim_in or 0.0,
            end=st.trim_out if st.trim_out is not None else h.duration,
            duration=h.duration,
            cuts=[list(c) for c in st.cuts],
            slows=[[s.start, s.end, s.speed] for s in st.slows],
            ramp=h.cfg.ramp, slow_audio=h.cfg.slow_audio,
            crop=list(st.crop) if st.crop else None, rotate=st.rotate, hflip=st.hflip,
            audio_index=None if st.mute_export else h._audio_index(),
            audio_count=max(len(tracks), 1), audio_mode=h.cfg.export_audio,
            audio_volumes=h._mix_volumes(), voice_clean=h._clean_flags(len(tracks)),
            audio_meta=[[t.get("lang") or "", t.get("title") or ""] for t in tracks],
            fps=fps or 30.0, size=[w, h_px],
        )
        if pid:
            piece.id = pid
        # вырезки вне отрезка In–Out в кусок не берём (иначе в нём тайные «дыры»)
        return join.clips_within(piece, piece.start, piece.end)

    def _insert_options(self) -> join.JoinOptions:
        """Как вставки соединяются с клипом (окно «Insert settings»)."""
        h = self.host
        s, d = h.settings, join.JoinOptions()
        try:
            dur = float(s.value("insert/trans_dur", d.trans_dur))
        except (TypeError, ValueError):
            dur = d.trans_dur
        return join.JoinOptions(transition=str(s.value("insert/transition", d.transition)),
                                trans_dur=dur, fill=str(s.value("insert/fill", d.fill)),
                                audio=str(s.value("insert/audio", d.audio)))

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
            main = self.capture_piece()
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
        elif w.add(self.capture_piece()):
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
        trim_in, trim_out = h._norm_in(p.start), h._norm_out(p.end)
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
            self._restore_pending_audio(tracks)
        self._invalidate_preview_speed()
        h._apply_speed(h.now())
        st.mark_saved()
        h._show_edit()
        h._update_edit()
        self._update_join_link()
        n = next((i for i, q in enumerate(self.join_window().pieces, 1) if q.id == p.id), 0)
        h.player.osd(f"Join piece {n}: edit it, then “Update join piece” (Ctrl+J)", 3000)

    def _restore_pending_audio(self, tracks: list) -> None:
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
                if h.editing.existing_panel is not None:
                    h.editing.existing_panel.set_audio(mode=p.audio_mode)
            if p.audio_index is not None and p.audio_index < len(tracks):
                h._select_audio_for_preview(tracks[p.audio_index].get("id"))
            h._push_mix()
        if p.audio_index is None and not st.mute_export:
            h._set_mute(True)
            if h.editing.existing_panel is not None:
                h.editing.existing_panel.set_export(mute=True)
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
        if not w.replace_piece(self.capture_piece(p.id)):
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

    # --- сохранение склейки -----------------------------------------------------------
    def save_joined(self) -> None:
        h = self.host
        w = self.join_window()
        if w.importing:
            w.set_status("Wait for the current files to finish loading")
            return
        if h.saving.busy:
            w.set_status("Wait for the current export to finish", bad=True)
            return
        pieces, opts = deepcopy(w.pieces), deepcopy(w.opts)
        if not pieces:
            return
        ff = h._ffmpeg_path()
        if not ff:
            w.done("ffmpeg was not found. Run setup.bat again — it will download it.", False)
            return
        folder = h._clips_folder()
        if folder is None:
            return
        out = h._output_template(Path("joined.mp4"))
        if err := h._missing_codec_message(out, "Export Settings"):
            w.done(err, False)
            return
        auto_number = h.cfg.auto_number
        exporter = h.exporter
        def prepare(ctx: ExportContext) -> PreparedExport:
            workdir = tempfile.mkdtemp(prefix="silven-join-")
            ctx["workdir"] = workdir
            photos = self.prepare_photos(pieces, workdir, exporter.check_cancelled)
            sigs = []
            if all(p.is_whole() and not p.missing() for p in pieces) and opts.transition == "cut":
                for piece in pieces:
                    exporter.check_cancelled()
                    sigs.append(join.probe(ff, piece.path, cancel_event=exporter.cancel_event)["signature"])
            exporter.check_cancelled()
            out.dst = str(folder / "joined.mp4")
            ext = join.plan(ff, pieces, opts, out, workdir, photos, sigs).ext
            stem = f"{Path(pieces[0].path).stem} joined"
            dst = next_numbered_name(folder, ext) if auto_number else next_suffixed_name(folder, stem, ext)
            out.dst = str(dst)

            def replan(job=out):
                return join.plan(ff, pieces, opts, job, workdir, photos, sigs)

            ctx.update(dst=dst, replan=replan)
            if out.target_mb:
                ctx["budget_job"] = join.output_job(pieces, opts, out)[0]
            h.saving.set_export_output(out, dst, ctx)
            return h.saving.prepare_hardware_export(ff, out, replan(), replan, ctx)

        if not h.saving.start_join_export(out, prepare, lambda: w.busy(f"Joining {len(pieces)} pieces…")):
            w.set_status("Wait for the current export to finish", bad=True)

    @staticmethod
    def prepare_photos(pieces, tmp: str, check_cancelled=None) -> dict[str, str]:
        """Фото — в PNG с поворотом по EXIF и не крупнее 4K."""
        from PySide6.QtCore import Qt

        out = {}
        for p in pieces:
            if check_cancelled is not None:
                check_cancelled()
            if p.kind != "photo":
                continue
            img, err = read_image(Path(p.path))
            if img.isNull():
                raise ValueError(f"{Path(p.path).name}: {err or 'can’t read the picture'}")
            if img.width() > 3840 or img.height() > 2160:
                img = img.scaled(3840, 2160, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            path = os.path.join(tmp, f"photo_{p.id}.png")
            if not img.save(path):
                raise ValueError(f"{Path(p.path).name}: can’t prepare the picture")
            out[p.id] = path
        return out

    def on_export_completed(self, ctx: ExportContext, result: ExportResult) -> None:
        h = self.host
        w = self.join_window()
        if not result.ok:
            w.done("Join stopped." if result.status is ExportStatus.CANCELLED
                   else f"Join failed: {result.message}", False)
            return
        dst = Path(ctx["dst"])
        size = fmt_bytes(dst.stat().st_size) if dst.exists() else ""
        details = [size, ctx.get("over"), ctx.get("encoder_note")]
        w.done("  ·  ".join([f"Saved {dst.name}", *(detail for detail in details if detail)]),
               True, can_reveal=True)
        h._record_saved(dst, f"Saved {dst.name}", update_nav=True)
