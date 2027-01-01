"""Воспроизведение: открытие, листание по папке, перезапуск после конца."""
from pathlib import Path

from conftest import until, wait

from silven.media import natural_key


def open_video(w, path):
    w.open_files([str(path)])
    assert until(lambda: w.duration > 0 and not w.idle), "видео не открылось"
    w.player.set("pause", True)
    wait(200)


def seek(w, t):
    w.player.seek_to(t)
    assert until(lambda: abs(w.now() - t) < 0.1), f"не перемотали на {t}"


def test_natural_sort():
    names = ["12.mp4", "2.mp4", "1.mp4", "bla.mp4"]
    assert sorted(names, key=natural_key) == ["1.mp4", "2.mp4", "12.mp4", "bla.mp4"]


def test_open_and_switch_by_folder(make_window, media):
    w = make_window()
    open_video(w, media / "2.mp4")
    assert w.bar.prev_file.isEnabled() and w.bar.next_file.isEnabled()
    w.switch_file(+1)
    assert until(lambda: Path(w.current_path or "").name == "12.mp4")
    w.switch_file(-1)
    assert until(lambda: Path(w.current_path or "").name == "2.mp4")
    w.switch_file(-1)
    assert until(lambda: Path(w.current_path or "").name == "1.mp4")


def test_play_after_end_restarts(make_window, media):
    w = make_window()
    open_video(w, media / "1.mp4")
    seek(w, w.duration - 0.3)
    w.player.set("pause", False)
    assert until(lambda: w.player.get("pause"), 5000), "в конце видео должна встать пауза"
    w.toggle_pause()
    assert until(lambda: not w.player.get("pause") and w.now() < 2), "Play в конце начинает сначала"


def test_zoom_to_clip_plays_only_the_clip(make_window, media):
    """Zoom to clip: воспроизведение не выходит за In / Out."""
    w = make_window()
    open_video(w, media / "1.mp4")
    seek(w, 2.0)
    w.mark_in()
    seek(w, 4.0)
    w.mark_out()
    w.toggle_zoom()
    assert w.edit_state.zoom == (w.edit_state.trim_in, w.edit_state.trim_out)
    assert until(lambda: abs(w.now() - 2.0) < 0.1 or 2.0 <= w.now() <= 4.0)

    # доиграли до Out — пауза ровно на Out, дальше не идёт
    seek(w, 3.5)
    w.player.set("pause", False)
    assert until(lambda: w.player.get("pause"), 5000), "на Out должна встать пауза"
    assert until(lambda: abs(w.now() - 4.0) < 0.06), w.now()
    wait(400)
    assert abs(w.now() - 4.0) < 0.06 and w.player.get("pause")

    # Play на конце отрезка — снова с In
    w.toggle_pause()
    assert until(lambda: not w.player.get("pause") and 2.0 - 0.05 <= w.now() < 3.0), w.now()
    w.player.set("pause", True)

    # перемотка стрелкой за край — на край
    w.player.seek_to(6.0)
    assert until(lambda: abs(w.now() - 4.0) < 0.06), w.now()
    w.player.seek_to(0.5)
    assert until(lambda: abs(w.now() - 2.0) < 0.06), w.now()

    # Out сдвинули внутрь отрезка — граница уже по нему
    seek(w, 3.0)
    w.mark_out()
    seek(w, 2.6)
    w.player.set("pause", False)
    assert until(lambda: w.player.get("pause"), 5000)
    assert until(lambda: abs(w.now() - 3.0) < 0.06), w.now()

    # «Show all» — ограничение снято, видео играет дальше Out
    w.toggle_zoom()  # deeper -> к новому отрезку 2–3
    assert w.edit_state.zoom == (w.edit_state.trim_in, 3.0)
    w.toggle_zoom()  # out
    assert w.edit_state.zoom is None
    w.player.set("pause", False)
    assert until(lambda: w.now() > 3.3, 5000), "без приближения играет дальше"


def test_close_video_returns_to_home(make_window, media):
    w = make_window()
    open_video(w, media / "1.mp4")
    w.close_video()
    assert until(lambda: w.idle)
    assert w.stack.currentWidget() is w.placeholder


def test_end_jitter_goes_to_the_log(make_window, media, caplog):
    """Позиция у конца скачет туда-сюда — в журнал попадает, кто перематывал."""
    import logging

    w = make_window()
    open_video(w, media / "1.mp4")
    d = w.duration
    with caplog.at_level(logging.WARNING, logger="silven.playback"):
        # обычный конец видео — в журнал ничего
        seek(w, d - 1.0)
        w.player.set("pause", False)
        assert until(lambda: w.player.get("pause"), 5000)
        wait(300)
        assert not [r for r in caplog.records if "jitter" in r.getMessage()]
        # скачет: туда-сюда у конца
        w.player.seek_to(d - 0.2)
        for i in range(14):
            w._watch_end_jitter(d - 0.1 if i % 2 else d - 0.3)
        w._watch_end_jitter(d - 0.1)
    found = [r.getMessage() for r in caplog.records if "jitter" in r.getMessage()]
    assert len(found) == 1, "один раз на файл"
    assert "1.mp4" in found[0] and "test_end_jitter_goes_to_the_log" in found[0]
