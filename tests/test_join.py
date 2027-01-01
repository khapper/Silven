"""Склейка: куски с правками, целые файлы, фото, переходы, раздельные дорожки,
склейка без перекодирования, окно Join и правка куска в плеере."""
import re
import subprocess
import tempfile
from pathlib import Path

import pytest
from conftest import until
from PySide6.QtCore import QModelIndex
from PySide6.QtGui import QColor, QImage

from silven import join
from silven.export import Job
from test_player import open_video, seek


# --- тестовые файлы -----------------------------------------------------------------
def _make(ffmpeg, path, size="320x240", rate=30, dur=3, tracks=1, extra=()):
    cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={dur}"]
    for k in range(tracks):
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={440 * (k + 1)}:duration={dur}"]
    cmd += ["-map", "0"] + [x for k in range(tracks) for x in ("-map", str(k + 1))]
    for k in range(tracks):
        name = ["Game", "Mic", "Discord"][k]
        cmd += [f"-metadata:s:a:{k}", f"title={name}", f"-metadata:s:a:{k}", f"handler_name={name}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
            *extra, str(path)]
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture(scope="module")
def clips(ffmpeg, tmp_path_factory):
    d = tmp_path_factory.mktemp("join")
    a = _make(ffmpeg, d / "a.mp4", tracks=2, dur=4)
    a2 = _make(ffmpeg, d / "a2.mp4", tracks=2, dur=3)
    v = _make(ffmpeg, d / "vertical.mp4", size="180x320", dur=3)
    mute = _make(ffmpeg, d / "mute.mp4", tracks=0, dur=2)
    same1 = _make(ffmpeg, d / "same1.mp4", dur=2)
    same2 = _make(ffmpeg, d / "same2.mp4", dur=3)
    rot = d / "rot.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-y", "-display_rotation", "90", "-i", str(same1),
                    "-c", "copy", str(rot)], check=True)
    img = QImage(400, 300, QImage.Format_RGB32)
    img.fill(QColor("#3050a0"))
    img.save(str(d / "photo.png"))
    return dict(a=a, a2=a2, v=v, mute=mute, same1=same1, same2=same2, rot=rot, photo=d / "photo.png")


def _info(ffmpeg, path):
    out = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    size = re.search(r"Video: .*?(\d{2,5})x(\d{2,5})", out)
    return dur, (int(size[1]), int(size[2])), out


def _run(pl):
    wd = tempfile.mkdtemp()
    for cmd in pl.commands:
        r = subprocess.run(cmd, cwd=wd, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-1500:]


def _out(tmp_path, name="out.mp4", **kw):
    return Job(src="", dst=str(tmp_path / name), start=0, end=0, **kw)


# --- что за файл ----------------------------------------------------------------------
def test_probe(ffmpeg, clips):
    info = join.probe(ffmpeg, str(clips["a"]))
    assert info["size"] == [320, 240] and abs(info["fps"] - 30) < 0.1 and abs(info["duration"] - 4) < 0.1
    assert [a["title"] for a in info["audio"]] == ["Game", "Mic"]
    assert join.probe(ffmpeg, str(clips["rot"]))["size"] == [240, 320], "поворот с телефона"
    assert join.probe(ffmpeg, str(clips["mute"]))["audio"] == []
    assert join.probe(ffmpeg, str(clips["same1"]))["signature"] == \
        join.probe(ffmpeg, str(clips["same2"]))["signature"]
    assert join.probe(ffmpeg, str(clips["same1"]))["signature"] != \
        join.probe(ffmpeg, str(clips["v"]))["signature"]
    with pytest.raises(ValueError):
        join.probe(ffmpeg, str(clips["photo"]).replace(".png", ".nope"))


def test_save_and_load(tmp_path, clips):
    p = join.JoinPiece(kind="video", path=str(clips["a"]), start=1, end=3, cuts=[[1.5, 2]],
                       slows=[[2, 2.5, 0.5]], crop=[0, 0, 100, 100], audio_volumes=[1, 0.5])
    f = tmp_path / "j" / "join.json"
    join.save(f, [p, join.JoinPiece(kind="photo", path=str(clips["photo"]), seconds=4)],
              join.JoinOptions(transition="fade", fill="black"))
    pieces, opts = join.load(f)
    assert [q.id for q in pieces][0] == p.id and pieces[0].cuts == [[1.5, 2]] and pieces[1].seconds == 4
    assert (opts.transition, opts.fill) == ("fade", "black")
    f.write_text("{broken", encoding="utf-8")
    assert join.load(f) == ([], join.JoinOptions())


