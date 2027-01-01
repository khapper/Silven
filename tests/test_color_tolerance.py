"""Регрессионные тесты переработки Tolerance (0–255), метрик PhotoCraft, AA, прозрачности и опций инструментов."""
from __future__ import annotations

from threading import Event

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage

from conftest import until


def _solid_image(w: int, h: int, color: QColor, fmt=QImage.Format_RGBA8888) -> QImage:
    img = QImage(w, h, fmt)
    img.fill(color)
    return img


def _row_image(pixels: list[tuple[int, int, int, int]], fmt=QImage.Format_RGBA8888) -> QImage:
    img = QImage(len(pixels), 1, fmt)
    for x, (r, g, b, a) in enumerate(pixels):
        img.setPixelColor(x, 0, QColor(r, g, b, a))
    return img


def _scalar_distance(p: tuple[int, int, int, int], s: tuple[int, int, int, int], metric: str) -> int:
    d = [p[c] - s[c] for c in range(3)]
    largest = max(abs(v) for v in d)
    if metric == "largest_channel" or p[3] != 255 or s[3] != 255:
        return largest
    if metric == "spread":
        return max(0, *d) - min(0, *d)
    # halved_pairs (Rust div_euclid(2) == Python // 2)
    def half(c, i, j):
        return (c[i] - c[j]) // 2

    pairs = max(abs(half(p, i, j) - half(s, i, j)) for i, j in ((0, 1), (1, 2), (2, 0)))
    return max(largest, 2 * pairs)


