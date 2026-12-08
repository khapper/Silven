"""Metadata owned by the save controller for one export."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal, TypedDict

if TYPE_CHECKING:
    from ..export.ffmpeg_graph import Plan
    from ..export.model import Job
    from .edit_state import Snapshot


class ExportContext(TypedDict, total=False):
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