def test_cuts_outside_the_clip_are_dropped():
    """Вырезки живут на всём файле, а кусок — отрезок: вне его вырезок в куске нет."""
    p = join.JoinPiece(kind="video", path="x.mp4", start=10.0, end=50.0, duration=60.0,
                       cuts=[[5.0, 8.0], [20.0, 30.0], [45.0, 55.0]])
    q = join.clips_within(p, p.start, p.end)
    assert q.cuts == [[20.0, 30.0], [45.0, 50.0]], "края подрезаны, вырезка внутри осталась"
    assert (q.start, q.end) == (10.0, 50.0)
    assert q.out_duration() == pytest.approx(50.0 - 10.0 - 10.0 - 5.0, abs=0.01)


# --- команды ------------------------------------------------------------------------------
def test_plan_commands(ffmpeg, clips, tmp_path):
    a = join.piece_from_file(ffmpeg, str(clips["a"]))
    v = join.piece_from_file(ffmpeg, str(clips["v"]))
    ph = join.JoinPiece(kind="photo", path=str(clips["photo"]), size=[400, 300], seconds=2)
    pl = join.plan(ffmpeg, [a, v, ph], join.JoinOptions(), _out(tmp_path), str(tmp_path))
    (cmd,) = [" ".join(c) for c in pl.commands]
    assert "-loop 1" in cmd and "concat=n=3:v=1:a=0" in cmd and "concat=n=3:v=0:a=1" in cmd
    assert "gblur" in cmd, "вертикальное — с размытым фоном"
    assert "anullsrc" in cmd, "у фото звука нет — тишина"
    assert abs(pl.duration - 9) < 0.05
    pl = join.plan(ffmpeg, [a, v], join.JoinOptions(transition="dissolve", trans_dur=0.5, fill="black"),
                   _out(tmp_path), str(tmp_path))
    (cmd,) = [" ".join(c) for c in pl.commands]
    assert "xfade=transition=dissolve:duration=0.500:offset=3.500000" in cmd
    assert "acrossfade=d=0.500" in cmd and "pad=320:240" in cmd and "gblur" not in cmd
    assert abs(pl.duration - 6.5) < 0.05


def test_plan_refuses_clearly(ffmpeg, clips, tmp_path):
    a = join.piece_from_file(ffmpeg, str(clips["a"]))
    with pytest.raises(ValueError, match="Add some"):
        join.plan(ffmpeg, [], join.JoinOptions(), _out(tmp_path), str(tmp_path))
    short = join.piece_from_file(ffmpeg, str(clips["mute"]))
    short.end = 0.8
    with pytest.raises(ValueError, match="shorter than its transitions"):
        join.plan(ffmpeg, [a, short], join.JoinOptions(transition="fade", trans_dur=1.0),
                  _out(tmp_path), str(tmp_path))
    gone = join.JoinPiece(kind="video", path=str(tmp_path / "gone.mp4"), end=2, duration=2)
    with pytest.raises(ValueError, match="Piece 2: file not found"):
        join.plan(ffmpeg, [a, gone], join.JoinOptions(), _out(tmp_path), str(tmp_path))


# --- настоящие склейки ---------------------------------------------------------------------
def test_real_join_with_edits_shapes_and_photo(ffmpeg, clips, tmp_path):
    a = join.piece_from_file(ffmpeg, str(clips["a"]))
    a.start, a.end, a.cuts, a.slows = 0.5, 3.5, [[1.0, 1.5]], [[2.0, 3.0, 0.5]]
    a.audio_mode = "mix"
    pieces = [a, join.piece_from_file(ffmpeg, str(clips["rot"])),
              join.piece_from_file(ffmpeg, str(clips["mute"])),
              join.JoinPiece(kind="photo", path=str(clips["photo"]), size=[400, 300], seconds=1.5)]
    pl = join.plan(ffmpeg, pieces, join.JoinOptions(), _out(tmp_path), str(tmp_path))
    _run(pl)
    dur, size, info = _info(ffmpeg, tmp_path / "out.mp4")
    assert size == (320, 240), "размер — по первому куску"
    assert abs(dur - pl.duration) < 0.15, (dur, pl.duration)
    assert info.count("Audio:") == 1


