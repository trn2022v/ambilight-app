"""Переезд с установки старого скрипта.

Старый движок держит UDP-сессию лампы: пока он жив, лампа игнорирует TCP,
поэтому поиск и ``--restore`` молча не работают. При первом запуске нового
приложения миграция:

1. останавливает старый движок (``stop.flag`` рядом с его ``ambilight.py``),
2. убирает старый ярлык ``Startup\\Ambilight.lnk``,
3. переносит ``config.json`` из папки рядом с ``.exe`` или из известной папки
   старого скрипта,
4. прописывает автозапуск нового приложения,
5. ставит маркер ``%LOCALAPPDATA%\\Ambilight\\migrated.flag``.

Повторный запуск маркер видит и ничего не делает. Все шаги — best-effort:
исключение наружу не выходит, оно только оставляет свой флаг ``False`` (и не
даёт записать маркер, чтобы попробовать ещё раз при следующем запуске).
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import autostart
import paths

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
POWERSHELL = "powershell"
PS_UTF8 = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "

# Сколько ждать штатного выхода старого движка после stop.flag.
STOP_WAIT = 4.0
POLL_INTERVAL = 0.2
# TerminateProcess асинхронен: после него процессу нужно время на teardown.
SETTLE_WAIT = 1.0

_PROCESS_LIST = (
    "Get-CimInstance Win32_Process | "
    "Where-Object { $_.CommandLine -like '*ambilight*' } | "
    "Select-Object ProcessId,CommandLine,ExecutablePath | "
    "ConvertTo-Json -Compress"
)

_SHORTCUT_READ = (
    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AMBI_SHORTCUT); "
    'Write-Output ($s.TargetPath + "`n" + $s.Arguments)'
)

_STILL_ACTIVE = 259
_ERROR_INVALID_PARAMETER = 87
_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_TERMINATE = 0x0001


# --- пути по умолчанию ---------------------------------------------------

def app_dir() -> Path:
    """Папка нового приложения (в собранном виде — рядом с ``.exe``)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def startup_dir() -> Path:
    """Папка автозапуска текущего пользователя."""
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    return root / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


# --- PowerShell ----------------------------------------------------------

def _powershell(command: str, *, env: dict | None = None,
                timeout: float = 15.0) -> str:
    """Выполнить команду PowerShell и вернуть stdout в UTF-8.

    Ненулевой код возврата — ошибка (например, недоступный WMI), а не пустой
    результат: ``CalledProcessError`` поднимается, чтобы миграция не приняла
    «не удалось перечислить процессы» за «старых процессов нет».
    """
    completed = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
         PS_UTF8 + command],
        capture_output=True, timeout=timeout, env=env,
        creationflags=NO_WINDOW,
    )
    completed.check_returncode()
    return completed.stdout.decode("utf-8", "replace")


# --- старый движок -------------------------------------------------------

# Кем мог быть запущен старый скрипт. Редактор (``code ambilight.py``),
# отладчик и обёртка ``pwsh -File`` в этот список не входят: их нельзя
# завершать принудительно — в них может быть несохранённая работа.
_ENGINE_IMAGES = {"python", "pythonw", "ambilight"}


def _image_name(command_line: str, executable: object = None) -> str:
    """Имя образа процесса без ``.exe`` или ``""``, если не опознан."""
    candidates: list[str] = []
    if isinstance(executable, str) and executable.strip():
        candidates.append(executable)
    text = command_line.strip()
    if text:
        if text.startswith('"'):
            end = text.find('"', 1)
            candidates.append(text[1:end] if end != -1 else text[1:])
        else:
            candidates.append(text.split()[0])
    for candidate in candidates:
        name = Path(candidate.replace("/", "\\")).name.lower()
        if name.endswith(".exe"):
            name = name[:-4]
        if name in _ENGINE_IMAGES:
            return name
    return ""


def _is_old_engine(command_line: object, executable: object = None) -> bool:
    """Достаточно ли доказательств, что это старый движок.

    Нужны оба признака: образ процесса — Python или ``ambilight.exe``, и
    аргумент-скрипт — существующий файл с именем ровно ``ambilight.py``.
    Всё остальное (редактор, отладчик, чужая обёртка) не трогаем: лучше
    оставить старый движок живым, чем убить чужой процесс.
    """
    if not isinstance(command_line, str):
        return False
    text = command_line.replace("/", "\\").lower()
    if "--engine" in text:
        return False
    if not _image_name(command_line, executable):
        return False
    script = _script_name(command_line)
    if script is None or Path(script).name.lower() != "ambilight.py":
        return False
    return bool(_script_dirs(command_line, executable))


def _script_name(command_line: str) -> str | None:
    """Путь к ``ambilight.py`` из командной строки (в кавычках или без)."""
    match = re.search(
        r'"([^"]*?ambilight\.py)"|(\S*?ambilight\.py)',
        command_line, re.IGNORECASE)
    if match is None:
        return None
    return (match.group(1) or match.group(2) or "").strip()


