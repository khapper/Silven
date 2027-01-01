"""Обрезка (In / Out, ‹ ›) не запутывается от случайных нажатий, и приближение
полосы (Zoom to clip) всегда соответствует отрезку."""
import random

import pytest
from conftest import until, wait
from test_player import open_video, seek


@pytest.fixture
def w(make_window, media):
    win = make_window()
    open_video(win, media / "1.mp4")
    win._show_edit()
    win.osd_log = []
    real = win.player.osd
    win.player.osd = lambda text, ms=1200: (win.osd_log.append(text), real(text, ms))
    return win


def test_in_after_out_drops_out_and_says_so(w):
    seek(w, 3.0); w.mark_out()
    seek(w, 5.0); w.mark_in()
    assert w.edit_state.trim_out is None and round(w.edit_state.trim_in, 1) == 5.0
    assert "Out removed" in w.osd_log[-1]
    seek(w, 2.0); w.mark_out()
    assert w.edit_state.trim_in is None and round(w.edit_state.trim_out, 1) == 2.0
    assert "In removed" in w.osd_log[-1]


def test_empty_clip_is_refused(w, monkeypatch):
    monkeypatch.setattr(w, "now", lambda: 0.0)  # Out на самом первом мгновении
    w.mark_out()
    assert w.edit_state.trim_out is None and not w._has_edits() and not w.edit_state.history
    assert "very start" in w.osd_log[-1]
    monkeypatch.setattr(w, "now", lambda: w.duration)  # In в самом конце
    w.mark_in()
    assert w.edit_state.trim_in is None and not w.edit_state.history
    assert "very end" in w.osd_log[-1]
    # на последнем кадре — можно: клип из одного кадра
    monkeypatch.setattr(w, "now", lambda: w.duration - 1 / 30)
    w.mark_in()
    assert w.edit_state.trim_in == pytest.approx(w.duration - 1 / 30)


def test_points_at_the_edges_are_not_edits(w):
    """In в самом начале / Out в самом конце — то же, что не задано."""
    w.nudge_point("in", -1)    # ‹ у незаданного начала — уже край
    w.nudge_point("out", +1)   # › у незаданного конца — уже край
    assert (w.edit_state.trim_in, w.edit_state.trim_out) == (None, None)
    assert not w._has_edits() and not w.edit_state.history
    w.nudge_point("in", +1)
    assert w.edit_state.trim_in == pytest.approx(1 / 30, abs=1e-3)
    w.nudge_point("in", -1)    # вернули в начало — правки нет
    assert w.edit_state.trim_in is None and not w._has_edits()


def test_nudge_does_not_pass_the_other_point(w):
    seek(w, 2.0); w.mark_in()
    seek(w, 2.1); w.mark_out()
    w.nudge_point("in", +1)
    w.nudge_point("in", +1)
    w.nudge_point("in", +1)  # дальше нельзя: клип не короче кадра
    assert w.edit_state.trim_out - w.edit_state.trim_in == pytest.approx(1 / 30, abs=1e-3)
    assert "can’t go past Out" in w.osd_log[-1]
    # плеер стоит на точке, а не там, куда её не пустили
    assert until(lambda: abs(w.now() - w.edit_state.trim_in) < 0.05), (w.now(), w.edit_state.trim_in)


def test_undo_skips_steps_that_changed_nothing(w):
    seek(w, 2.0); w.mark_in()
    seek(w, 4.0); w.mark_out()
    w.mark_out()  # ещё раз на том же месте — ничего не изменилось
    w.mark_out()
    w.undo()
    assert w.edit_state.trim_out is None and w.edit_state.trim_in is not None, "Ctrl+Z отменил реальный шаг"


def test_zoom_follows_the_clip(w):
    seek(w, 2.0); w.mark_in()
    seek(w, 4.0); w.mark_out()
    w.toggle_zoom()
    assert w.edit_state.zoom == (w.edit_state.trim_in, w.edit_state.trim_out)
    seek(w, 3.0); w.mark_out()
    assert w.edit_state.zoom[1] == pytest.approx(4.0, abs=0.05), "сузили отрезок — рамки те же (Zoom in more)"
    w.undo()  # Out снова 4.0 — рамки те же
    assert w.edit_state.trim_out == pytest.approx(4.0, abs=0.05) and w.edit_state.zoom == (w.edit_state.trim_in, w.edit_state.trim_out)
    w.undo()  # Ctrl+Z отменяет и W: полоса снова показывает всё видео
    assert w.edit_state.zoom is None and w.bar._view is None
    w.undo()  # Out убран совсем
    assert w.edit_state.trim_out is None
    w.toggle_zoom()  # In остался — приблизить снова можно
    assert w.edit_state.zoom == (w.edit_state.trim_in, w.duration)
    w.revert_all()  # отрезка нет — приближение снято, плеер больше не держит
    assert w.edit_state.zoom is None and w.bar._view is None
    w.player.set("pause", False)
    assert until(lambda: w.now() > 4.3, 5000)


@pytest.mark.slow
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_clicks_keep_trim_consistent(w, seed):
    rnd = random.Random(seed)
    frame = 1 / 30
    for step in range(45):
        act = rnd.choice(["in", "out", "nin-", "nin+", "nout-", "nout+", "undo", "seek",
                          "seek", "zoom", "revert", "jin", "jout"])
        if act == "in":
            w.mark_in()
        elif act == "out":
            w.mark_out()
        elif act.startswith("n"):
            w.nudge_point("in" if "in" in act else "out", -1 if act.endswith("-") else 1)
        elif act == "undo":
            w.undo()
        elif act == "seek":
            w.player.seek_to(round(rnd.uniform(0, w.duration), 2))
            wait(150)
        elif act == "zoom":
            w.toggle_zoom()
        elif act == "revert":
            w.revert_all()
        elif act == "jin":
            w.edit.jump_to_trim("in")
        else:
            w.edit.jump_to_trim("out")
        wait(30)
        ti, to, d = w.edit_state.trim_in, w.edit_state.trim_out, w.duration
        a = ti if ti is not None else 0.0
        b = to if to is not None else d
        where = f"seed {seed} step {step} {act}: in={ti} out={to} zoom={w.edit_state.zoom}"
        assert ti is None or 1e-3 < ti < d, where
        assert to is None or 0 < to < d - 1e-3, where
        assert b - a >= frame - 1e-6, where
        if w.edit_state.zoom is None:
            continue
        assert ti is not None or to is not None, where
        assert w.edit_state.zoom[0] <= a + 1e-9 and w.edit_state.zoom[1] >= b - 1e-9, where
