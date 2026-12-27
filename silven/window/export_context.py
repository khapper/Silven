"""Общие параметры текущего окна и контекст отдельного запуска экспорта."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal, TypedDict

if TYPE_CHECKING:
    from ..export.ffmpeg_graph import Plan
    from ..export.model import Job
    from ..joinwindow import JoinWindow
    from .edit_state import Snapshot


@dataclass
class ExportState:
    """Состояние окна вне истории монтажа. Custom сохраняется при смене файла."""

    custom: dict[str, Any] | None = None
    source_size: int = 0
    last_saved: Path | None = None

    def update_source_size(self, path: str | None) -> None:
        try:
            self.source_size = Path(path).stat().st_size if path else 0
        except OSError:
            self.source_size = 0


class ExportContext(TypedDict, total=False):
    join_window: JoinWindow
    mode: Literal["copy", "replace", "join"]
    job: Job
    tries: int
    src: Path
    src_sig: tuple[int, int] | None
    dst: Path
    final: Path
    out: Path
    staged: bool
    tmp: Path
    workdir: str
    snapshot: Snapshot
    size_checked_dst: Path
    budget_job: Job
    hardware_used: str
    encoder_note: str
    over: str
    replan: Callable[[Job], Plan]
