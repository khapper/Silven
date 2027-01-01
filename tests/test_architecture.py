"""Чистые архитектурные AST- и unit-тесты (без импорта PySide6)."""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_qt

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "silven"


def _module_map() -> dict[str, Path]:
    modules: dict[str, Path] = {}
    for py_file in sorted(PKG.rglob("*.py")):
        rel = py_file.relative_to(ROOT).with_suffix("").as_posix()
        mod = rel[:-9] if rel.endswith("/__init__") else rel
        modules[mod.replace("/", ".")] = py_file
    return modules


def _is_type_checking_if(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _resolve_relative(cur_mod: str, level: int, module: str | None) -> str:
    if level == 0:
        return module or ""
    parts = cur_mod.split(".")
    is_pkg = (ROOT / (cur_mod.replace(".", "/") + "/__init__.py")).exists()
    base = parts if is_pkg else parts[:-1]
    up = level - 1
    if up > 0:
        base = base[:-up]
    if module:
        base = base + module.split(".")
    return ".".join(base)


def _collect_runtime_imports(stmts: list[ast.stmt], cur_mod: str) -> list[tuple[str, list[str]]]:
    """Собрать все runtime-импорты (включая ленивые внутри функций), исключая if TYPE_CHECKING."""
    found: list[tuple[str, list[str]]] = []
    for node in stmts:
        if _is_type_checking_if(node):
            continue
        if isinstance(node, ast.FunctionDef) and node.name == "_pyinstaller_bundle_hints":
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((alias.name, []))
        elif isinstance(node, ast.ImportFrom):
            target = _resolve_relative(cur_mod, node.level, node.module)
            found.append((target, [alias.name for alias in node.names]))
        else:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.stmt):
                    found.extend(_collect_runtime_imports([child], cur_mod))
    return found


def test_no_imports_of_app_outside_entrypoint():
    """Ни один модуль silven/ (кроме __main__.py и самого app.py) не импортирует silven.app."""
    modules = _module_map()
    offenders: list[tuple[str, str]] = []
    for mod, path in modules.items():
        if mod in ("silven.__main__", "silven.app"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "silven.app" or alias.name.startswith("silven.app."):
                        offenders.append((mod, alias.name))
            elif isinstance(node, ast.ImportFrom):
                target = _resolve_relative(mod, node.level, node.module)
                if target == "silven.app" or (
                    target == "silven" and any(a.name == "app" for a in node.names)
                ):
                    offenders.append((mod, f"{target}: {[a.name for a in node.names]}"))
    assert offenders == []


def test_no_circular_imports_including_lazy():
    """Во всём графе импортов silven/ (включая ленивые внутри функций) нет циклов."""
    modules = _module_map()
    graph: dict[str, set[str]] = {}
    for mod, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        edges: set[str] = set()
        for target, names in _collect_runtime_imports(tree.body, mod):
            if target in modules and target != mod:
                edges.add(target)
            for name in names:
                sub = f"{target}.{name}" if target else name
                if sub in modules and sub != mod:
                    edges.add(sub)
        graph[mod] = edges

    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, ())):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                cycles.append(sorted(comp))

    for mod in sorted(graph):
        if mod not in indices:
            strongconnect(mod)

    assert cycles == [], f"Обнаружены циклические импорты: {cycles}"


@pytest.mark.parametrize(
    "mod_name",
    [
        "silven.paths",
        "silven.media",
        "silven.photo_meta",
        "silven.resume",
        "silven.window.export_context",
        "silven.export.model",
        "silven.export.ffmpeg_graph",
        "silven.export.naming",
        "silven.join",
        "silven.window.edit_state",
        "silven.audio.playlist",
    ],
)
def test_pure_modules_have_no_pyside6(mod_name):
    """Чистые модули не содержат импортов PySide6 и импортируются без Qt в sys.modules."""
    modules = _module_map()
    tree = ast.parse(modules[mod_name].read_text(encoding="utf-8"))
    qt_imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("PySide6"):
                    qt_imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("PySide6"):
            qt_imports.append(node.module)
    assert qt_imports == []


