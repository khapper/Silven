"""Контрактные тесты композитной архитектуры и портов MainWindow (silven/window/)."""
from __future__ import annotations

import dis
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMainWindow

import silven.audio as audio_pkg
import silven.widgets as widgets_pkg
import silven.window as window_pkg
import silven.winintegration as wi_pkg
from silven.window.audio_mixer import AudioMixerController
from silven.window.common import pick_open_file, pick_open_files, resolve_dialog_dir
from silven.window.edit_state import EditState
from silven.window.file_actions import QtFileHost
from silven.window.files import FileController
from silven.window.main import MainWindow
from silven.window.ports import (
    AudioMixerHost,
    CropHost,
    EditHost,
    EditPanelHost,
    ExportBuilderHost,
    ExportOptionsHost,
    FileWindowHost,
    FileHost,
    FileEditChoice,
    PendingFileEdits,
    FullscreenHost,
    JoinHost,
    PlaybackHost,
    SaveHost,
    TrashStatus,
    VideoMiniHost,
    VideoQueueHost,
)

PORTS = (
    AudioMixerHost,
    PlaybackHost,
    EditHost,
    EditPanelHost,
    ExportBuilderHost,
    ExportOptionsHost,
    FileWindowHost,
    CropHost,
    FullscreenHost,
    FileHost,
    SaveHost,
    JoinHost,
    VideoMiniHost,
    VideoQueueHost,
)


def test_mainwindow_composition_and_ports(make_window):
    """Check that the composition satisfies each port, including the file adapter."""
    assert MainWindow.__bases__ == (QMainWindow,)

    w = make_window()
    assert isinstance(w.edit_state, EditState)
    assert isinstance(w.audio_mixer, AudioMixerController)
    assert isinstance(w.files.host, QtFileHost)

    for port in PORTS:
        adapter = w.files.host if port is FileHost else w
        assert inspect.isclass(port)
        for name in port.__annotations__:
            assert hasattr(adapter, name), f"Missing {port.__name__} field: {name}"
        for name, val in vars(port).items():
            if name.startswith("__") or name == "_is_protocol":
                continue
            if callable(val) or isinstance(val, (staticmethod, classmethod, property)):
                assert hasattr(adapter, name), f"Missing {port.__name__} member: {name}"


def test_resolve_dialog_dir_and_reentrancy_guard(monkeypatch):
    """resolve_dialog_dir и pick_open_file/pick_open_files всегда сбрасывают _dialog_open."""
    from PySide6.QtWidgets import QFileDialog

    assert resolve_dialog_dir(r"Z:\__missing_silven_dir__") == str(Path.home())
    here = Path(__file__).resolve().parent
    assert resolve_dialog_dir(here) == str(here)

    fake = SimpleNamespace(_file_dialog_open=False)

    def broken_dialog(*_args):
        assert fake._file_dialog_open is True
        raise RuntimeError("boom")

    monkeypatch.setattr(QFileDialog, "getOpenFileName", broken_dialog)
    with pytest.raises(RuntimeError, match="boom"):
        pick_open_file(fake, "Open", here, "All (*)")
    assert fake._file_dialog_open is False

    fake._file_dialog_open = True
    called = []
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *a: called.append(a) or (["x.mp4"], ""))
    assert pick_open_files(fake, "Open", here, "All (*)") == []
    assert called == []


@pytest.mark.parametrize("choice", list(FileEditChoice))
def test_file_guard_uses_only_the_port_and_defers_save(choice):
    edits = PendingFileEdits("clip.mp4", EditState(trim_in=1.0).snapshot(), ("In",))
    actions = []
    continuations = []
    host = SimpleNamespace(
        idle=False, replacing_file=False, saving_busy=False,
        has_unsaved=lambda: True, pending_edits=lambda: edits,
        choose_edit_action=lambda shown: choice,
        save_then=lambda action: continuations.append((FileEditChoice.SAVE_COPY, action)),
        replace_then=lambda action: continuations.append((FileEditChoice.REPLACE, action)),
        reset_edit=lambda: actions.append("reset"),
    )
    controller = FileController(host)
    controller._guard(lambda: actions.append("open"))
    if choice in (FileEditChoice.SAVE_COPY, FileEditChoice.REPLACE):
        assert actions == [] and len(continuations) == 1
        routed_choice, action = continuations[0]
        assert routed_choice is choice
        action()
        assert actions == ["open"]
    elif choice is FileEditChoice.DISCARD:
        assert actions == ["reset", "open"]
    else:
        assert actions == [] and continuations == []


