"""Переезд со старой установки: движок, ярлык, конфиг, автозапуск.

Все тесты работают во временных папках: ``APPDATA``/``LOCALAPPDATA``/
``USERPROFILE`` подменяются, автозапуск по умолчанию — заглушка. Настоящие
процессы, реестр и папка Startup не трогаются.
"""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import app as app_module
import migrate
import paths


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    """Временные папки вместо профиля и заглушка автозапуска."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    enabled: list[object] = []
    monkeypatch.setattr(migrate.autostart, "enable",
                        lambda path: enabled.append(path))
    return SimpleNamespace(tmp=tmp_path, home=home, enabled=enabled)


def _write(path: Path, data: dict | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    path.write_text(text, encoding="utf-8")


def _marker() -> Path:
    return paths.local_dir() / "migrated.flag"


def test_migration_stops_old_engine_removes_lnk_and_imports(tmp_path,
                                                            monkeypatch):
    exe_dir = tmp_path / "app"; exe_dir.mkdir()
    (exe_dir / "config.json").write_text('{"ip": "10.0.0.5", "zones": 3}',
                                         encoding="utf-8")
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"; lnk.write_text("x")
    monkeypatch.setattr(
        migrate, "_shortcut_info",
        lambda _path: (r"C:\Python311\pythonw.exe", "ambilight.py"))
    calls = []
    res = migrate.run(exe_dir, startup, kill_old=lambda: calls.append(1) or True)
    assert res == {"stopped_old": True, "removed_lnk": True, "imported": True}
    assert not lnk.exists() and calls == [1]


def test_migration_is_noop_when_nothing_to_do(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    assert migrate.run(tmp_path / "app", startup, kill_old=lambda: False) == {
        "stopped_old": False, "removed_lnk": False, "imported": False}


def test_imported_config_keeps_legacy_values(tmp_path):
    exe_dir = tmp_path / "app"
    _write(exe_dir / "config.json", {"ip": "10.0.0.5", "zones": 2,
                                     "shutdown": "all"})
    startup = tmp_path / "Startup"; startup.mkdir()

    assert migrate.run(exe_dir, startup, kill_old=lambda: False)["imported"]

    cfg = paths.load_config()
    assert cfg["ip"] == "10.0.0.5"
    assert cfg["zones"] == 2
    assert cfg["shutdown"] == "all"
    assert cfg["fps"] == paths.DEFAULT_CONFIG["fps"]     # остальное — умолчания
    # Новые ключи 1.1.0 не теряются при переносе старого конфига.
    assert cfg["front_bright"] == paths.DEFAULT_CONFIG["front_bright"] == 60
    assert cfg["front_ct"] == paths.DEFAULT_CONFIG["front_ct"] == 4000


def test_legacy_config_prefers_exe_dir(tmp_path, env):
    exe_dir = tmp_path / "app"
    _write(exe_dir / "config.json", {"zones": 4})
    _write(env.home / "Documents" / "ambilight" / "config.json", {"zones": 2})
    _write(env.home / "Desktop" / "ambilight" / "config.json", {"zones": 1})
    startup = tmp_path / "Startup"; startup.mkdir()

    assert migrate.run(exe_dir, startup, kill_old=lambda: False)["imported"]
    assert paths.load_config()["zones"] == 4


def test_legacy_config_falls_back_to_documents(tmp_path, env):
    _write(env.home / "Documents" / "ambilight" / "config.json", {"zones": 2})
    _write(env.home / "Desktop" / "ambilight" / "config.json", {"zones": 1})
    startup = tmp_path / "Startup"; startup.mkdir()

    assert migrate.run(tmp_path / "app", startup, kill_old=lambda: False)["imported"]
    assert paths.load_config()["zones"] == 2


def test_legacy_config_falls_back_to_desktop(tmp_path, env):
    _write(env.home / "Desktop" / "ambilight" / "config.json", {"zones": 1})
    startup = tmp_path / "Startup"; startup.mkdir()

    assert migrate.run(tmp_path / "app", startup, kill_old=lambda: False)["imported"]
    assert paths.load_config()["zones"] == 1


def test_broken_legacy_config_is_skipped(tmp_path, env):
    _write(tmp_path / "app" / "config.json", "{not json")
    _write(env.home / "Documents" / "ambilight" / "config.json", {"zones": 2})
    startup = tmp_path / "Startup"; startup.mkdir()

    assert migrate.run(tmp_path / "app", startup, kill_old=lambda: False)["imported"]
    assert paths.load_config()["zones"] == 2


def test_only_broken_legacy_config_is_not_imported(tmp_path):
    _write(tmp_path / "app" / "config.json", "{not json")
    startup = tmp_path / "Startup"; startup.mkdir()

    assert migrate.run(tmp_path / "app", startup,
                       kill_old=lambda: False)["imported"] is False


def test_existing_new_config_is_not_overwritten(tmp_path, env):
    _write(paths.app_config_path(), {"ip": "192.168.1.50", "zones": 1})
    _write(tmp_path / "app" / "config.json", {"ip": "10.0.0.5", "zones": 4})
    startup = tmp_path / "Startup"; startup.mkdir()

    assert migrate.run(tmp_path / "app", startup,
                       kill_old=lambda: False)["imported"] is False
    cfg = paths.load_config()
    assert cfg["ip"] == "192.168.1.50"
    assert cfg["zones"] == 1


def test_migration_is_idempotent(tmp_path, env, monkeypatch):
    exe_dir = tmp_path / "app"
    _write(exe_dir / "config.json", {"zones": 2})
    startup = tmp_path / "Startup"; startup.mkdir()
    (startup / "Ambilight.lnk").write_text("x")
    monkeypatch.setattr(
        migrate, "_shortcut_info",
        lambda _path: (r"C:\Python311\pythonw.exe", "ambilight.py"))
    calls = []

    first = migrate.run(exe_dir, startup, kill_old=lambda: calls.append(1) or True)
    assert first == {"stopped_old": True, "removed_lnk": True, "imported": True}
    assert _marker().is_file()

    calls.clear()
    env.enabled.clear()
    second = migrate.run(exe_dir, startup, kill_old=lambda: calls.append(1) or True)
    assert second == {"stopped_old": False, "removed_lnk": False,
                      "imported": False}
    assert calls == []
    assert env.enabled == []


def test_marker_is_written_only_after_successful_pass(tmp_path, env):
    startup = tmp_path / "Startup"; startup.mkdir()

    def boom():
        raise RuntimeError("cannot enumerate processes")

    res = migrate.run(tmp_path / "app", startup, kill_old=boom)
    assert res == {"stopped_old": False, "removed_lnk": False,
                   "imported": False}
    assert not _marker().exists()


def test_autostart_failure_does_not_raise_and_skips_marker(tmp_path, env):
    exe_dir = tmp_path / "app"
    _write(exe_dir / "config.json", {"zones": 2})
    startup = tmp_path / "Startup"; startup.mkdir()

    def broken(_path):
        raise OSError("registry is locked")

    res = migrate.run(exe_dir, startup, kill_old=lambda: False,
                      enable_autostart=broken)
    assert res == {"stopped_old": False, "removed_lnk": False,
                   "imported": True}
    assert not _marker().exists()


def test_no_migration_does_not_touch_autostart(tmp_path, env):
    """Новому пользователю без старой установки автозапуск не навязываем."""
    startup = tmp_path / "Startup"; startup.mkdir()

    res = migrate.run(tmp_path / "app", startup, kill_old=lambda: False)

    assert res == {"stopped_old": False, "removed_lnk": False,
                   "imported": False}
    assert env.enabled == []


def test_autostart_true_is_written_to_imported_config(tmp_path, env):
    exe_dir = tmp_path / "app"
    _write(exe_dir / "config.json", {"zones": 2, "autostart": False})
    startup = tmp_path / "Startup"; startup.mkdir()

    migrate.run(exe_dir, startup, kill_old=lambda: False)

    assert env.enabled == [sys.executable]
    assert paths.load_config()["autostart"] is True


def test_noop_pass_does_not_force_autostart_on(tmp_path, env):
    _write(paths.app_config_path(), {"autostart": False})
    startup = tmp_path / "Startup"; startup.mkdir()

    res = migrate.run(tmp_path / "app", startup, kill_old=lambda: False)

    assert res == {"stopped_old": False, "removed_lnk": False,
                   "imported": False}
    assert env.enabled == []
    assert paths.load_config()["autostart"] is False


def test_powershell_failure_prevents_marker(tmp_path, env, monkeypatch):
    startup = tmp_path / "Startup"; startup.mkdir()

    def failed(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            [], 1, stdout=b"", stderr=b"WMI is unavailable")

    monkeypatch.setattr(migrate.subprocess, "run", failed)

    res = migrate.run(tmp_path / "app", startup)

    assert res == {"stopped_old": False, "removed_lnk": False,
                   "imported": False}
    assert not _marker().exists()


def test_shortcut_for_new_app_is_kept(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"
    lnk.write_text("x")

    removed = migrate.remove_old_shortcut(
        startup,
        resolve=lambda _path: (r"C:\Apps\Ambilight.exe", "--minimized"))

    assert removed is False
    assert lnk.exists()


def test_shortcut_for_python_script_is_removed(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"
    lnk.write_text("x")

    removed = migrate.remove_old_shortcut(
        startup,
        resolve=lambda _path: (
            r"C:\Python311\pythonw.exe",
            r'"C:\Users\me\Documents\ambilight\ambilight.py"'))

    assert removed is True
    assert not lnk.exists()


def test_shortcut_for_console_script_shim_is_removed(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"
    lnk.write_text("x")

    removed = migrate.remove_old_shortcut(
        startup,
        resolve=lambda _path: (
            r"C:\old\.venv\Scripts\ambilight.exe", "ambilight.py"))

    assert removed is True
    assert not lnk.exists()


def test_shortcut_without_arguments_is_kept(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"
    lnk.write_text("x")

    removed = migrate.remove_old_shortcut(
        startup, resolve=lambda _path: (r"C:\Python311\python.exe", ""))

    assert removed is False
    assert lnk.exists()


def test_unreadable_shortcut_is_kept_without_raising(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"
    lnk.write_text("not a real shortcut")

    def broken(_path):
        raise OSError("bad shortcut")

    assert migrate.remove_old_shortcut(startup, resolve=broken) is False
    assert lnk.exists()


def test_shortcut_without_evidence_is_kept(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"
    lnk.write_text("not a real shortcut")

    assert migrate.remove_old_shortcut(startup, resolve=lambda _path: None) is False
    assert lnk.exists()


def test_run_keeps_shortcut_whose_target_cannot_be_read(tmp_path, env,
                                                       monkeypatch):
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"
    lnk.write_text("not a real shortcut")

    def broken(_path):
        raise OSError("PowerShell is blocked")

    monkeypatch.setattr(migrate, "_shortcut_info", broken)

    res = migrate.run(tmp_path / "app", startup, kill_old=lambda: False)

    assert res["removed_lnk"] is False
    assert lnk.exists()


def test_missing_startup_folder_is_ignored(tmp_path):
    assert migrate.remove_old_shortcut(tmp_path / "missing") is False


def test_missing_shortcut_is_ignored(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    assert migrate.remove_old_shortcut(startup) is False


def _old_script(tmp_path) -> Path:
    script = tmp_path / "old" / "ambilight.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("", encoding="utf-8")
    return script


def test_is_old_engine_matches_script_but_not_engine(tmp_path):
    script = _old_script(tmp_path)
    assert migrate._is_old_engine(f'python "{script}"')
    assert migrate._is_old_engine(
        f'".venv\\Scripts\\ambilight.exe" -u "{script}"')
    assert not migrate._is_old_engine(f'python "{script}" --engine')
    assert not migrate._is_old_engine(
        f'python "{tmp_path / "old" / "app.py"}" --engine')
    assert not migrate._is_old_engine("notepad.exe")


def test_editor_command_line_is_not_an_old_engine(tmp_path):
    """``code ...\\ambilight.py`` лишь упоминает файл: его убивать нельзя."""
    script = _old_script(tmp_path)
    assert not migrate._is_old_engine(f'code "{script}"')
    assert not migrate._is_old_engine(
        f'code "{script}"',
        r"C:\Program Files\Microsoft VS Code\Code.exe")


def test_pythonw_running_the_script_is_an_old_engine(tmp_path):
    script = _old_script(tmp_path)
    assert migrate._is_old_engine(
        f'"C:\\Python311\\pythonw.exe" "{script}"',
        r"C:\Python311\pythonw.exe")


def test_script_must_exist_for_targeting(tmp_path):
    """Удалённый скрипт — не доказательство: лучше не трогать процесс."""
    missing = tmp_path / "old" / "ambilight.py"
    assert not migrate._is_old_engine(f'python "{missing}"')


def test_stop_old_engine_leaves_editor_alone(tmp_path):
    script = _old_script(tmp_path)
    terminated = []

    res = migrate.stop_old_engine(
        wait=0,
        _list=lambda: [(
            77, f'code "{script}"',
            r"C:\Program Files\Microsoft VS Code\Code.exe")],
        _alive=lambda _pid: True,
        _terminate=terminated.append,
        _sleep=lambda _seconds: None,
    )

    assert res is False
    assert terminated == []


def test_stop_old_engine_writes_flag_and_terminates_leftovers(tmp_path):
    script = tmp_path / "old" / "ambilight.py"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    terminated = []
    state = {"alive": True}

    def terminate(pid):
        terminated.append(pid)
        state["alive"] = False

    res = migrate.stop_old_engine(
        wait=0,
        _list=lambda: [(4242, f'"C:\\Python311\\python.exe" "{script}"',
                        r"C:\Python311\python.exe")],
        _alive=lambda _pid: state["alive"],
        _terminate=terminate,
        _sleep=lambda _seconds: None,
    )

    assert res is True
    assert not (script.parent / "stop.flag").exists()
    assert terminated == [4242]


def test_stop_old_engine_does_not_terminate_exited_process(tmp_path):
    script = tmp_path / "old" / "ambilight.py"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    terminated = []

    res = migrate.stop_old_engine(
        wait=0,
        _list=lambda: [(4242, f'python "{script}"', None)],
        _alive=lambda _pid: False,
        _terminate=terminated.append,
        _sleep=lambda _seconds: None,
    )

    assert res is True
    assert terminated == []


def test_stop_old_engine_ignores_new_engine():
    terminated = []

    res = migrate.stop_old_engine(
        wait=0,
        _list=lambda: [(1, 'python "C:\\new\\ambilight.py" --engine', None)],
        _alive=lambda _pid: True,
        _terminate=terminated.append,
        _sleep=lambda _seconds: None,
    )

    assert res is False
    assert terminated == []


def test_stop_old_engine_returns_false_without_processes():
    assert migrate.stop_old_engine(wait=0, _list=lambda: []) is False


def test_stop_old_engine_waits_for_teardown_before_raising(tmp_path):
    script = tmp_path / "old" / "ambilight.py"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    calls = {"n": 0}
    terminated = []

    def alive(_pid):
        calls["n"] += 1
        return calls["n"] <= 3

    res = migrate.stop_old_engine(
        wait=0,
        _list=lambda: [(4242, f'python "{script}"', None)],
        _alive=alive,
        _terminate=terminated.append,
        _sleep=lambda _seconds: None,
    )

    assert res is True
    assert terminated == [4242]


def test_stop_old_engine_propagates_enumeration_failure():
    def broken():
        raise OSError("WMI is unavailable")

    with pytest.raises(OSError):
        migrate.stop_old_engine(wait=0, _list=broken)


def test_stop_old_engine_raises_when_process_survives(tmp_path):
    script = tmp_path / "old" / "ambilight.py"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")

    with pytest.raises(RuntimeError):
        migrate.stop_old_engine(
            wait=0,
            _list=lambda: [(4242, f'python "{script}"', None)],
            _alive=lambda _pid: True,
            _terminate=lambda _pid: None,
            _sleep=lambda _seconds: None,
        )

    # флаг остаётся: следующая попытка снова попросит старый движок выйти
    assert (script.parent / "stop.flag").is_file()


def test_stop_old_engine_propagates_alive_check_failure(tmp_path):
    script = tmp_path / "old" / "ambilight.py"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")

    def broken(_pid):
        raise OSError(5, "OpenProcess failed")

    with pytest.raises(OSError):
        migrate.stop_old_engine(
            wait=0,
            _list=lambda: [(4242, f'python "{script}"', None)],
            _alive=broken,
            _sleep=lambda _seconds: None,
        )


def test_script_dirs_falls_back_to_legacy_documents_folder(tmp_path, env):
    legacy = env.home / "Documents" / "ambilight"
    legacy.mkdir(parents=True)
    (legacy / "ambilight.py").write_text("", encoding="utf-8")

    assert migrate._script_dirs("python -u ambilight.py") == [legacy]


def test_script_dirs_skips_folder_without_script(tmp_path, env):
    (env.home / "Documents" / "ambilight").mkdir(parents=True)

    assert migrate._script_dirs("python -u ambilight.py") == []


def test_no_targets_removes_stale_stop_flags(tmp_path, env, monkeypatch):
    app = tmp_path / "app"; app.mkdir()
    monkeypatch.setattr(migrate, "app_dir", lambda: app)
    docs = env.home / "Documents" / "ambilight"
    desktop = env.home / "Desktop" / "ambilight"
    for directory in (docs, desktop, app):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "stop.flag").write_text("1", encoding="utf-8")

    assert migrate.stop_old_engine(wait=0, _list=lambda: []) is False

    for directory in (docs, desktop, app):
        assert not (directory / "stop.flag").exists()


def test_main_runs_migration_before_starting_app(monkeypatch):
    order = []

    monkeypatch.setattr(app_module, "_enable_dpi_awareness",
                        lambda: order.append("dpi"))
    monkeypatch.setattr(app_module.single, "acquire", lambda _name: object())
    monkeypatch.setattr(app_module.single, "release", lambda _handle: None)
    monkeypatch.setattr(app_module.migrate, "run",
                        lambda *args, **kwargs: order.append(("migrate", args)))

    class FakeApp:
        def __init__(self, **_kwargs):
            order.append("create")

        def build(self):
            order.append("build")

        def run(self):
            order.append("run")

        def destroy(self):
            order.append("destroy")

    monkeypatch.setattr(app_module, "AmbilightApp", FakeApp)

    assert app_module.main([]) == 0
    assert [item if isinstance(item, str) else item[0] for item in order] == [
        "dpi", "migrate", "create", "build", "run", "destroy"]
    assert order[1] == ("migrate", (migrate.app_dir(), migrate.startup_dir()))


def test_second_launch_does_not_migrate(monkeypatch):
    called = []
    monkeypatch.setattr(app_module.single, "acquire", lambda _name: None)
    monkeypatch.setattr(app_module, "focus_existing",
                        lambda _title: called.append("focus"))
    monkeypatch.setattr(app_module.migrate, "run",
                        lambda *args, **kwargs: called.append("migrate"))

    assert app_module.main([]) == 0
    assert called == ["focus"]