def test_color_distance_metrics_match_photocraft_reference(qapp):
    """Проверка LARGEST_CHANNEL, SPREAD, HALVED_PAIRS и эталонного списка AT_32 (#17739) через Rust DLL."""
    import ctypes as ct
    from threading import Event
    from PySide6.QtGui import QImage
    from silven.photo_algorithms._native import img_lib, make_stop_cb
    from silven.photo_algorithms.edges import ColorDistance

    seed = (100, 100, 100, 255)
    # Из PhotoCraft crates/algo/src/paint_bucket_colour_distance_tests.rs
    at_32 = [
        ((132, 68, 100, 255), False),
        ((120, 80, 100, 255), False),
        ((116, 100, 83, 255), False),
        ((100, 83, 116, 255), False),
        ((132, 100, 99, 255), False),
        ((116, 83, 100, 255), True),
        ((100, 116, 83, 255), True),
        ((84, 100, 117, 255), True),
        ((132, 99, 100, 255), True),
        ((120, 120, 120, 255), True),
        ((132, 132, 132, 255), True),
        ((101, 99, 100, 255), True),
    ]
    extras = [
        (0, 0, 0, 255),
        (255, 255, 255, 255),
        (255, 0, 128, 255),
        (132, 68, 100, 128),
    ]
    all_px = [seed] + [p for p, _ in at_32] + extras
    w = len(all_px)
    raw = bytes(c for px in all_px for c in px)
    src = (ct.c_ubyte * len(raw)).from_buffer_copy(raw)
    out = (ct.c_ubyte * w)()
    stop = make_stop_cb(Event())
    metric_code = {
        ColorDistance.LARGEST_CHANNEL: 0,
        ColorDistance.SPREAD: 1,
        ColorDistance.HALVED_PAIRS: 2,
    }

    for metric in ColorDistance:
        for i, px in enumerate(all_px[1:], start=1):
            want = _scalar_distance(px, seed, metric.value)
            for tol in (0, 32, 64, 128, 255):
                out_ok = img_lib().silven_color_mask(
                    w, 1, src, w * 4, 0, 0, float(tol),
                    0, 0, metric_code[metric], 0, 0, 0, 1, 1,
                    None, 0, out, w, stop,
                )
                assert out_ok == 1
                expected = (want <= tol) and (abs(px[3] - seed[3]) <= tol)
                assert (out[i] == 255) == expected, f"{metric} px={px} tol={tol} want={want} got={out[i]}"

    # Проверка exact match AT_32 для HALVED_PAIRS при допуске 32
    img_lib().silven_color_mask(
        w, 1, src, w * 4, 0, 0, 32.0,
        0, 0, metric_code[ColorDistance.HALVED_PAIRS], 0, 0, 0, 1, 1,
        None, 0, out, w, stop,
    )
    for i, (px, expected_fill) in enumerate(at_32, start=1):
        assert (out[i] == 255) == expected_fill, f"AT_32 mismatch at {px}: mask={out[i]}"

    # Для полупрозрачного пикселя SPREAD и HALVED_PAIRS откатываются к LARGEST_CHANNEL
    semi_raw = bytes([100, 100, 100, 255, 132, 68, 100, 128])
    semi_src = (ct.c_ubyte * len(semi_raw)).from_buffer_copy(semi_raw)
    semi_out = (ct.c_ubyte * 2)()
    for metric in ColorDistance:
        img_lib().silven_color_mask(
            2, 1, semi_src, 8, 0, 0, 127.0,
            0, 0, metric_code[metric], 1, 0, 0, 1, 1,
            None, 0, semi_out, 2, stop,
        )
        assert semi_out[1] == 255, metric
        img_lib().silven_color_mask(
            2, 1, semi_src, 8, 0, 0, 31.0,
            0, 0, metric_code[metric], 1, 0, 0, 1, 1,
            None, 0, semi_out, 2, stop,
        )
        assert semi_out[1] == 0, metric

    # Нечётные seed и допуски для HALVED_PAIRS (округление вниз)
    odd_seed = (101, 100, 100, 255)
    odd_list = [odd_seed, (101, 100, 100, 255), (100, 100, 100, 255), (101, 101, 100, 255), (102, 100, 100, 255)]
    odd_raw = bytes(c for px in odd_list for c in px)
    odd_src = (ct.c_ubyte * len(odd_raw)).from_buffer_copy(odd_raw)
    odd_out = (ct.c_ubyte * len(odd_list))()
    for tol in (0, 1, 2, 3, 4):
        img_lib().silven_color_mask(
            len(odd_list), 1, odd_src, len(odd_list) * 4, 0, 0, float(tol),
            0, 0, metric_code[ColorDistance.HALVED_PAIRS], 0, 0, 0, 1, 1,
            None, 0, odd_out, len(odd_list), stop,
        )
        for idx, px in enumerate(odd_list[1:], start=1):
            want = _scalar_distance(px, odd_seed, "halved_pairs") <= tol
            assert (odd_out[idx] == 255) == want, f"odd px={px} tol={tol}"


def test_wand_bound_and_tolerance_monotonicity(qapp):
    """Проверка WandBound.AT_MOST / BELOW и монотонности расширения маски по шкале 0–255."""
    from silven.photo_algorithms.edges import WandBound, erase_background, wand_max_diff, wand_selection

    assert wand_max_diff(0, WandBound.AT_MOST) == 0
    assert wand_max_diff(32, WandBound.AT_MOST) == 32
    assert wand_max_diff(255, WandBound.AT_MOST) == 255
    assert wand_max_diff(0, WandBound.BELOW) == 0
    assert wand_max_diff(1, WandBound.BELOW) == 0
    assert wand_max_diff(5, WandBound.BELOW) == 4
    assert wand_max_diff(32, WandBound.BELOW) == 31
    assert wand_max_diff(255, WandBound.BELOW) == 254

    ramp = _row_image([(v, v, v, 255) for v in range(256)])
    tolerances = (0, 1, 2, 5, 10, 16, 32, 64, 100, 128, 192, 254, 255)
    prev_count = 0
    for tol in tolerances:
        out = erase_background(ramp, QPoint(127, 0), tol, anti_alias=False, contiguous=True)
        count = sum(1 for x in range(256) if out.pixelColor(x, 0).alpha() == 0)
        want = min(255, 127 + tol) - max(0, 127 - tol) + 1
        assert count == want, f"tol={tol}: got {count}, want {want}"
        assert count >= prev_count
        prev_count = count

    # WandBound.BELOW на tol=5 оставляет 0..=4 (ширина 9 вокруг 127)
    p = wand_selection(ramp, QPoint(127, 0), 5, cancel=Event(), bound=WandBound.BELOW)
    assert p.contains(QPointF(123.5, 0.5)) and p.contains(QPointF(131.5, 0.5))
    assert not p.contains(QPointF(122.5, 0.5)) and not p.contains(QPointF(132.5, 0.5))