def test_real_join_fade_with_separate_tracks(ffmpeg, clips, tmp_path):
    pieces = [join.piece_from_file(ffmpeg, str(clips["a"])), join.piece_from_file(ffmpeg, str(clips["a2"]))]
    assert join.same_tracks(pieces) == 2
    opts = join.JoinOptions(transition="fade", trans_dur=0.5, audio="separate")
    pl = join.plan(ffmpeg, pieces, opts, _out(tmp_path), str(tmp_path))
    _run(pl)
    dur, _, info = _info(ffmpeg, tmp_path / "out.mp4")
    assert abs(dur - 6.5) < 0.15
    assert info.count("Audio:") == 2 and re.search(r"handler_name\s*: Mic", info), "названия дорожек"


def test_real_join_without_reencoding(ffmpeg, clips, tmp_path):
    pieces = [join.piece_from_file(ffmpeg, str(clips["same1"])),
              join.piece_from_file(ffmpeg, str(clips["same2"]))]
    sigs = [join.probe(ffmpeg, p.path)["signature"] for p in pieces]
    pl = join.plan(ffmpeg, pieces, join.JoinOptions(), _out(tmp_path), str(tmp_path), signatures=sigs)
    assert len(pl.commands) == 1 and "copy" in pl.commands[0] and "concat" in pl.commands[0]
    _run(pl)
    assert abs(_info(ffmpeg, tmp_path / "out.mp4")[0] - 5) < 0.15
    # переход, правка или лимит — уже с перекодированием
    pl = join.plan(ffmpeg, pieces, join.JoinOptions(transition="fade"), _out(tmp_path), str(tmp_path),
                   signatures=sigs)
    assert "copy" not in pl.commands[0]
    pl = join.plan(ffmpeg, pieces, join.JoinOptions(), _out(tmp_path, target_mb=1), str(tmp_path),
                   signatures=sigs)
    assert len(pl.commands) == 2


def test_real_join_fits_size_limit(ffmpeg, clips, tmp_path):
    pieces = [join.piece_from_file(ffmpeg, str(clips["a"])), join.piece_from_file(ffmpeg, str(clips["v"]))]
    pl = join.plan(ffmpeg, pieces, join.JoinOptions(), _out(tmp_path, target_mb=0.3, fit_speed="fast"),
                   str(tmp_path))
    _run(pl)
    assert (tmp_path / "out.mp4").stat().st_size <= 0.3 * 1024 * 1024 * 1.05


# --- окно Join и плеер ------------------------------------------------------------------------
@pytest.fixture
def jw(make_window, tmp_path, monkeypatch, clips):
    monkeypatch.setattr("silven.joinwindow.join_file", lambda: tmp_path / "join.json")
    w = make_window()
    w.cfg.set("clips_dir", str(tmp_path / "clips"))
    (tmp_path / "clips").mkdir()
    return w


def test_add_from_player_and_files(jw, clips, tmp_path):
    w = jw
    open_video(w, clips["a"])
    w._show_edit()
    seek(w, 1.0); w.mark_in()
    seek(w, 3.0); w.mark_out()
    w.add_to_join()
    win = w.join_window()
    assert win.isVisible() and len(win.pieces) == 1
    p = win.pieces[0]
    assert abs(p.start - 1.0) < 0.05 and abs(p.end - 3.0) < 0.05 and p.audio_count == 2
    assert not w._has_unsaved(), "правки уже в склейке — не спрашивать при закрытии"
    assert w.edit.join_link.text() == "Join · 1"
    win.add_paths([str(clips["v"]), str(clips["photo"]), str(tmp_path / "nothing.mp4")])
    assert until(lambda: not win.importing)
    assert [q.kind for q in win.pieces] == ["video", "video", "photo"]
    assert "nothing.mp4" in win.status.text()
    assert "3 pieces" in win.total.text()
    # порядок — перетаскиванием (как это делает QListWidget)
    win.list.model().moveRow(QModelIndex(), 2, QModelIndex(), 0)
    assert [q.kind for q in win.pieces] == ["photo", "video", "video"]
    assert win._rows[win.pieces[0].id].number.text() == "1"
    # список пережил «перезапуск»
    pieces, _ = join.load(tmp_path / "join.json")
    assert [q.id for q in pieces] == [q.id for q in win.pieces]


