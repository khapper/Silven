"""Лёгкая проверка обновлений Silven через GitHub Releases (без автоскачивания)."""
from __future__ import annotations

import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from threading import Thread

from . import APP_NAME, __version__

GITHUB_REPO = "khapper/Silven"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
CHECK_INTERVAL_S = 24 * 60 * 60  # не чаще раза в сутки

_START_DELAY_MS = 3000
_RETRY_AFTER = 0.0


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag: str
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
    # GitHub redirects /latest to the stable tag. Stop before loading the release page.
    class _ReleaseRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    base = f"https://github.com/{repo}/releases/"
    req = urllib.request.Request(
        base + "latest", method="HEAD", headers={"User-Agent": f"{APP_NAME}/{__version__}"},
    )
    opener = urllib.request.build_opener(_ReleaseRedirect)
    try:
        with opener.open(req, timeout=timeout):
            raise ValueError("Missing GitHub release redirect")
    except urllib.error.HTTPError as exc:
        with exc:
            if exc.code == 404:
                return None
            if exc.code not in (301, 302, 303, 307, 308):
                raise
            url = urllib.parse.urljoin(req.full_url, exc.headers.get("Location", ""))
    if url.rstrip("/") == base.rstrip("/"):
        return None
    prefix = base + "tag/"
    if not url.startswith(prefix):
        raise ValueError("Unexpected GitHub release redirect")
    tag = urllib.parse.unquote(urllib.parse.urlsplit(url).path.split("/releases/tag/", 1)[1])
    if not re.fullmatch(r"[vV]?\d+(?:\.\d+)*(?:[-+][A-Za-z0-9._+-]+)?", tag):
        raise ValueError("Invalid GitHub release version")
    return ReleaseInfo(version=tag.lstrip("vV"), tag=tag, html_url=_safe_release_url(url))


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

            sub = QLabel(f"Current version: v{__version__}", card)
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
    """Schedule at most one check at a time without retaining a player window."""
    if time.monotonic() < _RETRY_AFTER or not should_check_now(cfg):
        return
    from weakref import ref

    from PySide6.QtCore import QObject, Qt, QTimer, Signal
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    owner = QApplication.instance()
    if owner is None or getattr(owner, "_silven_update_bridge", None) is not None:
        return
    fallback = ref(parent) if parent is not None else None

    class _Bridge(QObject):
        ready = Signal(object)

    bridge = _Bridge(owner)

    def _finish() -> None:
        if getattr(owner, "_silven_update_bridge", None) is bridge:
            del owner._silven_update_bridge
        bridge.deleteLater()

    def _on_ready(info) -> None:
        global _RETRY_AFTER
        _finish()
        if info is None:
            _RETRY_AFTER = time.monotonic() + 900
            return
        cfg.set("update_last_check", time.time())
        if not is_newer(info.version, __version__):
            return
        if str(getattr(cfg, "update_notified_version", "") or "") == info.version:
            return
        target = _pick_active_window(fallback() if fallback else None)
        if target is None:
            return
        show_update_toast(target, info)
        cfg.set("update_notified_version", info.version)

    bridge.ready.connect(_on_ready, Qt.QueuedConnection)
    owner._silven_update_bridge = bridge

    def _kickoff() -> None:
        if not isValid(owner):
            return
        if not should_check_now(cfg):
            _finish()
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

    QTimer.singleShot(_START_DELAY_MS, owner, _kickoff)