def _script_dirs(command_line: str, executable: object = None) -> list[Path]:
    """Папки, где может лежать старый скрипт (для ``stop.flag``)."""
    script = _script_name(command_line)
    path = Path(script) if script else None
    if path is not None and path.is_absolute():
        try:
            return [path.parent] if path.is_file() else []
        except OSError:
            return []

    bases: list[Path] = []
    if isinstance(executable, str) and executable:
        exe = Path(executable)
        if exe.is_absolute():
            bases.append(exe.parent)
    bases += [Path.home() / "Documents" / "ambilight", Path.cwd()]

    dirs: list[Path] = []
    for base in bases:
        candidate = base / path if path is not None else base
        try:
            found = candidate.is_file()
        except OSError:
            found = False
        if found and candidate.parent not in dirs:
            dirs.append(candidate.parent)
    return dirs


def _remove_stale_stop_flags() -> None:
    """Убрать ``stop.flag`` из известных папок старого скрипта.

    Нужно на пути «старых процессов уже нет»: флаг мог остаться от прошлой
    неудачной попытки, и тогда вручную запущенная старая установка вышла бы
    сразу же.
    """
    home = Path.home()
    for directory in (home / "Documents" / "ambilight",
                      home / "Desktop" / "ambilight", app_dir()):
        try:
            (Path(directory) / "stop.flag").unlink(missing_ok=True)
        except OSError:
            pass


def _list_processes() -> list[tuple[int, str, str | None]]:
    """Процессы с ``ambilight`` в командной строке: ``(pid, cmdline, exe)``."""
    text = _powershell(_PROCESS_LIST).strip()
    if not text or text == "null":
        return []
    data = json.loads(text)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    result = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            pid = int(item.get("ProcessId"))
        except (TypeError, ValueError):
            continue
        command = item.get("CommandLine")
        executable = item.get("ExecutablePath")
        result.append((pid, command if isinstance(command, str) else "",
                       executable if isinstance(executable, str) else None))
    return result


def _pid_alive(pid: int) -> bool:
    """Жив ли процесс (Windows; без psutil).

    Не удалось открыть процесс по причине, отличной от «его больше нет», —
    это не «мёртв»: вызывающий должен узнать о проблеме, а не решить, что
    старый движок остановлен.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int,
                                     ctypes.c_ulong]
    handle = kernel32.OpenProcess(
        _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
    if not handle:
        error = ctypes.get_last_error()
        if error == _ERROR_INVALID_PARAMETER:
            return False
        raise OSError(error, f"OpenProcess({pid}) failed")
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            error = ctypes.get_last_error()
            raise OSError(error, f"GetExitCodeProcess({pid}) failed")
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _terminate_pid(pid: int) -> None:
    """Завершить процесс принудительно (последняя мера)."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int,
                                     ctypes.c_ulong]
    handle = kernel32.OpenProcess(_PROCESS_TERMINATE, 0, int(pid))
    if not handle:
        return
    try:
        kernel32.TerminateProcess(ctypes.c_void_p(handle), 1)
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def stop_old_engine(*, wait: float = STOP_WAIT, _list=None, _alive=None,
                    _terminate=None, _sleep=time.sleep) -> bool:
    """Остановить старый скрипт: ``stop.flag``, ожидание, затем terminate.

    ``_list``/``_alive``/``_terminate``/``_sleep`` — точки подмены для тестов;
    по умолчанию используются реальные процессы. ``True`` означает, что
    старый движок найден и подтверждённо остановлен; ``False`` — что его не
    было. Ошибка перечисления процессов или живой процесс после terminate
    поднимают исключение: вызывающий (:func:`run`) тогда не ставит маркер и
    повторит попытку при следующем запуске.
    """
    list_processes = _list if _list is not None else _list_processes
    alive = _alive if _alive is not None else _pid_alive
    terminate = _terminate if _terminate is not None else _terminate_pid

    processes = list(list_processes())
    targets = [(pid, cmd, exe) for pid, cmd, exe in processes
               if _is_old_engine(cmd, exe)]
    if not targets:
        _remove_stale_stop_flags()
        return False

    flags: list[Path] = []
    for _pid, command, executable in targets:
        for directory in _script_dirs(command, executable):
            flag = directory / "stop.flag"
            try:
                flag.write_text("1", encoding="utf-8")
            except OSError:
                continue
            flags.append(flag)

    pids = [pid for pid, _cmd, _exe in targets]
    deadline = time.monotonic() + max(0.0, float(wait))
    while time.monotonic() < deadline:
        if not any(alive(pid) for pid in pids):
            break
        _sleep(POLL_INTERVAL)

    for pid in pids:
        if alive(pid):
            try:
                terminate(pid)
            except Exception:
                pass                       # проверка ниже поднимет ошибку

    # TerminateProcess асинхронен: даём процессу короткое время на teardown.
    # Ошибка доступа во время teardown — не повод объявлять провал сразу.
    settle_deadline = time.monotonic() + max(0.0, SETTLE_WAIT)
    last_error: Exception | None = None
    while True:
        try:
            still_alive = any(alive(pid) for pid in pids)
        except Exception as exc:
            still_alive = True
            last_error = exc
        if not still_alive:
            break
        if time.monotonic() >= settle_deadline:
            if last_error is not None:
                raise last_error
            raise RuntimeError("old engine is still running after terminate")
        _sleep(POLL_INTERVAL)

    for flag in flags:
        try:
            flag.unlink(missing_ok=True)
        except OSError:
            pass
    return True