def test_edit_piece_in_player_and_update(jw, clips):
    w = jw
    win = w.join_window()
    a = join.piece_from_file(w._ffmpeg_path(), str(clips["a"]))
    a.start, a.end, a.cuts = 0.5, 3.5, [[1.0, 1.5]]
    win.add(a)
    win.add(join.piece_from_file(w._ffmpeg_path(), str(clips["v"])))
    w.edit_join_piece(a.id)
    assert until(lambda: w.edit_state.cuts == [(1.0, 1.5)] and w.edit_state.trim_in == 0.5, 5000), (w.edit_state.cuts, w.edit_state.trim_in)
    assert w._editing_piece() is not None and w.edit.trim_card.join_btn.text() == "✓ Update join piece"
    assert not w._has_unsaved()
    seek(w, 3.0); w.mark_out()
    w.add_to_join()  # Ctrl+J во время правки — обновить кусок, а не добавить новый
    assert len(win.pieces) == 2 and abs(win.pieces[0].end - 3.0) < 0.05 and win.pieces[0].id == a.id
    assert w.joining.join_editing is None and w.edit.trim_card.join_btn.text() == "+ Add to join"
    # открыли кусок, а потом другой файл — правка куска закончилась
    w.edit_join_piece(a.id)
    assert until(lambda: w._editing_piece() is not None, 5000)
    w.open_files([str(clips["v"])])
    assert until(lambda: (w.current_path or "").endswith("vertical.mp4"), 5000)
    assert w.joining.join_editing is None


def test_clear_cancels_import_before_next_file(jw, monkeypatch):
    from threading import Event

    win = jw.join_window()
    entered, release = Event(), Event()
    scanned = []

    def read_piece(_ff, path):
        scanned.append(path)
        entered.set()
        if not release.wait(5):
            raise RuntimeError("Import test did not release its worker")
        return join.JoinPiece(kind="video", path=path)

    monkeypatch.setattr(win.win, "ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(join, "piece_from_file", read_piece)
    win.add_paths(["first.mp4", "second.mp4"])
    try:
        assert until(entered.is_set)
        win.clear()
        assert win.importing
        win.add_paths(["third.mp4"])
    finally:
        release.set()
    assert until(lambda: not win.importing)
    assert scanned == ["first.mp4"]
    assert win.pieces == []


def test_save_joined_from_window(jw, clips, tmp_path, ffmpeg):
    w = jw
    win = w.join_window()
    win.add_paths([str(clips["a"]), str(clips["photo"]), str(clips["v"])])
    assert until(lambda: not win.importing)
    win.transition.setCurrentIndex(win.transition.findData("fade"))
    assert win.opts.transition == "fade"
    w.save_joined()
    assert until(lambda: not w.exporter.running and "Saved" in win.status.text(), 60_000), win.status.text()
    out = w.saving.last_saved
    assert out.exists() and out.parent == tmp_path / "clips"
    dur = _info(ffmpeg, out)[0]
    assert abs(dur - (4 + 3 + 3 - 2 * 0.5)) < 0.2
    assert not win.reveal_btn.isHidden()


def test_missing_file_is_shown_and_blocks_save(jw, clips, tmp_path):
    w = jw
    win = w.join_window()
    gone = tmp_path / "gone.mp4"
    gone.write_bytes(Path(clips["same1"]).read_bytes())
    win.add_paths([str(clips["same2"]), str(gone)])
    assert until(lambda: not win.importing)
    gone.unlink()
    win._rebuild()
    assert "File not found" in win._rows[win.pieces[1].id].info.text()
    w.save_joined()
    assert until(lambda: "Piece 2: file not found" in win.status.text() and not w.exporter.running)


def test_split_piece_keeps_edits_on_their_side():
    p = join.JoinPiece(kind="video", path="x.mp4", start=0.0, end=10.0, duration=10.0,
                       cuts=[[2.0, 3.0], [7.0, 8.0]], slows=[[4.0, 6.0, 0.5]],
                       ramp=False)  # с разгоном длина половинок чуть другая: он короче
    a, b = join.split_piece(p, 5.0)
    assert (a.start, a.end, b.start, b.end) == (0.0, 5.0, 5.0, 10.0)
    assert a.cuts == [[2.0, 3.0]] and b.cuts == [[7.0, 8.0]]
    assert a.id == p.id and b.id != p.id
    # участок скорости, через который прошёл разрез, делится между половинками
    total = p.out_duration()
    assert abs(a.out_duration() + b.out_duration() - total) < 0.05
    assert join.split_piece(p, 0.5) is None   # у края — обрезок короче секунды
    assert join.split_piece(p, 11.0) is None  # вне куска



def test_with_inserts_places_pieces_between_halves():
    main = join.JoinPiece(kind="video", path="v.mp4", start=0.0, end=10.0, duration=10.0, ramp=False)
    photo = join.JoinPiece(kind="photo", path="a.png", size=[800, 500], seconds=3.0)
    clip = join.JoinPiece(kind="video", path="b.mp4", start=0.0, end=2.0, duration=2.0)
    first = join.JoinPiece(kind="photo", path="c.png", size=[800, 500])
    out = join.with_inserts(main, [(6.0, clip), (3.0, photo), (0.3, first)])
    assert [p.path for p in out] == ["c.png", "v.mp4", "a.png", "v.mp4", "b.mp4", "v.mp4"]
    assert [(p.start, p.end) for p in out if p.path == "v.mp4"] == [(0, 3), (3, 6), (6, 10)]
    # размер — по самому видео, даже если первым стоит фото
    assert join.base_size(out, main.id)[:2] == join.base_size([main])[:2]


def test_insert_photo_into_the_middle(make_window, media, tmp_path, monkeypatch, ffmpeg):
    """Insert: фото в середину видео → Save Copy → видео длиннее на фото, кадр как у видео."""
    from PySide6.QtWidgets import QFileDialog, QInputDialog

    photo = str(media / "photos" / "2.png")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (photo, ""))
    monkeypatch.setattr(QInputDialog, "getDouble", lambda *a, **k: (2.0, True))
    w = make_window()
    w.cfg.set("clips_dir", str(tmp_path))
    open_video(w, media / "1.mp4")
    seek(w, 4.0)
    w.insert_file(w.now())
    assert len(w.edit_state.inserts) == 1 and w._has_edits()
    w.undo()
    assert w.edit_state.inserts == []
    w.insert_file(w.now())
    w.save_copy()
    assert until(lambda: w.saving.last_saved is not None and not w.exporter.running, 60_000)
    dur, size, _ = _info(ffmpeg, w.saving.last_saved)
    assert abs(dur - 10.0) < 0.3 and size == (640, 360), (dur, size)