@pytest.mark.parametrize("change_file", [False, True])
def test_file_guard_rejects_reentry_and_stale_dialog_answer(change_file):
    edits = PendingFileEdits("old.mp4", EditState(trim_in=1.0).snapshot(), ("In",))
    if change_file:
        changed = PendingFileEdits("new.mp4", edits.snapshot, edits.summary)
    else:
        changed = PendingFileEdits(edits.source, EditState(trim_in=2.0).snapshot(), edits.summary)
    actions = []
    host = SimpleNamespace(
        idle=False, replacing_file=False, saving_busy=False, has_unsaved=lambda: True,
        pending_edits=lambda: edits, reset_edit=lambda: actions.append("reset"),
    )
    controller = FileController(host)

    def choose_edit_action(shown):
        assert shown == edits
        controller._guard(lambda: actions.append("nested"))
        host.pending_edits = lambda: changed
        return FileEditChoice.DISCARD

    host.choose_edit_action = choose_edit_action
    controller._guard(lambda: actions.append("old request"))
    assert actions == []
    host.choose_edit_action = lambda shown: FileEditChoice.DISCARD
    controller._guard(lambda: actions.append("fresh request"))
    assert actions == ["reset", "fresh request"]


def test_file_confirmation_dialog_keeps_window_parent(make_window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    window = make_window()
    parents = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: parents.append(box.parent()))
    assert window.files.host.choose_edit_action(window.files.host.pending_edits()) is FileEditChoice.CANCEL
    assert parents == [window]


def test_reopening_replaced_file_preserves_active_queue(make_window, tmp_path, monkeypatch):
    window = make_window()
    missing, source, output, next_file = (tmp_path / name for name in (
        "missing.mp4", "source.mp4", "output.mp4", "next.mp4",
    ))
    output.touch()
    next_file.touch()
    branch = window.queue_store.create_branch("Queue", [str(missing), str(source), str(next_file)])
    window.queue_store.set_active(branch["id"], 1)
    played = []
    monkeypatch.setattr(
        window,
        "play_queue_branch",
        lambda paths, start_index, *, branch_map=None: played.append((paths, start_index, branch_map)),
    )

    window.reopen_replaced_media(source, output)

    assert window.queue_store.active_id() == branch["id"]
    active = window.queue_store.active_branch()
    assert active["items"] == [str(missing), str(output), str(next_file)]
    assert active["current_index"] == 1
    assert played == [([str(output), str(next_file)], 0, [1, 2])]


