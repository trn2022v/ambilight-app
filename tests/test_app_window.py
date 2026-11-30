"""Окно настроек и трей: значения из конфига, статус, автозапуск, пауза."""

import json
import time
import tkinter as tk

import pytest

import app as app_module
import discover
import i18n

# Повторное создание Tk-корня в одном процессе на этой связке Python/Tcl
# иногда не находит собственные tcl-файлы («Can't find a usable init.tcl»).
# Поэтому на весь модуль один настоящий корень, а каждое окно — Toplevel.
_SHARED_ROOT = tk.Tk()
_SHARED_ROOT.withdraw()


@pytest.fixture(autouse=True)
def _one_tcl_interpreter(monkeypatch):
    """Все окна тестов — дочерние Toplevel одного Tk-корня."""
    monkeypatch.setattr(
        app_module.tk, "Tk",
        lambda *args, **kwargs: tk.Toplevel(_SHARED_ROOT))
    yield
    for child in list(_SHARED_ROOT.winfo_children()):
        try:
            child.destroy()
        except tk.TclError:
            pass



def make_app(tmp_path, cfg=None, **kwargs):
    config_path = tmp_path / "config.json"
    if cfg is not None:
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
    instance = app_module.AmbilightApp(config_path, tmp_path / "status.json", **kwargs)
    instance.build()
    return instance


def read_config(tmp_path):
    return json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))


def test_window_builds_with_imported_zones_2(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text('{"ip": "192.168.1.10", "zones": 2}', encoding="utf-8")
    app = app_module.AmbilightApp(cfg, tmp_path / "status.json")
    app.build()
    try:
        assert app.zones_var.get() == 2          # значение не приведено к 1/3
        assert app.zone_note_var.get() == i18n.tr("zones_custom")
    finally:
        app.destroy()


def test_status_line_follows_state(tmp_path):
    app = app_module.AmbilightApp(tmp_path / "c.json", tmp_path / "s.json")
    app.build()
    try:
        app.set_status({"state": "tcp_fallback"})
        assert i18n.tr("status_tcp") in app.status_var.get()
    finally:
        app.destroy()


def test_imported_zones_4_stay_visible(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "zones": 4})
    try:
        assert instance.zones_var.get() == 4
        assert instance.zone_note_var.get() == i18n.tr("zones_custom")
    finally:
        instance.destroy()


def test_zone_change_updates_note_and_saves_clamped_config(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "zones": 3})
    try:
        instance.zones_var.set(1)
        assert instance.zone_note_var.get() == i18n.tr("zones_1")
        assert read_config(tmp_path)["zones"] == 1

        instance.zones_var.set(120)       # за пределами спинбокса
        assert read_config(tmp_path)["zones"] == 4
    finally:
        instance.destroy()


def test_unknown_and_starting_status_do_not_crash(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance.set_status({"state": "starting"})
        assert i18n.tr("status_starting") in instance.status_var.get()

        instance.set_status({"state": "some_future_state"})
        assert "some_future_state" in instance.status_var.get()

        instance.set_status({})           # статуса нет — окно живёт
        assert instance.status_var.get()
    finally:
        instance.destroy()


def test_search_status_is_not_overwritten_by_the_engine_poll(tmp_path):
    instance = make_app(tmp_path, {})
    try:
        instance.status_var.set("● " + i18n.tr("searching"))
        instance._discovering = True
        instance._poll_status()
        assert i18n.tr("searching") in instance.status_var.get()
    finally:
        instance.destroy()


def test_autostart_error_restores_checkbox_and_shows_message(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "autostart": False})
    try:
        def boom(path):
            raise OSError("no registry access")

        monkeypatch.setattr(app_module.autostart, "enable", boom)
        instance.autostart_check.invoke()   # с False на True

        assert instance.autostart_var.get() is False
        assert "no registry access" in instance.status_var.get()
        assert read_config(tmp_path)["autostart"] is False
    finally:
        instance.destroy()


def test_pause_writes_flag_and_remembers_state(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "paused": False})
    try:
        instance.pause_button.invoke()
        assert (tmp_path / "pause.flag").exists()
        assert read_config(tmp_path)["paused"] is True
        assert instance.pause_button.cget("text") == i18n.tr("resume")

        instance.pause_button.invoke()
        assert not (tmp_path / "pause.flag").exists()
        assert read_config(tmp_path)["paused"] is False
        assert instance.pause_button.cget("text") == i18n.tr("pause")
    finally:
        instance.destroy()


def test_changed_fps_is_clamped_before_saving(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "fps": 30})
    try:
        instance.fps_var.set(999)
        assert read_config(tmp_path)["fps"] == 60
    finally:
        instance.destroy()


def test_first_run_uses_the_only_lamp_found(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {})
    try:
        lamp = discover.Lamp("192.168.1.10", "lamp15", "on")
        monkeypatch.setattr(app_module.discover, "local_prefix", lambda: "192.168.1")
        monkeypatch.setattr(
            app_module.discover, "find_lamps", lambda prefix, **kw: [lamp])
        monkeypatch.setattr(instance, "_start_engine", lambda: None)

        instance.start_discovery()
        deadline = time.time() + 5.0
        while not instance.discovery_done and time.time() < deadline:
            time.sleep(0.01)
        instance._poll_discovery()

        assert read_config(tmp_path)["ip"] == "192.168.1.10"
        assert read_config(tmp_path)["device_model"] == "lamp15"
        assert "192.168.1.10" in instance.lamp_var.get()
    finally:
        instance.destroy()


def test_first_run_without_lamps_offers_manual_ip(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {})
    try:
        monkeypatch.setattr(app_module.discover, "local_prefix", lambda: "192.168.1")
        monkeypatch.setattr(
            app_module.discover, "find_lamps", lambda prefix, **kw: [])

        instance.start_discovery()
        deadline = time.time() + 5.0
        while not instance.discovery_done and time.time() < deadline:
            time.sleep(0.01)
        instance._poll_discovery()

        assert instance.manual_frame.winfo_manager() == "grid"
        assert i18n.tr("lan_hint") in instance.hint_var.get()
        assert "ip" not in read_config(tmp_path) or not read_config(tmp_path)["ip"]
    finally:
        instance.destroy()