def test_insert_join_piece_with_transition(make_window, media, tmp_path, ffmpeg):
    """Кусок из списка Join (со своей обрезкой) — вставкой, с переходом из настроек вставки."""
    w = make_window()
    w.cfg.set("clips_dir", str(tmp_path))
    jw = w.join_window()
    jw.clear()
    piece = join.piece_from_file(ffmpeg, str(media / "2.mp4"))
    piece.start, piece.end = 1.0, 4.0  # кусок 3 с
    jw.add(piece)
    for key, value in (("transition", "fade"), ("trans_dur", 0.5), ("fill", "blur"), ("audio", "mix")):
        w.settings.setValue(f"insert/{key}", value)
    open_video(w, media / "1.mp4")
    seek(w, 4.0)
    w._add_insert(w._new_insert(w.now(), piece.path, piece=join.asdict(jw.pieces[0])))
    assert w.edit_state.inserts[0].transition == "fade"  # оформление по умолчанию — в самой вставке
    # настройки по умолчанию поменяли ПОСЛЕ вставки — у неё остаётся своё
    w.settings.setValue("insert/transition", "cut")
    assert "Join piece" in w.edit_state.inserts[0].label()
    w.save_copy()
    assert until(lambda: w.saving.last_saved is not None and not w.exporter.running, 60_000)
    dur, size, _ = _info(ffmpeg, w.saving.last_saved)
    # 8 с видео + 3 с куска − два перехода по 0.5 с
    assert abs(dur - 10.0) < 0.3 and size == (640, 360), (dur, size)
    w.settings.remove("insert")
    jw.clear()


def test_each_insert_has_its_own_transition():
    main = join.JoinPiece(kind="video", path="v.mp4", start=0.0, end=10.0, duration=10.0, ramp=False)
    a = join.JoinPiece(kind="photo", path="a.png", size=[8, 5], seconds=3.0, trans="fade", trans_dur=0.5)
    b = join.JoinPiece(kind="photo", path="b.png", size=[8, 5], seconds=3.0, trans="cut")
    pieces = join.with_inserts(main, [(3.0, a), (6.0, b)])
    bounds = join.boundaries(pieces, join.JoinOptions())
    assert bounds == [("fade", 0.5), ("fade", 0.5), ("cut", 0.0), ("cut", 0.0)]
    assert abs(join.total_duration(pieces, join.JoinOptions()) - (10 + 3 + 3 - 1.0)) < 1e-6


