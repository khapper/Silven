"""Values passed between the export worker and its UI owner."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

PreparedExport = tuple[list[list[str]], float, str]
STOPPED_MESSAGE = "Export stopped"


class ExportStatus(Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class ExportResult:
    status: ExportStatus
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status is ExportStatus.SUCCEEDED

    @classmethod
    def from_legacy(cls, ok: bool, message: str) -> ExportResult:
        if ok:
            return cls(ExportStatus.SUCCEEDED, message)
        if message == STOPPED_MESSAGE:
            return cls(ExportStatus.CANCELLED, message)
        return cls(ExportStatus.FAILED, message)
