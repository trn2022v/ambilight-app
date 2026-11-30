"""Автозапуск GUI Ambilight.

Значение живёт в ветке ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run``:
это настройка текущего пользователя, права администратора не нужны.
Формат данных — командная строка с флагом ``--minimized``: при входе в
систему окно должно появиться свёрнутым.

Записи старых версий (``Ambilight Ambient`` и т.п.) сюда не входят — здесь
только одно значение :data:`VALUE_NAME`.
"""

from __future__ import annotations

import os
import winreg
from pathlib import Path

VALUE_NAME = "Ambilight"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
ARGS = "--minimized"


def _command(exe_path: Path, *args: str) -> str:
    """Командная строка для Run: каждая часть в кавычках, если есть пробелы."""
    parts = [str(exe_path), *(str(arg) for arg in args), ARGS]
    return " ".join(f'"{part}"' if " " in part else part for part in parts)


def _canonical(text: str) -> str:
    """Одинаковый вид командной строки: регистр и лишние пробелы не важны."""
    return os.path.normcase(" ".join(text.split()))


def _read() -> str | None:
    """Данные нашего значения или None, если его нет/прочитать нельзя."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
    except OSError:
        return None
    return value if isinstance(value, str) else None


def enable(exe_path: Path, *args: str) -> None:
    """Прописать запуск ``exe_path args… --minimized`` при входе пользователя.

    ``args`` нужны запуску из исходников: там образ — ``pythonw.exe``, а
    скрипт ``app.py`` передаётся отдельным аргументом. Ключ Run создаётся,
    если его нет; при повторном вызове значение просто перезаписывается.
    """
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ,
                          _command(exe_path, *args))


def disable() -> None:
    """Убрать автозапуск. Нет значения — ничего не делает; ключ Run цел."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except OSError:
        pass


def is_registered() -> bool:
    """Есть ли наше значение в Run — независимо от того, куда оно ведёт."""
    return _read() is not None


def is_enabled(exe_path: Path, *args: str) -> bool:
    """Включён ли автозапуск именно для этой команды.

    Сравнивается вся командная строка, а не только ``.exe``: запуск из
    исходников — это ``pythonw.exe app.py --minimized``, и запись, ведущая
    на другой скрипт, автозапуском этого приложения не является. Регистр,
    ``/`` и лишние пробелы не важны; после переезда exe значение не совпадёт.
    """
    data = _read()
    if data is None:
        return False
    return _canonical(data) == _canonical(_command(exe_path, *args))