def test_split_piece_preserves_ramp_speed_curve_and_duration():
    """Разрез/вставка внутри замедленного участка с ramp=True сохраняет точную кривую скорости
    без паразитного разгона до 1× и повторного торможения на границе."""
    from silven.export.model import timeline

    src = join.JoinPiece(
        kind="video",
        path="v.mp4",
        start=1.0,
        end=11.0,
        duration=12.0,
        slows=[[3.0, 9.0, 0.25]],
        ramp=True,
    )
    orig_dur = src.out_duration()
    # Проверяем разрез в трёх зонах: на входной рампе, в плоской середине и на выходной рампе
    for split_t in (3.3, 6.0, 8.7):
        left, right = join.split_piece(src, split_t)
        assert abs(left.out_duration() + right.out_duration() - orig_dur) < 1e-6, (
            f"duration mismatch at t={split_t}: {left.out_duration()} + {right.out_duration()} != {orig_dur}"
        )
        tl_l = timeline(left.job())
        tl_r = timeline(right.job())
        assert tl_l and tl_r
        # Скорость на стыке должна совпадать непрерывно (без скачка к 1.0)
        assert abs(tl_l[-1].s1 - tl_r[0].s0) < 1e-6, (split_t, tl_l[-1], tl_r[0])
        assert tl_l[-1].s1 < 0.99, f"expected slowed boundary speed at t={split_t}, got {tl_l[-1].s1}"


def test_with_inserts_multiple_inserts_in_ramped_slow_segment():
    """Несколько вставок внутри одного замедленного участка с ramp=True композируемы
    и суммарная длительность совпадает с оригиналом + вставки."""
    from silven.export.model import timeline

    main = join.JoinPiece(
        kind="video",
        path="v.mp4",
        start=0.0,
        end=12.0,
        duration=12.0,
        slows=[[2.0, 10.0, 0.5]],
        ramp=True,
    )
    orig_dur = main.out_duration()
    p1 = join.JoinPiece(kind="photo", path="a.png", size=[8, 5], seconds=2.0, trans="cut")
    p2 = join.JoinPiece(kind="photo", path="b.png", size=[8, 5], seconds=3.0, trans="cut")
    pieces = join.with_inserts(main, [(2.4, p1), (6.0, p2)])
    assert len(pieces) == 5
    video_parts = [pieces[0], pieces[2], pieces[4]]
    assert abs(sum(p.out_duration() for p in video_parts) - orig_dur) < 1e-6
    assert abs(join.total_duration(pieces, join.JoinOptions()) - (orig_dur + 5.0)) < 1e-6
    # Непрерывность скоростей на обоих стыках
    t0, t1, t2 = (timeline(p.job()) for p in video_parts)
    assert abs(t0[-1].s1 - t1[0].s0) < 1e-6
    assert abs(t1[-1].s1 - t2[0].s0) < 1e-6
    # Внутри плоской середины (6.0) скорость строго 0.5
    assert abs(t1[-1].s1 - 0.5) < 1e-6 and abs(t2[0].s0 - 0.5) < 1e-6


def test_timeline_override_json_roundtrip_and_validation(tmp_path):
    """JoinPiece с timeline_override корректно сохраняется/загружается и отбрасывает битые записи."""
    src = join.JoinPiece(
        kind="video",
        path=str(tmp_path / "v.mp4"),
        start=0.0,
        end=10.0,
        duration=10.0,
        slows=[[2.0, 8.0, 0.5]],
        ramp=True,
    )
    Path(src.path).write_bytes(b"stub")
    left, right = join.split_piece(src, 5.0)
    assert left.timeline_override is not None and not left.is_whole()

    lst = tmp_path / "list.silvenjoin"
    join.save(lst, [left, right], join.JoinOptions())
    loaded, _opts = join.load(lst)
    assert len(loaded) == 2
    assert abs(loaded[0].out_duration() - left.out_duration()) < 1e-6
    assert abs(loaded[1].out_duration() - right.out_duration()) < 1e-6

    # Невалидный timeline_override отклоняется валидатором
    bad_piece = join.JoinPiece.from_dict(dict(join.asdict(left), timeline_override=[[0.0, 5.0, True, -1.0, 1.0]]))
    assert not join._valid_saved_piece(bad_piece)
