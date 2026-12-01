"""Типизированная модель настроек Ambilight.

Поля повторяют ключи :data:`paths.DEFAULT_CONFIG`. Загрузка из словаря не
падает на мусоре: значение неверного типа заменяется умолчанием этого поля,
а числа по возможности приводятся к ``int``/``float``. :meth:`Settings.clamp`
возвращает новую модель с допустимыми значениями, не меняя исходную.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace

_MODES = ("top", "average", "edge")
_SHUTDOWNS = ("all", "rear")


def _as_int(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value: object, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _as_str(value: object, default: str) -> str:
    return value if isinstance(value, str) else default


def _as_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    return default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass
class Settings:
    """Настройки приложения в том же виде, что и ``config.json``."""

    ip: str = ""
    fps: int = 30
    fps_idle: int = 10
    monitor: int = 1
    mode: str = "top"
    top: float = 0.15
    zones: int = 3
    bright: int = 100
    saturation: float = 1.5
    min_bright: int = 0
    shutdown: str = "rear"
    smooth_ms: int = 200
    device_model: str = ""
    autostart: bool = False
    language: str = ""
    paused: bool = False
    front_bright: int = 60
    front_ct: int = 4000
    front_on: bool = True
    schedule_on: str = ""
    schedule_off: str = ""
    check_updates: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, object] | None) -> "Settings":
        """Собрать настройки из словаря; неизвестные ключи игнорируются.

        Импорт конфига не должен ронять приложение, поэтому кривое значение
        поля (``"zones": "три"``, ``"bright": null``) даёт умолчание именно
        этого поля, а не исключение. Числа из строк приводятся к числу.
        """
        if not isinstance(data, Mapping):
            data = {}
        default = cls()
        return cls(
            ip=_as_str(data.get("ip"), default.ip),
            fps=_as_int(data.get("fps"), default.fps),
            fps_idle=_as_int(data.get("fps_idle"), default.fps_idle),
            monitor=_as_int(data.get("monitor"), default.monitor),
            mode=_as_str(data.get("mode"), default.mode),
            top=_as_float(data.get("top"), default.top),
            zones=_as_int(data.get("zones"), default.zones),
            bright=_as_int(data.get("bright"), default.bright),
            saturation=_as_float(data.get("saturation"), default.saturation),
            min_bright=_as_int(data.get("min_bright"), default.min_bright),
            shutdown=_as_str(data.get("shutdown"), default.shutdown),
            smooth_ms=_as_int(data.get("smooth_ms"), default.smooth_ms),
            device_model=_as_str(data.get("device_model"), default.device_model),
            autostart=_as_bool(data.get("autostart"), default.autostart),
            language=_as_str(data.get("language"), default.language),
            paused=_as_bool(data.get("paused"), default.paused),
            front_bright=_as_int(data.get("front_bright"), default.front_bright),
            front_ct=_as_int(data.get("front_ct"), default.front_ct),
            front_on=_as_bool(data.get("front_on"), default.front_on),
            schedule_on=_as_str(data.get("schedule_on"), default.schedule_on),
            schedule_off=_as_str(data.get("schedule_off"), default.schedule_off),
            check_updates=_as_bool(data.get("check_updates"),
                                   default.check_updates),
        )

    def to_dict(self) -> dict:
        """Все поля в формате ``config.json`` — без лишних ключей."""
        return asdict(self)

    def clamp(self) -> "Settings":
        """Новая модель с допустимыми значениями; исходная не меняется.

        Границы: ``zones`` 1–4 (2 и 4 сохраняются, без округления), ``bright``
        0–100, ``saturation`` 1.0–2.5, ``top`` 0.05–1.0, ``fps`` 5–60,
        ``min_bright`` 0–50, ``smooth_ms`` 20–1000, ``front_bright`` 1–100,
        ``front_ct`` 2700–6500, ``fps_idle`` 2–30, ``monitor`` 1–8.
        Неизвестный режим — ``top``,
        неизвестное поведение при выключении — ``rear``.
        """
        return replace(
            self,
            zones=_clamp(self.zones, 1, 4),
            bright=_clamp(self.bright, 0, 100),
            saturation=_clamp(self.saturation, 1.0, 2.5),
            top=_clamp(self.top, 0.05, 1.0),
            fps=_clamp(self.fps, 5, 60),
            fps_idle=_clamp(self.fps_idle, 2, 30),
            monitor=_clamp(self.monitor, 1, 8),
            min_bright=_clamp(self.min_bright, 0, 50),
            smooth_ms=_clamp(self.smooth_ms, 20, 1000),
            front_bright=_clamp(self.front_bright, 1, 100),
            front_ct=_clamp(self.front_ct, 2700, 6500),
            mode=self.mode if self.mode in _MODES else "top",
            shutdown=self.shutdown if self.shutdown in _SHUTDOWNS else "rear",
        )

    def zones_label(self) -> str:
        """Ключ i18n для подписи про крутилку под текущее число зон.

        Одна зона — крутилка работает всегда. Две и больше (включая
        импортированные 2 и 4: они не округляются) блокируют её между
        кадрами, поэтому подпись честно говорит про статичный экран.
        """
        return "dial_works" if self.zones == 1 else "dial_static"
