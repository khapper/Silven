"""Лёгкая проверка обновлений Silven через GitHub Releases (без автоскачивания)."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from threading import Thread

from . import APP_NAME, __version__

GITHUB_REPO = "khapper/Silven"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
CHECK_INTERVAL_S = 24 * 60 * 60  # не чаще раза в сутки

_CHECK_SCHEDULED = False


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag: str
    notes: str
    html_url: str


def parse_version(raw: str) -> tuple[int, ...]:
    """Извлечь числовой кортеж версии из строки вроде 'v1.2.3' или '1.2.0-beta1'."""
    text = (raw or "").strip().lstrip("vV")
    nums = [int(m) for m in re.findall(r"\d+", text.split("-", 1)[0])]
    return tuple(nums) if nums else (0,)


def is_newer(remote: str, current: str = __version__) -> bool:
    """True, если версия remote строго новее current."""
    r = parse_version(remote)
    c = parse_version(current)
    n = max(len(r), len(c))
    return r + (0,) * (n - len(r)) > c + (0,) * (n - len(c))


def _safe_release_url(url: str) -> str:
    url = (url or "").strip()
    if url == RELEASES_PAGE_URL or url.startswith(RELEASES_PAGE_URL + "/"):
        return url
    return RELEASES_PAGE_URL


def open_releases_page(info: ReleaseInfo | None = None) -> None:
    """Открыть страницу релиза Silven на GitHub в системном браузере."""
    url = _safe_release_url(info.html_url if info is not None else RELEASES_PAGE_URL)
    webbrowser.open(url)


def check_latest_release(repo: str = GITHUB_REPO, *, timeout: float = 8.0) -> ReleaseInfo | None:
    """Запросить последний стабильный релиз на GitHub. Возвращает None, если релизов нет."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{APP_NAME}/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name", "")).strip()
    version = tag.lstrip("vV")
    if not version:
        return None
    notes = str(data.get("body") or "").strip()
    html_url = _safe_release_url(str(data.get("html_url") or ""))
    return ReleaseInfo(
        version=version,
        tag=tag or f"v{version}",
        notes=notes,
        html_url=html_url,
    )


def should_check_now(cfg, *, now: float | None = None) -> bool:
    """True, если пора выполнить тихую суточную проверку обновлений."""
    if os.environ.get("SILVEN_SETTINGS"):
        return False
    if not getattr(cfg, "check_updates", True):
        return False
    cur = time.time() if now is None else now
    try:
        last = float(getattr(cfg, "update_last_check", 0.0) or 0.0)
    except (TypeError, ValueError):
        last = 0.0
    return (cur - last) >= CHECK_INTERVAL_S


