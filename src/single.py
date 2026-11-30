"""Второй экземпляр GUI.

Один именованный мьютекс на сессию пользователя. Имя GUI —
``Local\\AmbilightApp``. Мьютекс движка (``Local\\AmbilightAmbient``) занят
уже запущенным движком — переиспользовать его нельзя, иначе дочерний движок
увидел бы «второй экземпляр» и сразу завершился.
"""

from __future__ import annotations

import ctypes

MUTEX_NAME = "Local\\AmbilightApp"
ERROR_ALREADY_EXISTS = 183      # мьютекс с таким именем уже был создан

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.restype = ctypes.c_void_p
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
_kernel32.CloseHandle.restype = ctypes.c_bool
_kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


def acquire(name: str) -> object | None:
    """Захватить мьютекс ``name``.

    Возвращает handle, который надо отдать в :func:`release`, или ``None`,
    если экземпляр уже работает (handle в этом случае закрываем сами —
    иначе мьютекс жил бы до конца процесса).
    """
    handle = _kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None
    # Снимок ошибки сразу после вызова: use_last_error хранит её отдельно
    # от общего LastError, который перезаписывают другие вызовы.
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(ctypes.c_void_p(handle))
        return None
    return handle


def release(handle: object | None) -> None:
    """Освободить мьютекс. ``None`` — не ошибка."""
    if handle:
        _kernel32.CloseHandle(handle)
