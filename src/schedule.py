"""Расписание паузы: чистый расчёт без Tk и без системного времени."""

from __future__ import annotations

import re
from datetime import time

_HHMM = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def parse_hhmm(value: str | None) -> int | None:
    """Минуты от полуночи; ``None`` — пусто или мусор."""
    if not isinstance(value, str):
        return None
    match = _HHMM.match(value)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def schedule_state(on: str | None, off: str | None,
                   now: time) -> str:
    """Что делать сейчас: ``"on"``, ``"off"`` или ``"keep"``.

    Окно выключения — от ``off`` до ``on``. Если ``off`` позже ``on``,
    окно проходит через полночь. Границы включительные для начала:
    в минуту ``off`` уже выключаем, в минуту ``on`` уже включаем.
    Задан только один край — он действует до конца суток (после времени
    срабатывания), до этого момента состояние не трогаем.
    """
    off_min = parse_hhmm(off)
    on_min = parse_hhmm(on)
    if off_min is None and on_min is None:
        return "keep"
    now_min = now.hour * 60 + now.minute
    if off_min is None:
        return "on" if now_min >= on_min else "keep"
    if on_min is None:
        return "off" if now_min >= off_min else "keep"
    if off_min == on_min:
        return "keep"
    if off_min < on_min:
        inside = off_min <= now_min < on_min
    else:
        inside = now_min >= off_min or now_min < on_min
    return "off" if inside else "on"