def test_pure_modules_runtime_import_without_pyside6():
    """Прямой импорт чистых модулей не подтягивает PySide6 (включая __init__ родительских пакетов)."""
    import subprocess

    mods = (
        "silven.paths",
        "silven.media",
        "silven.photo_meta",
        "silven.resume",
        "silven.window.export_context",
        "silven.theme",
        "silven.export",
        "silven.export.model",
        "silven.export.ffmpeg_graph",
        "silven.export.naming",
        "silven.join",
        "silven.window.edit_state",
        "silven.window.ports",
        "silven.window.files",
        "silven.audio.playlist",
        "silven.audio.ports",
        "silven.photo.ports",
        "silven.winintegration.shell",
    )
    script = (
        "import importlib, sys\n"
        f"for m in {mods!r}:\n"
        "    importlib.import_module(m)\n"
        "loaded = [m for m in sys.modules if m == 'PySide6' or m.startswith('PySide6.')]\n"
        "assert not loaded, f'PySide6 loaded: {loaded}'\n"
    )
    res = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr or res.stdout


@pytest.mark.parametrize("mod_name", ["silven.settings", "silven.backup", "silven.window.ports", "silven.audio.ports", "silven.photo.ports"])
def test_settings_and_ports_forbid_qtwidgets_and_qtgui(mod_name):
    """settings.py и */ports.py не импортируют PySide6.QtWidgets / PySide6.QtGui в runtime."""
    modules = _module_map()
    tree = ast.parse(modules[mod_name].read_text(encoding="utf-8"))
    forbidden: list[str] = []
    for target, _names in _collect_runtime_imports(tree.body, mod_name):
        if target.startswith(("PySide6.QtWidgets", "PySide6.QtGui")):
            forbidden.append(target)
    assert forbidden == []


