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


def _command(exe_path: Path) -> str:
    """Командная строка для Run: путь в кавычках, если есть пробелы."""
    exe = str(Path(exe_path))
    if " " in exe:
        exe = f'"{exe}"'
    return f"{exe} {ARGS}"


def _parse_exe(data: str) -> str:
    """Вытащить путь из данных значения (с кавычками или без)."""
    data = data.strip()
    if data.startswith('"'):
        end = data.find('"', 1)
        return data[1:end] if end != -1 else data[1:]
    suffix = " " + ARGS
    if data.endswith(suffix):
        return data[: -len(suffix)]
    return data


def _normalised(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _read() -> str | None:
    """Данные нашего значения или None, если его нет/прочитать нельзя."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
    except OSError:
        return None
    return value if isinstance(value, str) else None


def enable(exe_path: Path) -> None:
    """Прописать запуск ``exe_path --minimized`` при входе пользователя.

    Ключ Run создаётся, если его нет; при повторном вызове значение просто
    перезаписывается.
    """
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, _command(exe_path))


def disable() -> None:
    """Убрать автозапуск. Нет значения — ничего не делает; ключ Run цел."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except OSError:
        pass


def is_enabled(exe_path: Path) -> bool:
    """Включён ли автозапуск именно для этого файла.

    Путь сравнивается нормализованным (регистр, ``/`` и ``.`` не важны),
    а не как строка: после переезда exe автозапуск считается выключенным.
    """
    data = _read()
    if data is None:
        return False
    return _normalised(_parse_exe(data)) == _normalised(exe_path)