def test_antialias_fringe_constants_and_problem_scenario(qapp):
    """Эталонные значения #11776 (251, 249, 110, 0), независимость AA от tol=0 и сценарий 255 vs 155."""
    import numpy as np
    from silven.photo_algorithms.edges import erase_background, fringe_coverage

    over = np.array([3, 5, 123, 216, 255], dtype=np.int32)
    alpha = np.full_like(over, 255)
    assert fringe_coverage(over, alpha, np).tolist() == [251, 249, 110, 0, 0]

    # Сценарий из раздела 15.4: белый фон RGB(255,255,255) рядом с серым объектом RGB(155,155,155).
    img = _solid_image(12, 4, QColor(255, 255, 255, 255))
    for y in range(4):
        for x in range(6, 12):
            img.setPixelColor(x, y, QColor(155, 155, 155, 255))

    # AA выключен: первый серый пиксель строго 255 до tol=99 и 0 при tol=100.
    for tol, want_a in ((0, 255), (32, 255), (99, 255), (100, 0)):
        out = erase_background(img, QPoint(2, 1), tol, anti_alias=False)
        assert out.pixelColor(6, 1).alpha() == want_a, f"AA=False tol={tol}"
        assert out.pixelColor(7, 1).alpha() == want_a

    # AA включён: работает уже при tol=0, ограничен однопиксельной каймой.
    for tol in (0, 32, 64, 99, 100):
        out = erase_background(img, QPoint(2, 1), tol, anti_alias=True)
        first = out.pixelColor(6, 1).alpha()
        second = out.pixelColor(7, 1).alpha()
        if tol < 100:
            cov = int(((max(216 - (100 - tol), 0) * 255) + 108) // 216)
            assert first == 255 - cov, f"AA=True tol={tol}: got {first}, want {255 - cov}"
            assert second == 255, f"AA=True tol={tol}: fringe leaked to second pixel"
        else:
            assert first == 0 and second == 0


def test_paint_bucket_transparent_seed_and_alpha_edge_tests(qapp):
    """Адаптация paint_bucket_transparent_seed_tests.rs и paint_bucket_alpha_edge_tests.rs."""
    from silven.photo_algorithms.edges import MatchRule, flood_fill

    green = QColor(0, 255, 0, 255)
    # 1. Прозрачный seed с разным скрытым RGB заливает только alpha==0 при любом допуске.
    img = _row_image([(10, 20, 30, 0), (200, 100, 50, 0), (0, 0, 0, 40), (0, 0, 0, 255)])
    for tol in (0, 32, 255):
        out = flood_fill(img, QPoint(0, 0), green, tol, anti_alias=False, contiguous=True)
        assert out.pixelColor(0, 0) == green
        assert out.pixelColor(1, 0) == green
        assert out.pixelColor(2, 0).alpha() == 40
        assert out.pixelColor(3, 0).alpha() == 255

    # 2. Край на границе прозрачного фона (PhotoCraft #12528): одинаково при tol=0 и tol=32.
    expected_edges = [
        (40, (0, 248, 0, 221)),
        (112, (0, 190, 0, 192)),
        (197, (0, 70, 0, 210)),
        (253, (0, 2, 0, 253)),
    ]
    for edge_a, want_rgba in expected_edges:
        row = [(0, 0, 0, 0)] * 4 + [(0, 0, 0, edge_a)] + [(0, 0, 0, 255)] * 3
        src = _row_image(row)
        for tol in (0, 32):
            aa_on = flood_fill(src, QPoint(1, 0), green, tol, anti_alias=True, contiguous=True).convertToFormat(QImage.Format_RGBA8888)
            got = aa_on.pixelColor(4, 0)
            got_t = (got.red(), got.green(), got.blue(), got.alpha())
            assert all(abs(g - w) <= 2 for g, w in zip(got_t, want_rgba)), f"edge_a={edge_a} tol={tol}: {got_t} vs {want_rgba}"
            assert aa_on.pixelColor(5, 0).alpha() == 255

            aa_off = flood_fill(src, QPoint(1, 0), green, tol, anti_alias=False, contiguous=True)
            assert aa_off.pixelColor(4, 0).alpha() == edge_a

    # 3. Полупрозрачный seed (BucketAlpha::Visible): совпадает с любой ненулевой альфой в пределах RGB tolerance.
    semi = _row_image([(0, 0, 0, 40), (0, 0, 0, 112), (20, 20, 20, 253), (0, 0, 0, 0)])
    out_vis = flood_fill(semi, QPoint(0, 0), green, 32, anti_alias=False, contiguous=True)
    for x in (0, 1, 2):
        assert out_vis.pixelColor(x, 0) == green
    assert out_vis.pixelColor(3, 0).alpha() == 0

    # 4. BUCKET_BAND оставляет старую полосу альфы (для регрессионного сравнения).
    band_img = _row_image([(100, 100, 100, 40), (120, 120, 120, 197), (100, 100, 100, 253)])
    out_band = flood_fill(band_img, QPoint(0, 0), green, 32, anti_alias=False, contiguous=False, rule=MatchRule.BUCKET_BAND)
    assert out_band.pixelColor(0, 0) == green
    assert out_band.pixelColor(1, 0).alpha() == 197
    assert out_band.pixelColor(2, 0) == green

    # 5. Premultiplied формат обрабатывается без искажения RGB на полупрозрачных пикселях.
    pm = _row_image([(200, 100, 50, 128), (200, 100, 50, 128)], fmt=QImage.Format_ARGB32_Premultiplied)
    out_pm = flood_fill(pm, QPoint(0, 0), green, 0, anti_alias=False, contiguous=False)
    assert out_pm.pixelColor(1, 0) == green


def test_magic_erase_opacity_and_legacy_erase_color_scale(qapp):
    """Magic Erase Opacity (PhotoCraft #18069: 50% -> 128/255) и шкала 0–255 в magic_erase.py."""
    from silven.photo_algorithms.edges import erase_background
    from silven.photo_algorithms.magic_erase import erase_color

    img = _solid_image(10, 10, QColor(255, 0, 0, 255))
    cur = img
    for want_alpha in (127, 63, 31):
        cur = erase_background(cur, QPoint(1, 1), 0, opacity=0.5, anti_alias=False)
        assert cur.pixelColor(5, 5).alpha() == want_alpha

    # Легаси erase_color теперь линеен 0–255.
    split = _row_image([(255, 255, 255, 255), (105, 105, 105, 255)])
    assert erase_color(split, QPoint(0, 0), 149).pixelColor(1, 0).alpha() == 255
    assert erase_color(split, QPoint(0, 0), 150).pixelColor(1, 0).alpha() == 0


def test_per_tool_options_ui_and_fill_live_preview(photo_app, media, qapp):
    """Раздельная память параметров по инструментам, скрытие AA для Wand, живой Fill и L1+2."""
    photo_app.open([str(next((media / "photos").iterdir()))])
    w = photo_app.windows[0]
    v = w.view
    assert until(lambda: not v.image.isNull())
    w.resize(1150, 700)

    v.image = _solid_image(80, 60, QColor(255, 255, 255, 255), fmt=QImage.Format_ARGB32_Premultiplied)
    for y in range(60):
        for x in range(40, 80):
            v.image.setPixelColor(x, y, QColor(155, 155, 155, 255))
    v.toggle_editor(True)
    bar = w.edit_bar
    r = v.regions

    # Проверка дефолтов и диапазона 0..255
    v.set_tool("magic_erase")
    assert r.tolerance == 32 and r.anti_alias is True and r.erase_opacity == 100
    assert bar.size_slider.maximum() == 255 and bar.size_lbl.text() == "Tol. 32"
    assert bar.aa_btn.isVisible() and bar.aa_btn.isChecked()
    assert bar.erase_opacity_lbl.isVisible()

    # Меняем параметры для Magic Erase
    r.set_tolerance(48)
    bar.aa_btn.setChecked(False)
    r.set_erase_opacity(50)
    bar.all_scope_btn.click()

    # Переключаем на Magic Wand: свои дефолты, AA и Sample Size видны!
    v.set_tool("magic_wand")
    qapp.processEvents()
    assert r.tolerance == 32 and r.contiguous is True and r.anti_alias is True and r.sample_size == 1
    assert bar.aa_btn.isVisible() and bar.aa_btn.isChecked()
    assert bar.sample_size_btn.isVisible() and bar.sample_size_btn.text() == "1×1"
    assert not bar.erase_opacity_lbl.isVisible()
    bar.sample_size_btn.click()
    assert r.sample_size == 3 and bar.sample_size_btn.text() == "3×3"
    bar.sample_size_btn.click()
    assert r.sample_size == 5 and bar.sample_size_btn.text() == "5×5"
    bar.sample_size_btn.click()
    assert r.sample_size == 1 and bar.sample_size_btn.text() == "1×1"
    r.set_tolerance(12)

    # Колёсико на подписи меняет допуск строго на 1
    bar.size_lbl.wheel_step.emit(1)
    assert r.tolerance == 13

    # Возвращаемся к Magic Erase: всё сохранено
    v.set_tool("magic_erase")
    qapp.processEvents()
    assert r.tolerance == 48 and r.anti_alias is False and r.erase_opacity == 50 and r.contiguous is False

    # Fill — живой предпросмотр, Enter/Esc и авто-фиксация при клике по новой области
    v.set_tool("fill")
    v.set_brush_color(QColor(0, 120, 255))
    r.press(QPointF(5, 5))
    assert until(lambda: not r.preview.isNull())
    assert bar._apply_preview.isVisible() and bar._apply_preview.isEnabled()
    assert v.image.pixelColor(5, 5) == QColor(255, 255, 255, 255)
    assert not v.editor.can_undo()

    # Переключение AA пересчитывает превью и не создаёт шаг Undo
    bar.aa_btn.setChecked(False)
    assert until(lambda: not r.preview.isNull())
    assert r.preview.pixelColor(40, 5) == QColor(155, 155, 155, 255)
    assert not v.editor.can_undo()

    # Клик по второй области автоматически фиксирует первую заливку
    r.press(QPointF(50, 5))
    assert v.image.pixelColor(5, 5) == QColor(0, 120, 255, 255)
    assert v.editor.can_undo()
    assert until(lambda: not r.preview.isNull())
    assert v.handle_key("ESC")
    assert v.image.pixelColor(50, 5) == QColor(155, 155, 155, 255)


def test_sample_all_layers_and_tight_toolbar_all_color_tools(photo_app, media, qapp):
    """Sample All Layers (Base + Layer 2) и проверка компактности панели 420x310 для всех 4 инструментов."""
    photo_app.open([str(next((media / "photos").iterdir()))])
    w = photo_app.windows[0]
    v = w.view
    assert until(lambda: not v.image.isNull())
    v.image = _solid_image(100, 100, QColor(255, 255, 255, 255), fmt=QImage.Format_ARGB32_Premultiplied)
    v.toggle_editor(True)

    # Layer 2 — красный квадрат в центре
    ov = _solid_image(100, 100, QColor(255, 0, 0, 255), fmt=QImage.Format_ARGB32_Premultiplied)
    ov_transparent = _solid_image(100, 100, QColor(0, 0, 0, 0), fmt=QImage.Format_ARGB32_Premultiplied)
    for y in range(30, 70):
        for x in range(30, 70):
            ov_transparent.setPixelColor(x, y, ov.pixelColor(x, y))
    assert v.add_overlay_image(ov_transparent)
    v.set_active_layer("base")
    v.set_tool("magic_erase")
    bar = w.edit_bar
    r = v.regions
    assert bar.sample_layers_btn.isVisible()
    assert bar.sample_layers_btn.width() >= bar.sample_layers_btn.fontMetrics().horizontalAdvance("L1+2") + 14
    assert bar.aa_btn.width() >= bar.aa_btn.fontMetrics().horizontalAdvance("AA") + 14

    # Без L1+2: белый базовый слой стирается полностью (красный квадрат на L2 не мешает).
    r.set_tolerance(0)
    r.press(QPointF(5, 5))
    assert until(lambda: not r.preview.isNull())
    assert r.preview.pixelColor(50, 50).alpha() == 0

    # С L1+2: красный квадрат на L2 выступает границей, центр базы НЕ стирается.
    bar.sample_layers_btn.setChecked(True)
    assert until(lambda: not r.preview.isNull())
    assert r.preview.pixelColor(5, 5).alpha() == 0
    assert r.preview.pixelColor(50, 50).alpha() == 255

    # Компактное окно 420x310: ни один цветовой инструмент не выходит за рамки окна.
    w.resize(420, 310)
    qapp.processEvents()
    w.bar_autohide.place_bar()
    for tool in ("magic_erase", "magic_recolor", "fill", "magic_wand"):
        v.set_tool(tool)
        qapp.processEvents()
        w.bar_autohide.place_bar()
        assert w.rect().contains(bar.geometry()), f"{tool}: {bar.geometry()} outside {w.rect()}"


def test_wand_soft_mask_photocraft_11776_and_sample_size(qapp):
    """PhotoCraft #11776 мягкая маска Magic Wand (251, 249, 110, 0) и Sample Size 3×3/5×5 (#11777)."""
    from silven.photo.editor import SelectionMask
    from silven.photo_algorithms.edges import wand_selection

    # Рампа 10 блоков (100, 105, ..., 145) шириной 10 px на белом фоне.
    w, h = 120, 30
    img = _solid_image(w, h, QColor(255, 255, 255, 255))
    for y in range(10, 20):
        for b in range(10):
            g = 100 + 5 * b
            for x in range(10 + 10 * b, 20 + 10 * b):
                img.setPixelColor(x, y, QColor(g, g, g, 255))

    ws = wand_selection(img, QPoint(12, 15), 32, cancel=Event(), contiguous=True, anti_alias=True, return_mask=True)
    sm = SelectionMask(ws.mask, ws.origin)
    assert sm.at(12, 15) == 255
    assert sm.at(79, 15) == 255
    assert sm.at(80, 15) == 251  # 3 уровня сверх порога 32
    assert sm.at(81, 15) == 0
    assert sm.at(25, 9) == 110  # белый фон (155 - 32 = 123 сверх порога)

    ws10 = wand_selection(img, QPoint(12, 15), 10, cancel=Event(), contiguous=True, anti_alias=True, return_mask=True)
    sm10 = SelectionMask(ws10.mask, ws10.origin)
    assert sm10.at(40, 15) == 249  # 5 уровней сверх порога 10

    ws_off = wand_selection(img, QPoint(12, 15), 32, cancel=Event(), contiguous=True, anti_alias=False, return_mask=True)
    sm_off = SelectionMask(ws_off.mask, ws_off.origin)
    assert not sm_off.has_partial()
    assert sm_off.at(80, 15) == 0

    # Sample Size 3×3: средний цвет окна 3×3 из 8 пикселей 100 и 1 пикселя 127 -> 103.
    noisy = _solid_image(10, 10, QColor(100, 100, 100, 255))
    noisy.setPixelColor(5, 5, QColor(127, 127, 127, 255))
    # При tol=10 кликнутый пиксель (127) далеко от среднего (103, dist=24 > 10) -> связное выделение пусто.
    empty_ws = wand_selection(noisy, QPoint(5, 5), 10, cancel=Event(), contiguous=True, sample_size=3, return_mask=True)
    assert empty_ws.isEmpty()
    # При tol=30 кликнутый пиксель входит (dist=24 <= 30), остальная область тоже (dist=3 <= 30).
    ok_ws = wand_selection(noisy, QPoint(5, 5), 30, cancel=Event(), contiguous=True, sample_size=3, return_mask=True)
    assert not ok_ws.isEmpty()


def test_soft_mask_all_selection_operations_and_layer2(qapp):
    """Интеграция SelectionMask: Copy, Cut, Delete, Erase Outside, Fill, Brush/Eraser/Restore, Move/Scale, Shift/Alt, Undo/Redo, Layer 2."""
    from silven.photo import PhotoView
    from silven.photo.editor import SelectionMask
    from silven.photo_algorithms.edges import wand_selection

    def _make_split():
        # Левая половина: белый (255), правая половина: серый (155). При tol=0 AA=True первый серый = 137/255.
        im = _solid_image(40, 20, QColor(255, 255, 255, 255), fmt=QImage.Format_ARGB32_Premultiplied)
        for y in range(20):
            for x in range(20, 40):
                im.setPixelColor(x, y, QColor(155, 155, 155, 255))
        return im

    want_cov = ((216 - 100) * 255 + 108) // 216  # 137

    v = PhotoView()
    try:
        v.resize(400, 400)
        v.image = _make_split()
        v.fit_view()
        v.toggle_editor(True)
        v.set_tool("magic_wand")
        r = v.regions
        r.set_tolerance(0)
        r.set_anti_alias(True)

        # Загружаем мягкое выделение через wand_selection(..., return_mask=True)
        ws = wand_selection(v.image, QPoint(5, 5), 0, cancel=Event(), anti_alias=True, return_mask=True)
        r.mask = SelectionMask(ws.mask, ws.origin)
        r.selection = ws.path
        r.state.frame = None
        r._select(ws.path, mask=SelectionMask(ws.mask, ws.origin))
        assert r.mask.at(5, 10) == 255
        assert r.mask.at(20, 10) == want_cov
        assert r.mask.at(21, 10) == 0

        # 1. Copy сохраняет частичное покрытие края (без двойного AA).
        copied = r.copy_selection()
        assert copied.pixelColor(5, 10).alpha() == 255
        assert copied.pixelColor(20, 10).alpha() == want_cov

        # 2. Delete (внутри) оставляет ровно (255 - want_cov) на пограничном пикселе.
        assert r.delete_selection(outside=False)
        assert v.image.pixelColor(5, 10).alpha() == 0
        assert v.image.pixelColor(20, 10).alpha() == 255 - want_cov
        assert v.image.pixelColor(21, 10).alpha() == 255
        assert v.undo_edit() and r.mask is not None and r.mask.at(20, 10) == want_cov

        # 3. Erase Outside оставляет ровно want_cov на пограничном пикселе.
        assert r.delete_selection(outside=True)
        assert v.image.pixelColor(5, 10).alpha() == 255
        assert v.image.pixelColor(20, 10).alpha() == want_cov
        assert v.image.pixelColor(21, 10).alpha() == 0
        assert v.undo_edit() and r.mask is not None and r.mask.at(20, 10) == want_cov

        # 4. Fill Selection смешивает цвет с весом want_cov / 255.
        assert r.fill_selection(QColor(0, 0, 255), opacity=1.0)
        assert v.image.pixelColor(5, 10) == QColor(0, 0, 255, 255)
        edge_blue = v.image.pixelColor(20, 10).blue()
        assert abs(edge_blue - round((155 * (255 - want_cov) + 255 * want_cov) / 255)) <= 2
        assert v.image.pixelColor(21, 10) == QColor(155, 155, 155, 255)
        assert v.undo_edit() and r.mask is not None

        # 5. Brush, Eraser и Restore уважают частичное покрытие мягкой маски.
        v.set_tool("eraser")
        v.set_brush_size(20)
        v.interaction.strokes.begin_erase(v.camera.to_screen(QPointF(20, 10)), Qt.NoModifier)
        v.interaction.finish_stroke()
        assert v.image.pixelColor(20, 10).alpha() == 255 - want_cov
        assert v.image.pixelColor(21, 10).alpha() == 255

        v.set_tool("restore")
        v.interaction.strokes.begin_erase(v.camera.to_screen(QPointF(20, 10)), Qt.NoModifier)
        v.interaction.finish_stroke()
        assert v.image.pixelColor(20, 10).alpha() > 255 - want_cov

        assert v.undo_edit() and v.undo_edit()
        v.set_tool("brush")
        v.set_brush_color(QColor(255, 0, 0))
        v.set_brush_size(20)
        v.interaction.strokes.begin_draw(v.camera.to_screen(QPointF(20, 10)))
        v.interaction.finish_stroke()
        assert v.image.pixelColor(20, 10).red() > 155
        assert v.image.pixelColor(21, 10) == QColor(155, 155, 155, 255)
        assert v.undo_edit()

        # 6. Move фрагмента сдвигает SelectionMask без размытия и откатывается по Undo.
        v.set_tool("magic_wand")
        r.press(QPointF(5, 10))
        r.move(QPointF(10, 10))
        r.release(QPointF(10, 10))
        assert r.mask is not None and r.mask.at(25, 10) == want_cov
        assert v.undo_edit() and r.mask is not None and r.mask.at(20, 10) == want_cov

        # 7. Boolean ops: Shift (Add = max) и Alt (Subtract = clamp(a - b, 0, 255)).
        hard_gray = QImage(4, 20, QImage.Format_Grayscale8)
        hard_gray.fill(100)
        r.state.previous_selection = r.selection
        r.state.previous_mask = r.mask.copy()
        r.state.combine = Qt.AltModifier
        r.state.apply_path(SelectionMask(hard_gray, QPoint(18, 0)).to_path(128), mask=SelectionMask(hard_gray, QPoint(18, 0)))
        assert r.mask.at(20, 10) == want_cov - 100
        assert r.mask.at(5, 10) == 255

        # 8. Layer 2: мягкая маска применяется только к активному слою.
        ov = _make_split()
        assert v.add_overlay_image(ov)
        v.set_active_layer("overlay")
        v.set_tool("magic_wand")
        r.set_tolerance(0)
        r.set_anti_alias(True)
        ws_ov = wand_selection(v.editor.overlay.image, QPoint(5, 5), 0, cancel=Event(), anti_alias=True, return_mask=True)
        r._select(ws_ov.path, mask=SelectionMask(ws_ov.mask, ws_ov.origin))
        assert r.delete_selection(outside=False)
        assert v.editor.overlay.image.pixelColor(20, 10).alpha() == 255 - want_cov
        assert v.image.pixelColor(5, 10) == QColor(255, 255, 255, 255)
    finally:
        v.deleteLater()


def test_distance_map_cache_parity_and_invalidation(qapp):
    """Кэш карты расстояний на крупных изображениях даёт побитово идентичный результат и сбрасывается."""
    import numpy as np
    from silven.photo_algorithms.edges import clear_distance_cache, erase_background

    w, h = 600, 600  # > 512*512 -> включает _DIST_CACHE
    arr = np.empty((h, w, 4), dtype=np.uint8)
    arr[..., 0] = np.linspace(0, 255, w, dtype=np.uint8)[None, :]
    arr[..., 1] = np.linspace(0, 255, h, dtype=np.uint8)[:, None]
    arr[..., 2] = 128
    arr[..., 3] = 255
    img = QImage(arr.data, w, h, w * 4, QImage.Format_RGBA8888).copy()

    clear_distance_cache()
    r1 = erase_background(img, QPoint(300, 300), 20, contiguous=False, anti_alias=True)
    r2 = erase_background(img, QPoint(300, 300), 40, contiguous=False, anti_alias=True)
    clear_distance_cache()
    r2_fresh = erase_background(img, QPoint(300, 300), 40, contiguous=False, anti_alias=True)
    assert r1 != r2
    assert r2 == r2_fresh