def test_mainwindow_inherits_only_qmainwindow():
    """MainWindow в AST использует композицию и наследует только QMainWindow (без *Mixin)."""
    tree = ast.parse((PKG / "window" / "main.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    bases = [ast.unparse(b) for b in cls.bases]
    assert bases == ["QMainWindow"]
    assert not any("Mixin" in b for b in bases)


def test_audiowindow_inherits_only_qwidget():
    """AudioWindow в AST использует композицию и наследует только QWidget (без *Mixin)."""
    tree = ast.parse((PKG / "audio" / "window.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AudioWindow")
    bases = [ast.unparse(b) for b in cls.bases]
    assert bases == ["QWidget"]
    assert not any("Mixin" in b for b in bases)


def test_photowindow_inherits_only_qwidget():
    """PhotoWindow в AST использует композицию и наследует только QWidget (без *Mixin)."""
    tree = ast.parse((PKG / "photo" / "window.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "PhotoWindow")
    bases = [ast.unparse(b) for b in cls.bases]
    assert bases == ["QWidget"]
    assert not any("Mixin" in b for b in bases)


def test_photoview_inherits_only_qwidget():
    """PhotoView в AST использует композицию и наследует только QWidget (без *Mixin)."""
    tree = ast.parse((PKG / "photo" / "view.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "PhotoView")
    bases = [ast.unparse(b) for b in cls.bases]
    assert bases == ["QWidget"]
    assert not any("Mixin" in b for b in bases)


def test_photo_editor_does_not_import_photo_toolbar_at_runtime():
    """Модель silven/photo/editor/ не импортирует UI-тулбар silven/photo/toolbar/ в runtime."""
    files = sorted((PKG / "photo" / "editor").glob("*.py"))
    assert files
    for path in files:
        rel = path.relative_to(ROOT).with_suffix("").as_posix()
        mod = (rel[:-9] if rel.endswith("/__init__") else rel).replace("/", ".")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for target, names in _collect_runtime_imports(tree.body, mod):
            assert target != "silven.photo.toolbar"
            assert not target.startswith("silven.photo.toolbar.")
            assert not (target == "silven.photo" and "toolbar" in names)


def _host_reference(expr: ast.AST, aliases: set[str]) -> bool:
    return (isinstance(expr, ast.Name) and expr.id in aliases) or (
        isinstance(expr, ast.Attribute) and expr.attr == "host"
        and isinstance(expr.value, ast.Name) and expr.value.id == "self"
    )


def test_audio_does_not_import_video_controllers():
    for mod, path in _module_map().items():
        if mod != "silven.audio" and not mod.startswith("silven.audio."):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for target, names in _collect_runtime_imports(tree.body, mod):
            assert target != "silven.window" and not target.startswith("silven.window."), mod
            assert not (target == "silven" and "window" in names), mod


def test_window_controllers_use_declared_ports_and_public_collaborators():
    window_dir = PKG / "window"
    ports_tree = ast.parse((window_dir / "ports.py").read_text(encoding="utf-8"))
    ports = {
        node.name: {member.name for member in node.body if isinstance(member, ast.FunctionDef)}
        | {member.target.id for member in node.body if isinstance(member, ast.AnnAssign)
           and isinstance(member.target, ast.Name)}
        for node in ports_tree.body if isinstance(node, ast.ClassDef)
        and any(isinstance(base, ast.Name) and base.id == "Protocol" for base in node.bases)
    }
    for port in ("EditHost", "SaveHost", "JoinHost", "AudioMixerHost", "ExportBuilderHost"):
        assert not ports[port] & {"editing", "joining", "saving", "audio_mixer"}, port
    assert ports["EditHost"].isdisjoint({
        "_edit_wanted", "_preview_changed", "_update_edit", "_update_summary", "_stop_edit_anim",
        "mark_in", "mark_out", "mark_cut", "mark_slow", "toggle_zoom", "undo", "revert_all",
    })
    collaborators = {"editing", "playback", "saving", "audio_mixer", "joining", "crop_ctrl",
                     "files", "fullscreen", "video_mini", "queue_ctrl", "export_options",
                     "export_builder", "edit_panel"}
    violations = []
    checked = set()
    for path in window_dir.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for controller in (node for node in tree.body if isinstance(node, ast.ClassDef)):
            constructor = next((node for node in controller.body
                                if isinstance(node, ast.FunctionDef) and node.name == "__init__"), None)
            if constructor is None:
                continue
            for arg in constructor.args.args:
                if isinstance(arg.annotation, ast.Name) and arg.annotation.id in ports:
                    port = arg.annotation.id
                    checked.add(port)
                    break
            else:
                continue

            for method in (node for node in controller.body if isinstance(node, ast.FunctionDef)):
                aliases = {arg.arg} if method is constructor else set()
                nodes = list(ast.walk(method))
                for node in nodes:
                    if isinstance(node, ast.Assign) and _host_reference(node.value, aliases):
                        aliases.update(target.id for target in node.targets if isinstance(target, ast.Name))
                for node in nodes:
                    member = None
                    if isinstance(node, ast.Attribute) and _host_reference(node.value, aliases):
                        member = node.attr
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                            and node.func.id in {"getattr", "hasattr", "setattr", "delattr"}
                            and len(node.args) >= 2 and _host_reference(node.args[0], aliases)):
                        key = node.args[1]
                        member = key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else "<dynamic>"
                    if member is not None and member not in ports[port]:
                        violations.append(f"{path.name}:{node.lineno}: {port} has no {member}")
                    if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute)
                            and node.value.attr in collaborators and _host_reference(node.value.value, aliases)
                            and (node.attr.startswith("_") or isinstance(node.ctx, (ast.Store, ast.Del)))):
                        violations.append(f"{path.name}:{node.lineno}: private {node.value.attr}.{node.attr}")
    assert checked == ports.keys()
    assert not violations, "\n".join(sorted(set(violations)))


def test_audio_controllers_use_declared_ports_and_public_collaborators():
    """Контроллеры silven/audio/ обращаются к окну только через silven/audio/ports.py и публичные коллабораторы."""
    audio_dir = PKG / "audio"
    ports_tree = ast.parse((audio_dir / "ports.py").read_text(encoding="utf-8"))
    ports = {
        node.name: {member.name for member in node.body if isinstance(member, ast.FunctionDef)}
        | {member.target.id for member in node.body if isinstance(member, ast.AnnAssign)
           and isinstance(member.target, ast.Name)}
        for node in ports_tree.body if isinstance(node, ast.ClassDef)
        and any(isinstance(base, ast.Name) and base.id == "Protocol" for base in node.bases)
    }
    assert "win_media" not in ports["VolumeOverlayHost"]
    assert "mini_ctrl" not in ports["PlaybackHost"]
    collaborators = {
        "win_media",
        "playlist",
        "tag_writer",
        "volume_ui",
        "saved_playlists",
        "mini_ctrl",
        "track_meta",
        "playback",
        "chrome",
    }
    violations = []
    checked = set()
    for path in audio_dir.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for controller in (node for node in tree.body if isinstance(node, ast.ClassDef)):
            constructor = next((node for node in controller.body
                                if isinstance(node, ast.FunctionDef) and node.name == "__init__"), None)
            if constructor is None:
                continue
            for arg in constructor.args.args:
                if isinstance(arg.annotation, ast.Name) and arg.annotation.id in ports:
                    port = arg.annotation.id
                    checked.add(port)
                    break
            else:
                continue

            for method in (node for node in controller.body if isinstance(node, ast.FunctionDef)):
                aliases = {arg.arg} if method is constructor else set()
                nodes = list(ast.walk(method))
                for node in nodes:
                    if isinstance(node, ast.Assign) and _host_reference(node.value, aliases):
                        aliases.update(target.id for target in node.targets if isinstance(target, ast.Name))
                for node in nodes:
                    member = None
                    if isinstance(node, ast.Attribute) and _host_reference(node.value, aliases):
                        member = node.attr
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                            and node.func.id in {"getattr", "hasattr", "setattr", "delattr"}
                            and len(node.args) >= 2 and _host_reference(node.args[0], aliases)):
                        key = node.args[1]
                        member = key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else "<dynamic>"
                    if member is not None and member not in ports[port]:
                        violations.append(f"{path.name}:{node.lineno}: {port} has no {member}")
                    if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute)
                            and node.value.attr in collaborators and _host_reference(node.value.value, aliases)
                            and (node.attr.startswith("_") or isinstance(node.ctx, (ast.Store, ast.Del)))):
                        violations.append(f"{path.name}:{node.lineno}: private {node.value.attr}.{node.attr}")
    assert checked == ports.keys()
    assert not violations, "\n".join(sorted(set(violations)))


def test_photo_controllers_use_declared_ports_and_public_collaborators():
    """Контроллеры silven/photo/ обращаются к окну только через silven/photo/ports.py и публичные коллабораторы."""
    photo_dir = PKG / "photo"
    ports_tree = ast.parse((photo_dir / "ports.py").read_text(encoding="utf-8"))
    ports = {
        node.name: {member.name for member in node.body if isinstance(member, ast.FunctionDef)}
        | {member.target.id for member in node.body if isinstance(member, ast.AnnAssign)
           and isinstance(member.target, ast.Name)}
        for node in ports_tree.body if isinstance(node, ast.ClassDef)
        and any(isinstance(base, ast.Name) and base.id == "Protocol" for base in node.bases)
    }
    collaborators = {
        "bar_autohide",
        "display_modes",
        "file_ops",
        "menu_shortcuts",
        "camera",
        "annotations",
        "canvas_painter",
        "interaction",
    }
    violations = []
    checked = set()
    for path in photo_dir.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for controller in (node for node in tree.body if isinstance(node, ast.ClassDef)):
            constructor = next((node for node in controller.body
                                if isinstance(node, ast.FunctionDef) and node.name == "__init__"), None)
            if constructor is None:
                continue
            for arg in constructor.args.args:
                if isinstance(arg.annotation, ast.Name) and arg.annotation.id in ports:
                    port = arg.annotation.id
                    checked.add(port)
                    break
            else:
                continue

            for method in (node for node in controller.body if isinstance(node, ast.FunctionDef)):
                aliases = {arg.arg} if method is constructor else set()
                nodes = list(ast.walk(method))
                for node in nodes:
                    if isinstance(node, ast.Assign) and _host_reference(node.value, aliases):
                        aliases.update(target.id for target in node.targets if isinstance(target, ast.Name))
                for node in nodes:
                    member = None
                    if isinstance(node, ast.Attribute) and _host_reference(node.value, aliases):
                        member = node.attr
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                            and node.func.id in {"getattr", "hasattr", "setattr", "delattr"}
                            and len(node.args) >= 2 and _host_reference(node.args[0], aliases)):
                        key = node.args[1]
                        member = key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else "<dynamic>"
                    if member is not None and member not in ports[port]:
                        violations.append(f"{path.name}:{node.lineno}: {port} has no {member}")
                    if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute)
                            and node.value.attr in collaborators and _host_reference(node.value.value, aliases)
                            and (node.attr.startswith("_") or isinstance(node.ctx, (ast.Store, ast.Del)))):
                        violations.append(f"{path.name}:{node.lineno}: private {node.value.attr}.{node.attr}")
    assert checked == ports.keys()
    assert not violations, "\n".join(sorted(set(violations)))


