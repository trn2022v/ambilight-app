"""Автозапуск: запись в HKCU\\...\\Run не должна трогать чужие значения.

Каждый тест работает под своим уникальным именем значения (``VALUE_NAME``
подменяется) и убирает его за собой — даже если тест упал. Реальная запись
``Ambilight`` этого пользователя не читается и не меняется.
"""

import os
import uuid
import winreg
from pathlib import Path
from types import SimpleNamespace

import pytest

import autostart


def _delete_value(name: str) -> None:
    """Убрать значение из Run, если оно есть. Ключ не трогаем."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, autostart.RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, name)
    except OSError:
        pass


@pytest.fixture
def run_value(monkeypatch):
    """Уникальное имя значения Run и его гарантированная уборка."""
    name = f"AmbilightTest-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    extra: list[str] = []
    monkeypatch.setattr(autostart, "VALUE_NAME", name)
    yield SimpleNamespace(name=name, extra=extra)
    for value_name in [name, *extra]:
        _delete_value(value_name)


def _raw_value(name: str) -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return value


def test_enable_disable_roundtrip(run_value):
    exe = Path(r"C:\Apps\Ambilight.exe")
    autostart.enable(exe)
    assert autostart.is_enabled(exe)
    autostart.disable()
    assert not autostart.is_enabled(exe)
    assert _raw_value(run_value.name) is None


def test_enable_writes_minimized_flag(run_value):
    exe = Path(r"C:\Apps\Ambilight.exe")
    autostart.enable(exe)
    assert _raw_value(run_value.name) == r"C:\Apps\Ambilight.exe --minimized"


def test_enable_quotes_path_with_spaces(run_value):
    exe = Path(r"C:\Program Files\Ambilight\Ambilight.exe")
    autostart.enable(exe)
    assert _raw_value(run_value.name) == r'"C:\Program Files\Ambilight\Ambilight.exe" --minimized'
    assert autostart.is_enabled(exe)


def test_is_enabled_is_false_for_another_binary(run_value):
    autostart.enable(Path(r"C:\Apps\Ambilight.exe"))
    assert not autostart.is_enabled(Path(r"C:\Other\SomethingElse.exe"))


def test_source_launch_writes_pythonw_and_script(run_value):
    """Из исходников Run должен звать pythonw с app.py, а не голый .py."""
    exe = Path(r"C:\Python311\pythonw.exe")
    script = r"C:\Apps\ambilight-app\src\app.py"

    autostart.enable(exe, script)

    assert _raw_value(run_value.name) == f"{exe} {script} --minimized"
    assert autostart.is_enabled(exe, script)
    assert not autostart.is_enabled(exe, r"C:\Other\app.py")
    assert not autostart.is_enabled(Path(r"C:\Other\pythonw.exe"), script)


def test_is_registered_reports_a_value_even_at_another_path(run_value):
    assert autostart.is_registered() is False
    autostart.enable(Path(r"C:\Old\Ambilight.exe"))
    assert autostart.is_registered() is True
    assert not autostart.is_enabled(Path(r"C:\New\Ambilight.exe"))


def test_is_enabled_compares_normalised_path(run_value):
    autostart.enable(Path(r"C:\Apps\Ambilight.exe"))
    assert autostart.is_enabled(Path("c:/apps/ambilight.exe"))
    assert autostart.is_enabled(Path(r"C:\Apps\.\Ambilight.exe"))


def test_disable_without_value_is_noop(run_value):
    autostart.disable()
    autostart.disable()
    assert _raw_value(run_value.name) is None
    # ключ Run остаётся на месте — мы удаляем только своё значение
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.RUN_KEY):
        pass


def test_disable_removes_only_own_value(run_value):
    other = run_value.name + "-keep"
    run_value.extra.append(other)
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, autostart.RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, other, 0, winreg.REG_SZ, r"C:\Keep\Me.exe")

    autostart.enable(Path(r"C:\Apps\Ambilight.exe"))
    autostart.disable()

    assert _raw_value(run_value.name) is None
    assert _raw_value(other) == r"C:\Keep\Me.exe"