def show_update_toast(parent, info: ReleaseInfo):
    """Показать ненавязчивое красивое уведомление в стиле Silven (в правом нижнем углу окна)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import (
        QApplication,
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QToolButton,
        QVBoxLayout,
        QWidget,
    )

    from . import theme
    from .paths import ASSETS_DIR

    class _UpdateToast(QWidget):
        def __init__(self, owner, rel: ReleaseInfo):
            super().__init__(
                owner,
                Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus,
            )
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WA_DeleteOnClose, True)
            self._rel = rel

            card = QFrame(self)
            card.setObjectName("UpdateToastCard")
            bg = theme._rgba(theme.PANEL, 0.94)
            card.setStyleSheet(
                f"QFrame#UpdateToastCard {{ background: {bg}; "
                f"border: 1px solid rgba(255, 255, 255, 0.14); border-radius: 14px; }}"
            )

            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.addWidget(card)

            lay = QVBoxLayout(card)
            lay.setContentsMargins(14, 12, 12, 12)
            lay.setSpacing(8)

            hdr = QHBoxLayout()
            hdr.setSpacing(8)
            ico_lbl = QLabel(card)
            ico = QIcon(str(ASSETS_DIR / "app.ico"))
            if ico.isNull():
                ico = QIcon(str(ASSETS_DIR / "logo.png"))
            ico_lbl.setPixmap(ico.pixmap(20, 20))
            hdr.addWidget(ico_lbl, 0, Qt.AlignVCenter)

            title = QLabel(f"{APP_NAME} v{rel.version} is available", card)
            title.setStyleSheet(f"color: {theme.TEXT}; font-size: 13px; font-weight: 600; background: transparent;")
            hdr.addWidget(title, 1, Qt.AlignVCenter)

            close_btn = QToolButton(card)
            close_btn.setText("✕")
            close_btn.setCursor(Qt.PointingHandCursor)
            close_btn.setFocusPolicy(Qt.NoFocus)
            close_btn.setStyleSheet(
                f"QToolButton {{ color: {theme.SECONDARY}; background: transparent; border: none; "
                "padding: 2px 4px; font-size: 11px; }}"
                f"QToolButton:hover {{ color: {theme.TEXT}; }}"
            )
            close_btn.clicked.connect(self.close)
            hdr.addWidget(close_btn, 0, Qt.AlignVCenter)
            lay.addLayout(hdr)

            summary = ""
            if rel.notes:
                lines = [ln.strip(" -*#\t") for ln in rel.notes.splitlines() if ln.strip()]
                summary = " · ".join(lines[:2])
                if len(summary) > 120:
                    summary = summary[:119] + "…"
            sub_text = summary or f"Current version: v{__version__}"
            sub = QLabel(sub_text, card)
            sub.setWordWrap(True)
            sub.setStyleSheet(f"color: {theme.SECONDARY}; font-size: 11.5px; background: transparent;")
            lay.addWidget(sub)

            btns = QHBoxLayout()
            btns.setSpacing(8)
            btns.addStretch(1)

            later = QPushButton("Later", card)
            later.setCursor(Qt.PointingHandCursor)
            later.setFocusPolicy(Qt.NoFocus)
            later.setProperty("flat", True)
            later.clicked.connect(self.close)

            open_btn = QPushButton("Open GitHub", card)
            open_btn.setCursor(Qt.PointingHandCursor)
            open_btn.setFocusPolicy(Qt.NoFocus)
            open_btn.setProperty("primary", True)
            open_btn.clicked.connect(self._on_open)

            btns.addWidget(later)
            btns.addWidget(open_btn)
            lay.addLayout(btns)

            self.setFixedWidth(320)
            self.adjustSize()
            self._place(owner)

        def _place(self, owner) -> None:
            if owner is not None and owner.isVisible() and not owner.isMinimized():
                g = owner.frameGeometry()
                x = g.right() - self.width() - 18
                y = g.bottom() - self.height() - 18
            else:
                scr = QApplication.primaryScreen()
                area = scr.availableGeometry() if scr is not None else None
                if area is None:
                    return
                x = area.right() - self.width() - 18
                y = area.bottom() - self.height() - 18
            self.move(QPoint(max(0, x), max(0, y)))

        def _on_open(self) -> None:
            open_releases_page(self._rel)
            self.close()

    toast = _UpdateToast(parent, info)
    toast.show()
    if parent is not None:
        parent._silven_update_toast = toast
    return toast


def _pick_active_window(fallback=None):
    """Выбрать текущее видимое не свёрнутое окно приложения для привязки тоста."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    app = QApplication.instance()
    candidates = []
    if app is not None:
        active = app.activeWindow()
        if active is not None:
            candidates.append(active)
        candidates.extend(app.topLevelWidgets())
    if fallback is not None:
        candidates.append(fallback)
    for win in candidates:
        if win is None or not isValid(win):
            continue
        if not win.isVisible() or win.isMinimized():
            continue
        if win.windowFlags() & Qt.Tool:
            continue
        return win
    return None


def schedule_update_check(parent, cfg) -> None:
    """Один раз за запуск (и не чаще раза в сутки) тихо проверить GitHub и показать лёгкий тост."""
    global _CHECK_SCHEDULED
    if _CHECK_SCHEDULED or not should_check_now(cfg):
        return
    from PySide6.QtCore import QObject, QTimer, Signal
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    app = QApplication.instance()
    owner = app if app is not None else parent
    if owner is None:
        return
    _CHECK_SCHEDULED = True

    class _Bridge(QObject):
        ready = Signal(object)

    bridge = _Bridge(owner)

    def _on_ready(info) -> None:
        cfg.set("update_last_check", time.time())
        if info is None or not is_newer(info.version, __version__):
            return
        if str(getattr(cfg, "update_notified_version", "") or "") == info.version:
            return
        target = _pick_active_window(parent)
        if target is None:
            return
        show_update_toast(target, info)
        cfg.set("update_notified_version", info.version)

    bridge.ready.connect(_on_ready)
    owner._silven_update_bridge = bridge

    def _kickoff() -> None:
        if not isValid(owner) or not should_check_now(cfg):
            return

        def worker() -> None:
            try:
                info = check_latest_release()
            except Exception:
                info = None
            try:
                if isValid(bridge):
                    bridge.ready.emit(info)
            except RuntimeError:
                pass

        Thread(target=worker, daemon=True).start()

    QTimer.singleShot(3000, owner, _kickoff)