def test_audio_window_does_not_import_controller_or_read_ctrl():
    """audio/window.py не импортирует audio/controller.py и не обращается к self.ctrl."""
    src = (PKG / "audio" / "window.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for target, names in _collect_runtime_imports(tree.body, "silven.audio.window"):
        assert target != "silven.audio.controller"
        assert not (target == "silven.audio" and "controller" in names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "ctrl":
            if isinstance(node.value, ast.Name) and node.value.id == "self":
                pytest.fail("AudioWindow still accesses self.ctrl")


def test_edit_state_lifecycle_and_undo():
    """Живая проверка EditState: history, undo, has_edits, has_unsaved и изоляция mute_export."""
    from silven.export.model import Segment
    from silven.window.edit_state import EditState

    st = EditState()
    assert not st.has_edits() and not st.has_unsaved()

    st.remember()
    st.trim_in = 1.5
    st.trim_out = 6.0
    assert st.has_edits() and st.has_unsaved()

    st.mark_saved()
    assert st.has_edits() and not st.has_unsaved()

    # Параметры сохранения (mute_export) и незавершённая рамка не влияют на has_edits
    st_clean = EditState(mute_export=True)
    assert not st_clean.has_edits()

    # Отмена сначала сбрасывает незавершённую отметку pending_cut, не трогая историю
    st.remember()
    st.add_slow(2.0, 3.0, 0.5)
    st.pending_cut = 4.0
    assert st.undo() == "pending_cancelled"
    assert st.pending_cut is None and len(st.slows) == 1

    assert st.undo() == "undone"
    assert st.slows == [] and st.trim_in == 1.5

    # Ограничение глубины истории MAX_HISTORY
    for _ in range(EditState.MAX_HISTORY + 15):
        st.remember()
        st.slows = [Segment(0.0, 1.0, 0.5)]
    assert len(st.history) == EditState.MAX_HISTORY

    assert st.revert_all() is True
    assert not st.has_edits() and st.undo() == "undone" and st.trim_in == 1.5


def test_audio_expands_playlist_only_folder_and_skips_bad_entries(tmp_path):
    from silven.media import expand_audio_inputs, is_audio_folder, write_m3u

    folder = tmp_path / "playlists"
    folder.mkdir()
    track = tmp_path / "track.mp3"
    track.touch()
    playlist = folder / "test.m3u8"
    playlist.write_text("file://[bad/foo\n../track.mp3\n", encoding="utf-8")
    assert is_audio_folder(folder)
    assert expand_audio_inputs([folder]) == [track.resolve()]
    assert expand_audio_inputs([playlist]) == [track.resolve()]
    local = folder / "local.mp3"
    local.touch()
    write_m3u(folder / "export.m3u8", [local, track])
    assert expand_audio_inputs([folder]) == [local.resolve()]


def test_m3u_roundtrip_special_and_missing_tracks(tmp_path):
    from silven.media import read_m3u, write_m3u

    hash_track = tmp_path / "#intro.mp3"
    space_track = tmp_path / " Трек.mp3"
    missing = tmp_path / "missing.mp3"
    hash_track.touch()
    space_track.touch()
    dst = tmp_path / "mix.m3u8"
    write_m3u(dst, [missing, hash_track, space_track])
    assert read_m3u(dst) == [hash_track.resolve(), space_track.resolve()]
    assert read_m3u(dst, include_missing=True) == [missing.resolve(), hash_track.resolve(), space_track.resolve()]


def test_m3u_keeps_existing_file_on_collision_or_failed_replace(tmp_path, monkeypatch):
    from silven import media

    dst = tmp_path / "mix.m3u8"
    dst.write_bytes(b"original playlist")
    track = tmp_path / "track.mp3"
    with pytest.raises(FileExistsError):
        media.write_m3u(dst, [track], overwrite=False)
    assert dst.read_bytes() == b"original playlist"

    def fail_replace(staged, output):
        assert staged.read_text(encoding="utf-8").startswith("#EXTM3U\n")
        assert output == dst
        raise PermissionError("locked")

    monkeypatch.setattr(media.os, "replace", fail_replace)
    with pytest.raises(PermissionError):
        media.write_m3u(dst, [track])
    assert dst.read_bytes() == b"original playlist"
    assert not list(tmp_path.glob(".silven-m3u-*"))


def test_audio_playlist_order_shuffle_and_persistence(tmp_path):
    """Живая проверка AudioPlaylist: порядок папки, шафл, ручное перемещение и загрузка."""
    from silven.audio.playlist import AudioPlaylist, apply_saved_order, playlist_key

    class MemSettings:
        def __init__(self) -> None:
            self.data: dict[str, object] = {}

        def value(self, key: str, default=None):
            return self.data.get(key, default)

        def setValue(self, key: str, value) -> None:
            self.data[key] = value

        def sync(self) -> None:
            pass

    t1, t2, t3 = tmp_path / "a.mp3", tmp_path / "b.mp3", tmp_path / "c.mp3"
    for p in (t1, t2, t3):
        p.write_bytes(b"")

    settings = MemSettings()
    pl = AudioPlaylist(settings=settings, lib_dir=tmp_path)
    try:
        idx = pl.load_tracks([t1, t2, t3], start_index=1)
        assert idx == 1 and pl.has_tracks()
        assert pl.select_index(idx) == t2
        assert playlist_key([t1, t2]) is not None

        # Перемещаем t2 на первую позицию в дефолтном порядке и сохраняем
        assert pl.move_in_default_order(1, target_pos=0) is True
        assert pl.ordered_queue == [t2, t1, t3]
        assert apply_saved_order([t1, t2, t3], settings) == [t2, t1, t3]

        # Шафл сохраняет текущий трек; перестановка и удаление в шафле забываются при его выключении
        pl.toggle_shuffle(True)
        assert pl.shuffle_enabled is True
        assert set(pl.queue) == {t1, t2, t3}
        assert pl.queue[pl.index] == t2

        # Ручное перетаскивание в шафле меняет только текущую очередь шафла, но не дефолт
        rev_order = list(reversed(range(len(pl.queue))))
        expected_shuf = [pl.queue[i] for i in rev_order]
        assert pl.reorder_from_indices(rev_order) is True
        assert pl.queue == expected_shuf
        assert pl.ordered_queue == [t2, t1, t3]

        # Play Next и удаление из очереди в шафле не трогают дефолтный ordered_queue
        other_idx = next(i for i in range(len(pl.queue)) if i != pl.index and i != pl.index + 1)
        other_path = pl.queue[other_idx]
        assert pl.play_next_in_queue(other_idx) is True
        assert pl.queue[pl.index] == t2
        assert pl.queue[pl.index + 1] == other_path
        removed_ok, was_cur = pl.remove_from_queue(pl.index + 1)
        assert removed_ok is True and was_cur is False
        assert other_path not in pl.queue and pl.ordered_queue == [t2, t1, t3]

        # Выключение шафла возвращает полный исходный дефолтный порядок
        pl.toggle_shuffle(False)
        assert pl.queue == [t2, t1, t3]
        assert pl.index == 0
        assert pl.step_index(1) == 1

        # Удаление вне шафла переключает на следующий трек и корректно опустошает очередь
        rem_cur, was_cur2 = pl.remove_from_queue(pl.index)
        assert rem_cur is True and was_cur2 is True and pl.has_tracks()
        rem_other, was_cur3 = pl.remove_from_queue(pl.index)
        assert rem_other is True and was_cur3 is True and pl.has_tracks()
        rem_last, was_cur4 = pl.remove_from_queue(pl.index)
        assert rem_last is True and was_cur4 is True and not pl.has_tracks() and pl.index == -1
    finally:
        pl.shutdown()


@pytest.mark.parametrize("data", [None, [], {"options": []}, {"pieces": [None, []]}])
def test_join_load_handles_invalid_json_structure(tmp_path, data):
    import json

    from silven import join

    path = tmp_path / "join.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert join.load(path) == ([], join.JoinOptions())
    path.write_text(
        json.dumps({"pieces": [None, {"kind": "video", "path": "clip.mp4"}], "options": []}),
        encoding="utf-8",
    )
    pieces, options = join.load(path)
    assert [piece.path for piece in pieces] == ["clip.mp4"]
    assert options == join.JoinOptions()


def test_audio_playlist_ignores_tag_read_completed_after_preview(tmp_path, monkeypatch):
    from silven.audio import playlist
    from silven.audiotags import AudioTags

    scheduled = []
    loaded = []
    monkeypatch.setattr(playlist, "read_audio_tags", lambda *_args, **_kwargs: AudioTags(title="On disk"))
    pl = playlist.AudioPlaylist(lib_dir=tmp_path, schedule_fn=lambda _delay, fn: scheduled.append(fn))
    track = tmp_path / "track.m4a"
    try:
        pl.current_path = track
        read = pl.request_tags_and_cover(track, on_loaded=lambda _path, tags: loaded.append(tags.title))
        read.result(timeout=2)
        pl.update_tags(track, AudioTags(title="Preview"))
        scheduled.pop(0)()
        assert pl.tag_cache[track].title == "Preview"
        assert loaded == []

        read = pl.request_tags_and_cover(track, on_loaded=lambda _path, tags: loaded.append(tags.title))
        read.result(timeout=2)
        scheduled.pop(0)()
        assert pl.tag_cache[track].title == "On disk"
        assert loaded == ["On disk"]
    finally:
        pl.shutdown()


def test_no_legacy_compat_wave4_markers_or_mixins():
    """В silven/ и tests/ не осталось маркеров # compat: wave4, *Mixin и WindowHost."""
    import re

    forbidden = re.compile(
        r"compat:\s*wave4|\b(?:CropMixin|EditMixin|FilesMixin|FullscreenMixin|"
        r"JoiningMixin|PlaybackMixin|SavingMixin|WindowHost)\b"
    )
    hits: list[str] = []
    for folder in (PKG, ROOT / "tests"):
        for py_file in sorted(folder.rglob("*.py")):
            if py_file == Path(__file__).resolve():
                continue
            text = py_file.read_text(encoding="utf-8")
            for idx, line in enumerate(text.splitlines(), 1):
                if forbidden.search(line):
                    hits.append(f"{py_file.relative_to(ROOT)}:{idx}: {line.strip()}")
    assert hits == []


def test_startup_timer_reports_stages(tmp_path):
    """_StartupTimer считает этапы старта и пишет компактный отчёт без загрузки PySide6."""
    from silven.app import _StartupTimer, _startup_log_requested

    assert _startup_log_requested({"--debug"}) is True
    assert _startup_log_requested({"--startup-log"}) is True

    t = _StartupTimer(enabled=True, t0=100.0)
    t.marks.extend([("bootstrap", 5.2), ("qt_app", 45.8), ("event_loop", 120.0)])
    log_file = tmp_path / "startup.log"
    report = t.flush("video", log_file=log_file)
    assert report is not None and log_file.is_file()
    content = log_file.read_text(encoding="utf-8")
    assert "mode=video" in content and "total=120.0 ms" in content
    assert "qt_app" in content and "event_loop" in content

    off = _StartupTimer(enabled=False)
    off.mark("bootstrap")
    assert off.flush("video", log_file=tmp_path / "unused.log") is None
    assert not (tmp_path / "unused.log").exists()


def test_no_duplicate_methods_in_classes():
    """В классах silven/ нет случайно перезаписанных (дублирующихся) методов вроде showEvent."""
    duplicates: list[str] = []
    for py_file in sorted(PKG.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            seen: dict[str, int] = {}
            for member in node.body:
                if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                is_accessor = any(
                    (isinstance(d, ast.Attribute) and d.attr in {"setter", "deleter", "getter"})
                    or (isinstance(d, ast.Name) and d.id == "overload")
                    for d in member.decorator_list
                )
                if is_accessor:
                    continue
                if member.name in seen:
                    duplicates.append(
                        f"{py_file.relative_to(ROOT)}:{member.lineno}: {node.name}.{member.name} "
                        f"(first defined at line {seen[member.name]})"
                    )
                else:
                    seen[member.name] = member.lineno
    assert duplicates == []


def test_no_undefined_names_in_silven():
    """Статическая AST-проверка: в silven/ нет необъявленных имён (ловит NameError без запуска Qt)."""
    import builtins

    known_builtins = set(dir(builtins)) | {
        "__file__", "__name__", "__doc__", "__package__", "__spec__", "__annotations__",
    }
    issues: list[str] = []

    for path in sorted(PKG.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mod_defs = set(known_builtins)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                mod_defs.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    mod_defs.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    for sub in ast.walk(target):
                        if isinstance(sub, ast.Name):
                            mod_defs.add(sub.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                mod_defs.add(node.target.id)
            elif isinstance(node, (ast.If, ast.Try, ast.For, ast.With)):
                for sub in ast.walk(node):
                    if isinstance(sub, (ast.Import, ast.ImportFrom)):
                        for alias in sub.names:
                            mod_defs.add(alias.asname or alias.name.split(".")[0])
                    elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        mod_defs.add(sub.name)
                    elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                        mod_defs.add(sub.id)

        def visit_scope(node, parent_defs: set[str]) -> None:
            local_defs = set(parent_defs)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                args = node.args
                for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                    local_defs.add(arg.arg)
                if args.vararg:
                    local_defs.add(args.vararg.arg)
                if args.kwarg:
                    local_defs.add(args.kwarg.arg)

            def collect(n) -> None:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    local_defs.add(n.name)
                    return
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    for alias in n.names:
                        local_defs.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    local_defs.add(n.id)
                elif isinstance(n, ast.ExceptHandler) and n.name:
                    local_defs.add(n.name)
                elif isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                    for gen in n.generators:
                        for sub in ast.walk(gen.target):
                            if isinstance(sub, ast.Name):
                                local_defs.add(sub.id)
                for child in ast.iter_child_nodes(n):
                    collect(child)

            for child in ast.iter_child_nodes(node):
                collect(child)

            def check_loads(n) -> None:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    visit_scope(n, local_defs)
                    return
                if isinstance(n, ast.ClassDef):
                    for base in n.bases:
                        check_loads(base)
                    for child in n.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            visit_scope(child, local_defs)
                    return
                if isinstance(n, ast.Lambda):
                    visit_scope(n, local_defs)
                    return
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    if n.id not in local_defs:
                        issues.append(f"{path.relative_to(ROOT)}:{n.lineno}: undefined name '{n.id}'")
                for child in ast.iter_child_nodes(n):
                    if isinstance(n, (ast.AnnAssign, ast.FunctionDef)) and child is getattr(n, "annotation", None):
                        continue
                    check_loads(child)

            body = node.body if isinstance(node.body, list) else [node.body]
            for stmt in body:
                check_loads(stmt)

        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit_scope(stmt, mod_defs)
            elif isinstance(stmt, ast.ClassDef):
                for child in stmt.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        visit_scope(child, mod_defs)

    assert not issues, "\n".join(issues)


def test_inline_setstylesheet_whitelist():
    """Этап 5 централизации темы: новые вызовы setStyleSheet() вне белого списка запрещены."""
    allowed = {
        "silven/audio/volume_overlay.py": 1,
        "silven/hub.py": 1,
        "silven/theme.py": 2,
        "silven/widgets/common.py": 3,
        "silven/widgets/controlbar.py": 1,
        "silven/widgets/editcards.py": 1,
    }
    found: dict[str, int] = {}
    for path in sorted(PKG.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        count = sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "setStyleSheet"
        )
        if count:
            found[path.relative_to(ROOT).as_posix()] = count

    violations = []
    for rel, count in sorted(found.items()):
        limit = allowed.get(rel, 0)
        if count > limit:
            violations.append(f"{rel}: {count} setStyleSheet() calls (allowed {limit})")
    assert not violations, "Unexpected inline setStyleSheet() calls:\n" + "\n".join(violations)


def test_theme_qss_dynamic_tokens():
    """theme.stylesheet() пересобирается из silven/theme_qss.py с учётом актуальных токенов."""
    from silven import theme

    saved = (theme.ACCENT, theme.ACCENT_HI, theme.TINT, theme.TINT_ALPHA, theme.PANEL, theme.PANEL_ALPHA)
    try:
        theme.customize(accent="#12ab34")
        qss = theme.stylesheet()
        assert "#12ab34" in qss
        assert "QToolTip" in qss and "#SilvenHub" in qss
    finally:
        theme.customize(accent=saved[0], tint=saved[2], tint_alpha=saved[3], panel=saved[4], panel_alpha=saved[5])
