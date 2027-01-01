"""Полный экран: панели переезжают в отдельное прозрачное окно и обратно."""
from conftest import until, wait
from test_player import open_video


def test_fullscreen_hud_roundtrip(make_window, media):
    w = make_window()
    w.cfg.set("animations", False)
    open_video(w, media / "1.mp4")
    w.enter_fullscreen()
    wait(300)
    assert w.bottom.parentWidget() is w.fullscreen.hud_win
    assert not w._hud_shown()
    w._show_bar_temporarily()
    assert w._hud_shown()
    assert w.fullscreen.hud_win.width() >= 300 and w.fullscreen.hud_win.height() > 40
    w.exit_fullscreen()
    wait(300)
    assert w.bottom.parentWidget() is w.central
    assert not w._hud_shown()
    assert until(lambda: w.bottom.isVisible())


def test_hud_fades_with_animation(make_window, media):
    w = make_window()
    w.cfg.set("animations", True)
    open_video(w, media / "1.mp4")
    w.enter_fullscreen()
    wait(300)
    w._show_bar_temporarily()
    assert w._hud_shown()
    assert until(lambda: w.fullscreen.hud_win.windowOpacity() > 0.99, 2000)
    w._animate_hud(False)
    assert until(lambda: not w._hud_shown(), 2000)
    assert w.fullscreen.hud_win.windowOpacity() == 1.0  # после скрытия прозрачность сброшена
    w.exit_fullscreen()



def _edit_fits(w, width):
    """Высота панели монтажа ровно под её ряды карточек при этой ширине."""
    return w.edit.minimumHeight() == w.edit.heightForWidth(width)


def test_edit_panel_height_follows_layout_into_fullscreen(make_window, media):
    """Окно другой ширины, чем полоса в полном экране: карточки встают в другое число
    рядов — высота панели должна пересчитаться, без пустого места и без обрезки."""
    from PySide6.QtWidgets import QApplication

    w = make_window()
    w.cfg.set("animations", False)
    open_video(w, media / "1.mp4")
    w.toggle_edit()
    screen_w = QApplication.primaryScreen().geometry().width()
    for window_w in (560, screen_w + 900):  # уже и шире, чем полоса в полном экране
        w.resize(window_w, 760)
        wait(200)
        w._fit_min_height()
        windowed_rows_h = w.edit.minimumHeight()
        w.enter_fullscreen()
        wait(200)
        w._show_bar_temporarily()
        wait(100)
        hud_w = w.fullscreen.hud_win.width()
        assert _edit_fits(w, hud_w), (window_w, windowed_rows_h, w.edit.minimumHeight(),
                                      w.edit.heightForWidth(hud_w))
        assert w.fullscreen.hud_win.height() >= w.edit.heightForWidth(hud_w)
        w.exit_fullscreen()
        wait(200)
        assert _edit_fits(w, w.central.width()), "после выхода — снова по ширине окна"