# --- старый ярлык --------------------------------------------------------

def _shortcut_info(path: Path) -> tuple[str, str] | None:
    """``(target, arguments)`` ярлыка или ``None``, если прочитать нельзя."""
    environment = dict(os.environ)
    environment["AMBI_SHORTCUT"] = str(path)
    try:
        text = _powershell(_SHORTCUT_READ, env=environment)
    except (OSError, subprocess.SubprocessError):
        return None
    text = text.strip("\r\n")
    if not text:
        return None
    target, _, arguments = text.partition("\n")
    return target.strip(), arguments.strip()


def _is_old_shortcut(info: tuple[str, str] | None) -> bool:
    """Ведёт ли ярлык на старый скрипт.

    Новое приложение (``Ambilight.exe --minimized``) не содержит
    ``ambilight.py`` и остаётся на месте. Нечитаемый ярлык тоже остаётся:
    удалять можно только то, что точно принадлежит старой установке.
    """
    if info is None:
        return False
    target, arguments = info
    text = f"{target} {arguments}".replace("/", "\\").lower()
    return "ambilight.py" in text


def remove_old_shortcut(startup: Path,
                        resolve=None) -> bool:
    """Удалить ``Startup\\Ambilight.lnk`` старого скрипта; иначе ничего.

    ``resolve`` — подмена чтения ярлыка в тестах. Отсутствующая папка,
    отсутствующий или нечитаемый ярлык не бросают исключение: без
    доказательства, что ярлык старый, файл не трогаем.
    """
    resolver = resolve if resolve is not None else _shortcut_info
    lnk = Path(startup) / "Ambilight.lnk"
    try:
        if not lnk.is_file():
            return False
    except OSError:
        return False

    try:
        info = resolver(lnk)
    except (OSError, subprocess.SubprocessError):
        info = None
    if not _is_old_shortcut(info):
        return False

    try:
        lnk.unlink()
    except OSError:
        return False
    return True


# --- старый конфиг -------------------------------------------------------

def _legacy_config_paths(exe_dir: Path) -> list[Path]:
    """Где искать старый ``config.json``: сначала рядом с exe, потом профиль."""
    home = Path.home()
    return [
        Path(exe_dir) / "config.json",
        home / "Documents" / "ambilight" / "config.json",
        home / "Desktop" / "ambilight" / "config.json",
    ]


def import_legacy_config(exe_dir: Path) -> bool:
    """Перенести первый читаемый старый конфиг в новый, если нового нет.

    ``True`` — значения перенесены и записаны. Существующий новый конфиг не
    перезаписывается: пользователь мог уже настроить приложение.
    """
    try:
        if paths.app_config_path().is_file():
            return False
    except OSError:
        pass

    legacy = paths.import_legacy(_legacy_config_paths(exe_dir))
    if legacy is None:
        return False

    config = dict(paths.DEFAULT_CONFIG)
    config.update({key: value for key, value in legacy.items()
                   if key in config})
    paths.save_config(config)
    return True


# --- вход ----------------------------------------------------------------

def run(exe_dir: Path, startup_dir: Path, kill_old=stop_old_engine, *,
        enable_autostart=None) -> dict:
    """Выполнить миграцию один раз; вернуть, что удалось сделать.

    ``kill_old`` инкапсулирует поиск старого процесса, ``stop.flag`` и
    ожидание. ``enable_autostart`` — подмена записи автозапуска в тестах;
    по умолчанию :func:`autostart.enable` для текущего ``sys.executable``.
    Автозапуск включается только если что-то действительно перенесено:
    новому пользователю без старой установки окно не навязывает его.
    Исключения наружу не выходят.
    """
    result = {"stopped_old": False, "removed_lnk": False, "imported": False}
    marker = paths.local_dir() / "migrated.flag"
    try:
        if marker.exists():
            return result
    except OSError:
        pass

    ok = True

    try:
        result["stopped_old"] = bool(kill_old())
    except Exception:
        ok = False

    try:
        result["removed_lnk"] = bool(remove_old_shortcut(startup_dir))
    except Exception:
        ok = False

    try:
        result["imported"] = bool(import_legacy_config(exe_dir))
    except Exception:
        ok = False

    if ok and (result["imported"] or result["stopped_old"]
               or result["removed_lnk"]):
        # Автозапуск включаем только когда действительно переехали со старой
        # установки. Новому пользователю без старой версии окно оставляет
        # галочку выключенной — и реестр не должен говорить обратное.
        enable = enable_autostart if enable_autostart is not None else autostart.enable
        try:
            enable(sys.executable)
            config = paths.load_config()
            config["autostart"] = True
            paths.save_config(config)
        except Exception:
            ok = False

    if ok:
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1", encoding="utf-8")
        except OSError:
            pass

    return result