def test_file_controller_delete_current_file_paths(tmp_path):
    """Чистый unit-тест FileController.delete_current_file на фейковом хосте."""
    clip = tmp_path / "clip.mp4"
    clip.touch()
    notes: list[str] = []
    events: list[str] = []

    def release():
        events.append("release")
        return lambda: events.append("restore")

    def make_host(**overrides):
        base = dict(
            idle=False,
            current_path=str(clip),
            saving_busy=False,
            replacing_file=False,
            notify=notes.append,
            confirm_move_to_trash=lambda _p: True,
            prepare_delete_advance=lambda _p: (lambda: events.append("advance")),
            release_media_for_delete=release,
            move_to_trash=lambda _p: (TrashStatus.OK, ""),
            reopen_in_queue=lambda _s, _o: False,
            open_files=lambda paths: events.append(f"reopen:{paths[0]}"),
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    # Блокировка при экспорте
    assert FileController(make_host(saving_busy=True)).delete_current_file() is False
    assert notes[-1] == "Cannot delete while exporting"
    assert events == []

    # Отмена в диалоге подтверждения
    assert FileController(make_host(confirm_move_to_trash=lambda _p: False)).delete_current_file() is False
    assert events == []

    # Отмена системного диалога Корзины
    assert FileController(make_host(move_to_trash=lambda _p: (TrashStatus.CANCELLED, ""))).delete_current_file() is False
    assert events == ["release", "restore"]

    # Ошибка ОС при переносе в Корзину
    events.clear()
    assert FileController(make_host(move_to_trash=lambda _p: (TrashStatus.ERROR, "locked"))).delete_current_file() is False
    assert events == ["release", "restore"]
    assert notes[-1] == "Could not delete: locked"

    # Успешное удаление
    events.clear()
    assert FileController(make_host()).delete_current_file() is True
    assert events == ["release", "advance"]
    assert notes[-1] == "Moved to Recycle Bin"


def test_delete_current_file_folder_and_queue(make_window, tmp_path, monkeypatch):
    """MainWindow.delete_current_file корректно переходит к следующему файлу в папке и в очереди."""
    from silven.window import file_actions

    folder = tmp_path / "clips"
    folder.mkdir()
    a, b, c = (folder / n for n in ("a.mp4", "b.mp4", "c.mp4"))
    for p in (a, b, c):
        p.touch()

    w = make_window()
    opened: list[list[str]] = []
    closed: list[bool] = []
    played_branch: list[tuple[list[str], int, list[int] | None]] = []
    osd_msgs: list[str] = []

    monkeypatch.setattr(file_actions, "confirm_move_to_trash", lambda *_a, **_kw: True)
    monkeypatch.setattr(file_actions, "move_to_trash", lambda path, hwnd=0: path.unlink() or True)
    monkeypatch.setattr(w.player, "osd", lambda msg, *_a, **_kw: osd_msgs.append(msg))
    monkeypatch.setattr(w.player, "cmd", lambda *_a, **_kw: None)
    monkeypatch.setattr(w.player, "get", lambda k, d=None: True if k == "idle-active" else d)
    monkeypatch.setattr(w, "open_files", lambda paths, **_kw: opened.append(list(paths)))
    monkeypatch.setattr(w.files, "close_video_now", lambda: closed.append(True))

    # 1. Средний файл в папке (даже с несохранённой правкой — без второго диалога)
    w.idle = False
    w.current_path = str(b)
    w.edit_state.trim_in = 1.0
    assert w.delete_current_file() is True
    assert not b.exists()
    assert opened == [[str(c)]]
    assert osd_msgs[-1] == "Moved to Recycle Bin"

    # 2. Единственный файл в папке -> закрытие видео
    single_dir = tmp_path / "single"
    single_dir.mkdir()
    only = single_dir / "only.mp4"
    only.touch()
    w.idle = False
    w.current_path = str(only)
    assert w.delete_current_file() is True
    assert not only.exists()
    assert closed == [True]

    # 3. Активная ветка очереди -> удаление обновляет ветку и переключает на следующий файл
    q1, q2 = tmp_path / "q1.mp4", tmp_path / "q2.mp4"
    q1.touch()
    q2.touch()
    branch = w.queue_store.create_branch("Queue", [str(q1), str(q2)])
    w.queue_store.set_active(branch["id"], 0)
    monkeypatch.setattr(
        w,
        "play_queue_branch",
        lambda paths, idx, *, branch_map=None: played_branch.append((paths, idx, branch_map)),
    )
    w.idle = False
    w.current_path = str(q1)
    assert w.delete_current_file() is True
    assert not q1.exists()
    assert w.queue_store.active_branch()["items"] == [str(q2)]
    assert played_branch == [([str(q2)], 0, [0])]


def test_prop_dispatch_covers_mpv_lifecycle_events():
    """Таблица _PROP_DISPATCH содержит ключевые события жизненного цикла mpv."""
    expected = {
        "time-pos", "duration", "pause", "eof-reached", "volume", "mute",
        "speed", "ab-loop-a", "ab-loop-b", "idle-active", "path",
        "video-out-params", "video-dec-params", "video-params",
        "media-title", "playlist-pos", "playlist-count", "track-list", "sid",
    }
    assert expected.issubset(MainWindow._PROP_DISPATCH.keys())
    assert callable(MainWindow._PROP_DISPATCH["path"])


def test_audio_mixer_seam_helpers():
    """select_audio_for_preview и restore_audio_mix работают как через AudioMixerController, так и на SimpleNamespace."""
    set_calls = []
    fake = SimpleNamespace(
        _lavfi="",
        audio_solo=None,
        _aid_before_mix=None,
        audio_mix=[],
        audio_clean=[],
        player=SimpleNamespace(set=lambda k, v: set_calls.append((k, v))),
    )
    mixer = AudioMixerController(fake)
    mixer.select_audio_for_preview(3)
    assert set_calls == [("aid", 3)]

    mixer.audio_solo = 0
    mixer.select_audio_for_preview(2)
    assert mixer._aid_before_mix == 2

    mixer.restore_audio_mix(3, [0.5, 0.0], [True])
    assert mixer.audio_mix == [(True, 0.5), (False, 1.0), (True, 1.0)]
    assert mixer.audio_clean == [True, False, False]
    assert mixer.audio_solo is None


@pytest.mark.parametrize(
    "pkg",
    [widgets_pkg, window_pkg, audio_pkg, wi_pkg],
    ids=["widgets", "window", "audio", "winintegration"],
)
def test_lazy_packages_exports_and_pyinstaller_hints(pkg):
    """Все подмодули ленивых пакетов разрешаются через __getattr__ и перечислены в _pyinstaller_bundle_hints."""
    for export_name in pkg.__all__:
        assert hasattr(pkg, export_name), f"{pkg.__name__} missing export {export_name}"

    hint_fn = pkg._pyinstaller_bundle_hints
    hint_names = " ".join(str(i.argval) for i in dis.get_instructions(hint_fn) if i.argval)
    pkg_dir = Path(pkg.__file__).resolve().parent
    for py_file in sorted(pkg_dir.glob("*.py")):
        if py_file.stem == "__init__":
            continue
        assert py_file.stem in hint_names, f"{py_file.name} отсутствует в {pkg.__name__}._pyinstaller_bundle_hints"


def test_export_builder_snapshots_clip_without_join_or_save_controller(tmp_path):
    from silven.window.export_builder import ExportBuilder
    from silven.window.export_context import ExportState

    state = EditState(trim_in=5.0, trim_out=15.0, cuts=[(1, 2), (4, 6), (12, 16)])
    host = SimpleNamespace(
        edit_state=state, current_path=str(tmp_path / "source.mp4"), duration=20.0,
        export_state=ExportState(custom={"clean_voice": True, "target_mb": 12}),
        cfg=SimpleNamespace(ramp=False, slow_audio=True, export_audio="one"),
        player=SimpleNamespace(get=lambda name: 24 if name == "container-fps" else None),
        _num=lambda value: value, _oriented_size=lambda: (640, 360, 0, 0),
        _audio_tracks=lambda: [{"id": 9, "lang": "eng"}], _audio_index=lambda: 0,
        _mix_volumes=lambda: [0.75], _clean_flags=lambda count: [True] * count,
    )
    builder = ExportBuilder(host)
    piece = builder.capture_piece("selected")
    state.cuts.clear()
    state.mute_export = True
    assert piece.id == "selected" and piece.path == host.current_path
    assert piece.cuts == [[5, 6], [12, 15]]
    assert (piece.start, piece.end, piece.fps) == (5, 15, 24)
    assert piece.audio_index == 0 and piece.audio_volumes == [0.75] and piece.voice_clean == [True]
    assert builder.capture_piece().audio_index is None


def test_export_options_do_not_create_panels_or_change_edit_history(make_window):
    w = make_window()
    snapshot = w.edit_state.snapshot()
    assert w.existing_edit is None
    w.apply_custom({"clean_voice": True, "target_mb": 15}, "mp4", "one", True)
    assert w.audio_mixer.clean_flags(1) == [True]
    assert w.export_builder.output_template(Path("joined.mp4")).target_mb == 15
    w.export_options.set_target(10)
    assert w.export_state.custom is None and w.audio_mixer.clean_flags(1) == [False]
    assert w.export_builder.output_template(Path("joined.mp4")).target_mb == 10
    assert w.edit_state.snapshot() == snapshot and not w.edit_state.has_unsaved()
    assert w.existing_edit is None and w.joining._join_win is None
