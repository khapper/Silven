"""Надёжная синхронизация значений QSettings с обходом залипшего AccessError в Qt."""
from __future__ import annotations

import time

from PySide6.QtCore import QSettings


def _fresh_qsettings(settings: QSettings) -> QSettings:
    """Создать новый экземпляр QSettings на то же хранилище с чистым status()."""
    fmt = settings.format()
    if fmt == QSettings.NativeFormat and settings.organizationName():
        return QSettings(fmt, settings.scope(), settings.organizationName(), settings.applicationName())
    return QSettings(settings.fileName(), fmt)


def sync_setting_value(
    settings,
    key: str,
    value,
    *,
    default="",
    error_message: str,
    retries: int = 3,
    retry_delay_s: float = 0.02,
) -> None:
    """Записать и синхронизировать ключ в QSettings, защищаясь от кратких блокировок файла на Windows.

    В Qt QSettings.status() после первой ошибки записи остаётся в AccessError до конца жизни
    объекта даже после последующих успешных sync(). Повтор через свежий QSettings позволяет
    отличить реальный отказ записи от временной блокировки .ini (антивирус / индексатор) или
    прошлого залипшего статуса.
    """
    previous = settings.value(key, default)
    settings.setValue(key, value)
    settings.sync()

    status_fn = getattr(settings, "status", None)
    if not callable(status_fn):
        return
    if status_fn() == QSettings.NoError:
        return

    if isinstance(settings, QSettings):
        attempts = max(1, int(retries))
        for attempt in range(attempts):
            if attempt > 0 and retry_delay_s > 0:
                time.sleep(retry_delay_s * attempt)
            fresh = _fresh_qsettings(settings)
            fresh.setValue(key, value)
            fresh.sync()
            if fresh.status() == QSettings.NoError:
                settings.setValue(key, value)
                return

    settings.setValue(key, previous)
    if isinstance(settings, QSettings):
        rollback = _fresh_qsettings(settings)
        rollback.setValue(key, previous)
        rollback.sync()
    raise OSError(error_message)
