"""Persistent client settings backed by QSettings (macOS: ~/Library/Preferences)."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QByteArray, QSettings

IINA_DEFAULT = "/Applications/IINA.app/Contents/MacOS/iina-cli"

DEFAULTS: dict[str, Any] = {
    "connection/server": "ws://localhost:8080/server",
    "connection/user": "",
    "connection/pass": "",
    "connection/group": "default",
    "video/url": "",
    "sync/drift_threshold": 0.75,
    "sync/ping_interval_ms": 1000,
    "sync/correct_interval_ms": 5000,
    "player/backend": "auto",
    "player/iina_path": IINA_DEFAULT,
    "player/mpv_path": "",
}


class Settings:
    def __init__(self) -> None:
        self._settings = QSettings("go_rsp", "client")

    def value(self, key: str) -> Any:
        default = DEFAULTS[key]
        if isinstance(default, bool):
            return self._settings.value(key, default, type=bool)
        if isinstance(default, float):
            return self._settings.value(key, default, type=float)
        if isinstance(default, int):
            return self._settings.value(key, default, type=int)
        return self._settings.value(key, default, type=str)

    def set(self, key: str, value: Any) -> None:
        self._settings.setValue(key, value)

    def sync(self) -> None:
        self._settings.sync()

    def geometry(self) -> QByteArray | None:
        value = self._settings.value("window/geometry")
        return value if isinstance(value, QByteArray) else None

    def set_geometry(self, geometry: QByteArray) -> None:
        self._settings.setValue("window/geometry", geometry)
