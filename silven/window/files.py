"""Контроллер открытия и закрытия файлов: вопрос о несохранённых правках, диалог «Открыть», drag&drop.
Фото плеер не открывает сам: отдаёт их просмотру фото — отдельному процессу."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Callable


from .. import winintegration as wi
from ..media import (
    SUB_EXTS,
    VIDEO_AND_AUDIO_EXTS,
    is_audio_folder,
    is_audio_or_playlist,
    is_photo,
    natural_key,
)

from .common import same_file
from .ports import FileEditChoice, TrashStatus

if TYPE_CHECKING:
    from .ports import FileHost


class FileController:
    """Открытие и закрытие файлов: вопрос о несохранённых правках, диалог «Открыть», перетаскивание."""

    def __init__(self, host: FileHost) -> None:
        self.host = host
        self._confirming_edits = False
        self._pending_subtitles: tuple[str, tuple[str, ...]] | None = None
        self._keep_open: str = "yes"  # см. _sync_keep_open

    # ======================================================================
    # Несохранённые изменения: закрыть видео / открыть другое / выйти
    # ======================================================================
    def _sync_keep_open(self) -> None:
        """Пока есть несохранённые правки, mpv не переходит сам к следующему файлу
        плейлиста, а встаёт на последнем кадре: иначе правки пропали бы без вопроса.
        Дальше — N / P или открытие файла, и там уже спросят (_guard).
        Вызывается из _update_title() при смене idle и после любой правки/сохранения."""
        h = self.host
        want = "always" if (not h.idle and h.has_unsaved()) else "yes"
        if want != self._keep_open:
            self._keep_open = want
            h.set_keep_open(want)

    def _guard(self, action: Callable[[], None]) -> None:
        """Run an action after checking the current edits."""
        h = self.host
        if self._confirming_edits:
            return
        if h.replacing_file:
            h.notify("Wait for the file replacement to finish")
            return
        if h.idle or not h.has_unsaved():
            action()
            return
        if h.saving_busy:
            h.notify("Wait for the export to finish")
            return

        edits = h.pending_edits()
        self._confirming_edits = True
        try:
            choice = h.choose_edit_action(edits)
        finally:
            self._confirming_edits = False
        # The modal dialog runs a nested Qt event loop. Its answer belongs
        # to the file and edit state that were shown when it opened.
        if choice is FileEditChoice.CANCEL or h.idle or h.saving_busy or h.pending_edits() != edits:
            return
        if choice is FileEditChoice.SAVE_COPY:
            h.save_then(action)
        elif choice is FileEditChoice.REPLACE:
            h.replace_then(action)
        elif choice is FileEditChoice.DISCARD:
            h.reset_edit()
            action()

    def close_video(self) -> None:
        if not self.host.idle:
            self._guard(self.close_video_now)

    def close_video_now(self) -> None:
        self.clear_pending_subtitles()
        self.host.stop_video()

    def clear_pending_subtitles(self) -> None:
        self._pending_subtitles = None

    def attach_pending_subtitles(self, path: str | None) -> None:
        pending = self._pending_subtitles
        if pending is None or not same_file(path, pending[0]):
            return
        self.clear_pending_subtitles()
        for subtitle in pending[1]:
            self.host.add_subtitle(subtitle)

    def request_open(
        self,
        paths: list[str],
        *,
        append_videos: bool = False,
        seen: list[str] | None = None,
        subtitles: tuple[str, ...] = (),
    ) -> None:
        """Открыть файлы (с вопросом о несохранённых изменениях). Фото и звук уходят
        в свои отдельные окна, видео при этом продолжает играть — спрашивать нечего."""
        h = self.host
        paths = [p for p in paths if p]
        if not paths:  # программу запустили ещё раз без файла — показываем главное окно
            self.show_main()
            return
        photos = [p for p in paths if is_photo(p)]
        audios = [p for p in paths if not is_photo(p) and (is_audio_or_playlist(p) or is_audio_folder(p))]
        videos = [p for p in paths if p not in photos and p not in audios]
        if photos:
            wi.open_in_photo_viewer(photos)
        if audios:
            wi.open_in_audio_player(audios)
        if videos:
            if append_videos and not self._confirming_edits and not h.has_unsaved() and h.current_path is not None:
                expanded = self._expand_video_paths(videos)
                extra = [f for f in expanded if seen is None or f not in seen]
                if seen is not None:
                    seen.extend(extra)
                for f in extra:
                    h.append_video(f)
                self.show_main()
                return
            if subtitles:
                self._guard(lambda: self.open_files(videos, subtitles=subtitles))
            else:
                self._guard(lambda: h.open_files(videos))
            self.show_main()

    def show_main(self) -> None:
        self.host.show_window()

    def open_dialog(self) -> None:
        files = self.host.choose_files()
        if files:
            self.request_open(files)

    @staticmethod
    def _expand_video_paths(paths: list[str]) -> list[str]:
        """Раскрыть папки с видеофайлами в естественном порядке, сохранив обычные пути."""
        expanded: list[str] = []
        for p in paths:
            path = Path(p)
            if path.is_dir():
                expanded += [
                    str(f) for f in sorted(
                        (f for f in path.iterdir()
                         if f.is_file() and f.suffix.lower().lstrip(".") in VIDEO_AND_AUDIO_EXTS),
                        key=lambda f: natural_key(f.name),
                    )
                ]
            else:
                expanded.append(p)
        return expanded

    def open_files(self, paths: list[str], *, from_queue: bool = False,
                   subtitles: tuple[str, ...] = ()) -> None:
        h = self.host
        photos = [p for p in paths if is_photo(p)]
        if photos:  # фото — в просмотр фото, сюда только видео
            wi.open_in_photo_viewer(photos)
            paths = [p for p in paths if not is_photo(p)]
        audios = [p for p in paths if is_audio_or_playlist(p) or is_audio_folder(p)]
        if audios:  # аудио и плейлисты — в отдельный аудиоплеер
            wi.open_in_audio_player(audios)
            paths = [p for p in paths if p not in audios]
        expanded = self._expand_video_paths(paths)
        if not expanded:
            return
        self._pending_subtitles = (expanded[0], subtitles) if subtitles else None
        h.load_videos(expanded, from_queue=from_queue)

    def reopen_replaced_media(self, source: Path, output: Path) -> None:
        if not self.host.reopen_in_queue(source, output):
            self.host.open_files([str(output)])

    def delete_current_file(self) -> bool:
        """Перенести текущее видео в Корзину (с подтверждением при первом разе) и перейти к следующему."""
        h = self.host
        if h.idle or not h.current_path:
            return False
        if h.saving_busy or h.replacing_file:
            h.notify("Cannot delete while exporting")
            return False
        path = Path(h.current_path)
        if not path.is_file():
            return False
        if not h.confirm_move_to_trash(path):
            return False

        advance = h.prepare_delete_advance(path)
        # Освободить файловый дескриптор libmpv на Windows перед переносом в Корзину
        restore = h.release_media_for_delete()

        status, err = h.move_to_trash(path)
        if status is not TrashStatus.OK:
            restore()
            if status is TrashStatus.ERROR:
                h.notify(f"Could not delete: {err}")
            return False

        advance()
        h.notify("Moved to Recycle Bin")
        return True

    def _drop_paths(self, paths: list[str]) -> None:
        h = self.host
        subs = [p for p in paths if Path(p).suffix.lower() in SUB_EXTS]
        others = [p for p in paths if p not in subs]
        if others:
            self.request_open(others, subtitles=tuple(subs))
        elif not h.idle:
            for p in subs:
                h.add_subtitle(p)
