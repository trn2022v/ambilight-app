"""Пути и конфиг приложения Ambilight.

Настройки: ``%APPDATA%\\Ambilight\\config.json``.
Служебные файлы (лог, статус): ``%LOCALAPPDATA%\\Ambilight\\``.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

APP_NAME = "Ambilight"

DEFAULT_CONFIG = {
    "ip": "",
    "fps": 30,
    "fps_idle": 10,
    "monitor": 1,
    "mode": "top",
    "top": 0.15,
    "zones": 3,
    "bright": 100,
    "saturation": 1.5,
    "min_bright": 0,
    "shutdown": "rear",
    "smooth_ms": 200,
    "device_model": "",
    "autostart": False,
    "language": "",
    "paused": False,
    "front_bright": 60,
    "front_ct": 4000,
    "front_on": True,
    "schedule_on": "",
    "schedule_off": "",
    "check_updates": True,
}


def _base_dir(env_var: str, fallback: str) -> Path:
    base = os.environ.get(env_var)
    if base:
        return Path(base)
    return Path.home() / "AppData" / fallback


def app_config_path() -> Path:
    """Путь к файлу настроек: ``%APPDATA%\\Ambilight\\config.json``."""
    return _base_dir("APPDATA", "Roaming") / APP_NAME / "config.json"


def local_dir() -> Path:
    """Папка служебных файлов: ``%LOCALAPPDATA%\\Ambilight``."""
    return _base_dir("LOCALAPPDATA", "Local") / APP_NAME


def front_file_path(status_path: str | Path) -> Path:
    """Файл переднего света — рядом с ``status.json``.

    Движок и окно должны прийти к одному пути, не договариваясь флагом:
    ``--status`` уже задаёт папку служебных файлов, и ``front.json`` живёт
    там же.
    """
    return Path(status_path).parent / "front.json"


def _sweep_front_temps(path: Path, max_age: float = 60.0) -> None:
    """Убрать брошенные ``.front.json.*.tmp`` старше минуты.

    Упавший процесс (или занятый файл) мог оставить временный файл рядом;
    сам он уже не нужен. Свежие не трогаем — возможно, это активная запись
    другого экземпляра.
    """
    prefix, suffix = f".{path.name}.", ".tmp"
    cutoff = time.time() - max_age
    try:
        entries = list(path.parent.iterdir())
    except OSError:
        return
    for entry in entries:
        if not (entry.name.startswith(prefix) and entry.name.endswith(suffix)):
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
        except OSError:
            continue


def save_front(path: str | Path, bright: int, ct: int,
               on: bool | None = None) -> None:
    """Записать яркость/температуру переднего света.

    Без ``fsync``: файл читается движком раз в 200 мс, а потеря записи при
    отключении питания лечится следующим изменением слайдера. Атомарная
    подмена через ``os.replace`` остаётся — частично записанный JSON движок
    всё равно считал бы «значений нет».
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _sweep_front_temps(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.",
                               suffix=".tmp")
    try:
        payload = {"bright": int(bright), "ct": int(ct)}
        if on is not None:
            payload["on"] = bool(on)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_config() -> dict:
    """Настройки по умолчанию плюс то, что лежит в файле.

    Отсутствующий, нечитаемый или битый файл — не ошибка: возвращаются
    умолчания (и всё, что удалось прочитать корректно).
    """
    cfg = dict(DEFAULT_CONFIG)
    path = app_config_path()
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return cfg
    if isinstance(data, dict):
        cfg.update(data)
    return cfg


def save_config(cfg: dict, path: Path | None = None) -> None:
    """Записать настройки атомарно, создав папку при необходимости.

    Данные пишутся во временный файл рядом с целевым, сбрасываются на диск
    (``fsync``) и только потом подменяют ``config.json`` через ``os.replace``.
    Прерванная запись не может оставить пустой или обрезанный конфиг: старый
    файл цел, временный — удаляется.

    ``path`` нужен окну с явно заданным конфигом (тесты, перенос настроек);
    без него пишется обычный ``app_config_path()``.
    """
    path = Path(path) if path is not None else app_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def import_legacy(paths_: list[Path]) -> dict | None:
    """Прочитать первый существующий файл из списка кандидатов.

    Битый файл пропускается — пробуем следующий. Если ничего не прочиталось,
    возвращается ``None``. Исключения наружу не выходят.
    """
    for path in paths_:
        try:
            if not Path(path).is_file():
                continue
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None
