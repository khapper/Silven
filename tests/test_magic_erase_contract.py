"""Contract tests for the independently delegated photo operation."""
from threading import Event

import pytest


def test_magic_erase_preserves_source_and_does_not_cross_a_diagonal():
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QImage

    from silven.photo_algorithms.magic_erase import erase_color

    image = QImage(3, 3, QImage.Format_RGBA8888)
    image.fill(Qt.blue)
    image.setPixelColor(0, 0, Qt.red)
    image.setPixelColor(1, 0, Qt.red)
    image.setPixelColor(2, 1, Qt.red)
    source = image.copy()

    result = erase_color(image, QPoint(0, 0), 0)
    assert result.size() == image.size()
    assert image == source
    assert result.pixelColor(0, 0).alpha() == result.pixelColor(1, 0).alpha() == 0
    assert result.pixelColor(2, 1) == Qt.red
    assert result.pixelColor(1, 1) == Qt.blue


def test_magic_erase_returns_null_on_cancel_or_invalid_seed():
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QImage

    from silven.photo_algorithms.magic_erase import erase_color

    image = QImage(2, 2, QImage.Format_RGBA8888)
    image.fill(Qt.red)
    cancelled = Event()
    cancelled.set()
    assert erase_color(image, QPoint(0, 0), 0, cancel=cancelled).isNull()
    assert erase_color(image, QPoint(-1, 0), 0).isNull()
    image.setPixelColor(0, 0, Qt.transparent)
    assert erase_color(image, QPoint(0, 0), 0).isNull()


def test_magic_erase_delegation_scope_rejects_files_and_imports(tmp_path):
    from scripts.module_scope import MAGIC_ERASER, check_scope, stage_scope

    candidate = tmp_path / "candidate"
    stage_scope(candidate, "magic-erase")
    check_scope(candidate, "magic-erase")

    core = candidate / "silven" / "photo.py"
    core.write_text("# out of scope", encoding="utf-8")
    with pytest.raises(ValueError, match="Path is outside scope"):
        check_scope(candidate, "magic-erase")
    core.unlink()

    algorithm = candidate / MAGIC_ERASER
    with algorithm.open("a", encoding="utf-8") as file:
        file.write("\nfrom silven.photo import PhotoView\n")
    with pytest.raises(ValueError, match="import is outside the algorithm boundary"):
        check_scope(candidate, "magic-erase")
