"""Окно настроек и трей: значения из конфига, статус, автозапуск, пауза."""

import json
import socket
import sys
import threading
import time
import tkinter as tk
import types
from pathlib import Path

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



@pytest.fixture(autouse=True)
def _fake_autostart_registry(monkeypatch):
    """Окно не должно читать и писать настоящий HKCU\\...\\Run в тестах."""
    monkeypatch.setattr(app_module.autostart, "is_registered", lambda: False)
    monkeypatch.setattr(app_module.autostart, "is_enabled",
                        lambda *_args: False)
    monkeypatch.setattr(app_module.autostart, "enable", lambda *_args: None)
    monkeypatch.setattr(app_module.autostart, "disable", lambda: None)


def make_app(tmp_path, cfg=None, **kwargs):
    config_path = tmp_path / "config.json"
    if cfg is not None:
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
    instance = app_module.AmbilightApp(config_path, tmp_path / "status.json", **kwargs)
    instance.build()
    return instance


def read_config(tmp_path):
    return json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))


class FakeSupervisor:
    """Супервизор без процессов: только запоминает stop/restart."""

    def __init__(self):
        self.stopped = False

    def is_running(self):
        return False

    def stop(self):
        self.stopped = True

    def shutdown(self):
        self.stopped = True

    def status(self):
        return {"state": "stopped"}


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_window_builds_with_imported_zones_2(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text('{"ip": "192.168.1.10", "zones": 2}', encoding="utf-8")
    app = app_module.AmbilightApp(cfg, tmp_path / "status.json")
    app.build()
    try:
        assert app.zones_var.get() == 2          # значение не приведено к 1/3
        assert app.zone_note_var.get() == i18n.tr("dial_static")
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
        assert instance.zone_note_var.get() == i18n.tr("dial_static")
    finally:
        instance.destroy()


def test_zone_change_updates_note_and_saves_clamped_config(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "zones": 3})
    try:
        instance.zones_var.set(1)
        instance._flush_save()
        assert instance.zone_note_var.get() == i18n.tr("dial_works")
        assert read_config(tmp_path)["zones"] == 1

        instance.zones_var.set(3)
        instance._flush_save()
        assert instance.zone_note_var.get() == i18n.tr("dial_static")

        instance.zones_var.set(120)       # за пределами спинбокса
        instance._flush_save()
        assert read_config(tmp_path)["zones"] == 4
        assert instance.zone_note_var.get() == i18n.tr("dial_static")
    finally:
        instance.destroy()


def test_zone_note_follows_the_dial_warning(tmp_path):
    """Подпись под зонами честно говорит, свободна ли крутилка."""
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "zones": 1})
    try:
        assert instance.zone_note_var.get() == i18n.tr("dial_works")

        for zones in (2, 3, 4):
            instance.zones_var.set(zones)
            assert instance.zone_note_var.get() == i18n.tr("dial_static")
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
        def boom(*_args):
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
        instance._flush_save()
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


def test_tray_failure_makes_close_exit_and_ignores_minimized(tmp_path, monkeypatch):
    instance = app_module.AmbilightApp(
        tmp_path / "config.json", tmp_path / "status.json", minimized=True)
    fake = FakeSupervisor()
    instance.supervisor = fake
    monkeypatch.setattr(instance, "_start_tray", lambda: False)
    monkeypatch.setattr(instance, "_start_engine", lambda: None)
    monkeypatch.setattr(instance.root, "mainloop", lambda: None)
    try:
        instance.build()
        instance.run()
        instance.root.update_idletasks()

        assert instance.minimized is False
        assert instance.root.state() != "withdrawn"

        # Крестик теперь выходит, а не прячет окно в несуществующий трей.
        name = instance.root.protocol("WM_DELETE_WINDOW")
        instance.root.tk.call(name)
        assert fake.stopped is True
        assert instance._jobs == set()
    finally:
        instance.destroy()


def test_exit_action_stops_engine_before_destroying_window(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    fake = FakeSupervisor()
    instance.supervisor = fake
    events = []
    original_destroy = instance.root.destroy

    def destroy():
        events.append(("destroy", fake.stopped))
        original_destroy()

    monkeypatch.setattr(instance.root, "destroy", destroy)
    try:
        instance._actions.put("exit")
        instance._drain_actions()

        assert fake.stopped is True
        assert ("destroy", True) in events
        assert instance._jobs == set()
    finally:
        instance.destroy()


def test_hide_then_show_keeps_window_alive(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance.show()
        instance.root.update_idletasks()
        assert instance.root.state() == "normal"

        instance.hide()
        instance.root.update_idletasks()
        assert instance.root.state() == "withdrawn"

        instance.show()
        instance.root.update_idletasks()
        assert instance.root.state() == "normal"
    finally:
        instance.destroy()


def test_restart_runs_off_the_ui_thread_and_coalesces(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    release = threading.Event()

    class SlowSupervisor:
        def __init__(self):
            self.calls = 0
            self.started = threading.Event()
            self.threads = []

        def is_running(self):
            return True

        def restart(self):
            self.calls += 1
            self.threads.append(threading.current_thread().name)
            self.started.set()
            release.wait(3)

        def stop(self):
            pass

    fake = SlowSupervisor()
    instance.supervisor = fake
    try:
        began = time.monotonic()
        instance._apply_live()
        elapsed = time.monotonic() - began

        assert elapsed < 1.0                 # UI не ждёт stop/restart
        assert fake.started.wait(2)
        assert fake.threads and fake.threads[0] != threading.main_thread().name

        instance._apply_live()               # пачка событий — только pending
        assert fake.calls == 1
        assert instance._restart_pending is True

        release.set()
        assert wait_until(lambda: not instance._actions.empty())
        instance._drain_actions()            # первый done → старт второго

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if not instance._actions.empty():
                instance._drain_actions()    # второй done
            if (fake.calls == 2 and not instance._restart_running
                    and instance._actions.empty()):
                break
            time.sleep(0.01)

        assert fake.calls == 2               # не десять перезапусков
        assert instance._restart_running is False
        assert instance._restart_pending is False
    finally:
        release.set()
        instance.destroy()


def test_tray_menu_has_translated_open_and_live_pause_label(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    menu_items = []

    class FakeMenuItem:
        def __init__(self, text, action, default=False):
            self.text = text
            self.action = action
            self.default = default

    class FakeMenu:
        def __init__(self, *items):
            self.items = items
            menu_items.extend(items)

    class FakeIcon:
        def __init__(self, name, image, title, menu):
            self.menu = menu

        def run_detached(self):
            pass

        def update_menu(self):
            pass

        def stop(self):
            pass

    fake_pystray = types.SimpleNamespace(
        Menu=FakeMenu, MenuItem=FakeMenuItem, Icon=FakeIcon)
    monkeypatch.setitem(sys.modules, "pystray", fake_pystray)
    monkeypatch.setattr(instance, "_tray_image", lambda: object())
    try:
        assert instance._start_tray() is True
        open_item, pause_item, exit_item = menu_items

        assert callable(open_item.text)
        assert open_item.text(None) == i18n.tr("open")
        assert open_item.text(None) != "open"
        assert callable(exit_item.text)
        assert exit_item.text(None) == i18n.tr("exit")
        assert callable(pause_item.text)
        assert pause_item.text(None) == i18n.tr("pause")

        instance.toggle_pause()
        assert pause_item.text(None) == i18n.tr("resume")
        assert pause_item.text(None) != i18n.tr("pause")
    finally:
        instance.destroy()


def test_silent_saved_ip_offers_rediscovery_after_30_seconds(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance._clock = lambda: 100.0
        instance.set_status({"state": "lamp_silent"})
        assert instance.hint_var.get() == ""
        assert str(instance.find_button.cget("default")) != "active"

        instance._clock = lambda: 131.0
        instance.set_status({"state": "lamp_silent"})
        assert instance.hint_var.get() == i18n.tr("lan_hint")
        assert str(instance.find_button.cget("default")) == "active"
        assert instance._discovering is False      # поиск не запущен сам

        instance._clock = lambda: 200.0
        instance.set_status({"state": "connected"})
        assert instance._bad_since is None
        assert instance.hint_var.get() == ""
        assert str(instance.find_button.cget("default")) != "active"
        assert instance._rediscovery_offered is False
    finally:
        instance.destroy()


def test_crashed_saved_ip_also_offers_rediscovery(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance._clock = lambda: 10.0
        instance.set_status({"state": "crashed"})
        instance._clock = lambda: 41.0
        instance.set_status({"state": "crashed"})
        assert instance.hint_var.get() == i18n.tr("lan_hint")
        assert str(instance.find_button.cget("default")) == "active"
    finally:
        instance.destroy()


def test_probe_any_accepts_a_non_lamp_model(monkeypatch):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    monkeypatch.setattr(discover, "TCP_PORT", port)

    def serve():
        try:
            conn, _ = server.accept()
            with conn:
                conn.recv(4096)
                conn.sendall(b'{"id":1,"result":["on","desklight"]}\r\n')
        finally:
            server.close()

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        lamp = app_module.probe_any("127.0.0.1", timeout=2.0)
    finally:
        worker.join(2)

    assert lamp is not None
    assert lamp.ip == "127.0.0.1"
    assert lamp.model == "desklight"     # не отфильтрован как "не лампа"


def test_manual_ip_saves_any_device_and_warns_about_model(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {})
    try:
        monkeypatch.setattr(instance, "_start_engine", lambda: None)
        monkeypatch.setattr(
            app_module, "probe_any",
            lambda ip: discover.Lamp(ip, "desklight", "on"))

        instance.manual_var.set("192.168.1.50")
        instance._submit_manual_ip()

        config = read_config(tmp_path)
        assert config["ip"] == "192.168.1.50"
        assert config["device_model"] == "desklight"
        assert instance.hint_var.get() == i18n.tr("non_lamp_warning")
    finally:
        instance.destroy()


def test_manual_ip_lamp_model_has_no_warning_and_failed_probe_still_saves(
        tmp_path, monkeypatch):
    instance = make_app(tmp_path, {})
    try:
        monkeypatch.setattr(instance, "_start_engine", lambda: None)
        monkeypatch.setattr(
            app_module, "probe_any",
            lambda ip: discover.Lamp(ip, "lamp15", "on"))

        instance.manual_var.set("192.168.1.60")
        instance._submit_manual_ip()
        assert read_config(tmp_path)["ip"] == "192.168.1.60"
        assert instance.hint_var.get() == ""

        # Лампа может быть ещё не включена: адрес всё равно сохраняется,
        # модель пустая, предупреждения нет.
        monkeypatch.setattr(app_module, "probe_any", lambda ip: None)
        instance.manual_var.set("192.168.1.61")
        instance._submit_manual_ip()
        config = read_config(tmp_path)
        assert config["ip"] == "192.168.1.61"
        assert config["device_model"] == ""
        assert instance.hint_var.get() == ""
    finally:
        instance.destroy()


def test_autostart_checkbox_reflects_registry_on_launch(tmp_path, monkeypatch):
    """Галочка показывает правду реестра, и конфиг с ней согласуется."""
    monkeypatch.setattr(app_module.autostart, "is_registered", lambda: True)
    monkeypatch.setattr(app_module.autostart, "is_enabled", lambda *_args: True)

    instance = make_app(tmp_path, {"ip": "192.168.1.10", "autostart": False})
    try:
        assert instance.autostart_var.get() is True
        assert read_config(tmp_path)["autostart"] is True
    finally:
        instance.destroy()


def test_autostart_is_repointed_to_the_new_path(tmp_path, monkeypatch):
    """Exe перенесли: старое значение в Run переписывается на текущий путь."""
    calls = []
    monkeypatch.setattr(app_module.autostart, "is_registered", lambda: True)
    monkeypatch.setattr(app_module.autostart, "is_enabled", lambda *_args: False)
    monkeypatch.setattr(app_module.autostart, "enable",
                        lambda *args: calls.append(args))

    instance = make_app(tmp_path, {"ip": "192.168.1.10", "autostart": True})
    try:
        assert calls == [instance._autostart_target()]
        assert instance.autostart_var.get() is True
        assert read_config(tmp_path)["autostart"] is True
    finally:
        instance.destroy()


def test_source_mode_target_is_pythonw_with_the_script(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        exe, args = instance._autostart_target()
        assert exe.suffix.lower() == ".exe"        # не голый .py в Run
        assert args == (str(Path(app_module.__file__).resolve()),)
    finally:
        instance.destroy()


def test_error_survives_polls_until_user_interaction(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    instance.supervisor = FakeSupervisor()
    try:
        instance._set_error("не удалось записать автозапуск")
        instance._poll_status()
        assert "не удалось записать автозапуск" in instance.status_var.get()

        instance.zones_var.set(1)          # действие человека снимает ошибку
        instance._poll_status()
        assert "не удалось записать автозапуск" not in instance.status_var.get()
    finally:
        instance.destroy()


def test_already_running_has_a_clear_message_and_no_restart(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance.set_status({"state": "already_running"})
        assert i18n.tr("status_already_running") in instance.status_var.get()
        assert instance.restart_button.winfo_manager() == ""
    finally:
        instance.destroy()


def test_apply_live_cancels_a_pending_restart_job(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "RESTART_DELAY_MS", 60_000)
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    instance.supervisor = FakeSupervisor()
    try:
        instance._schedule_restart()
        job = instance._restart_job
        assert job is not None

        instance._apply_live()             # больше не оставляет Job в Tk
        assert instance._restart_job is None
        assert job not in instance._jobs
    finally:
        instance.destroy()


def test_fit_size_grows_the_window_for_wide_content(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance.show()
        instance.root.update_idletasks()
        monkeypatch.setattr(instance.root, "winfo_reqwidth", lambda: 520)
        monkeypatch.setattr(instance.root, "winfo_reqheight", lambda: 640)
        requested = []
        monkeypatch.setattr(instance.root, "geometry",
                            lambda value=None: requested.append(value))

        instance._fit_size()

        assert requested and requested[-1] == "520x640"
    finally:
        instance.destroy()


def test_zone_labels_wrap_instead_of_overflowing(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        for value in (1, 3):
            label = instance._zone_labels[value]
            assert int(label.cget("wraplength")) == app_module.ZONE_WRAP
        assert app_module.ZONE_WRAP < app_module.WINDOW_WIDTH
    finally:
        instance.destroy()


def test_window_icon_is_the_bundled_lamp():
    path = app_module.AmbilightApp._icon_path()
    assert path is not None and path.is_file()
    assert path.name == "icon.ico"


def test_lamp_line_hides_an_unknown_model(tmp_path, monkeypatch):
    """Мигрированный конфиг без device_model: без «· —» в строке лампы."""
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "device_model": ""})
    try:
        text = instance.lamp_var.get()
        assert "192.168.1.10" in text
        assert "·" not in text and "—" not in text

        # Тот же путь после ручного ввода IP, когда модель не ответила.
        monkeypatch.setattr(instance, "_start_engine", lambda: None)
        instance._use_lamp(discover.Lamp("192.168.1.11", "", ""))
        text = instance.lamp_var.get()
        assert "192.168.1.11" in text
        assert "·" not in text and "—" not in text
    finally:
        instance.destroy()


def test_lamp_line_with_a_known_model_is_unchanged(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10",
                                   "device_model": "lamp15"})
    try:
        assert instance.lamp_var.get() == i18n.tr(
            "lamp_line", ip="192.168.1.10", model="lamp15")
    finally:
        instance.destroy()


def test_lamp_line_without_ip_is_sensible(tmp_path):
    """До поиска лампы нет ни IP, ни модели — ни «·», ни висячего «—»."""
    instance = make_app(tmp_path, {})
    try:
        text = instance.lamp_var.get()
        assert text == i18n.tr("lamp_unknown")
        assert "·" not in text and "—" not in text
    finally:
        instance.destroy()


def test_zone_2_has_its_own_radio_and_is_not_rounded(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "zones": 3})
    try:
        assert instance._zone_labels[2].cget("text") == i18n.tr("zones_2")
        instance.zone_radio_2.invoke()
        instance._flush_save()
        assert instance.zones_var.get() == 2
        assert read_config(tmp_path)["zones"] == 2
        assert instance.zone_note_var.get() == i18n.tr("dial_static")
    finally:
        instance.destroy()


def test_strip_label_names_the_screen_strip_in_percent(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "language": "ru"})
    try:
        text = instance.top_scale.label_widget.cget("text")
        assert text == i18n.tr("strip_screen")
        assert "%" in text
        assert instance.top_value_var.get().endswith("%")
    finally:
        instance.destroy()


def test_language_switch_rerenders_and_keeps_unsaved_values(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "language": "ru",
                                   "bright": 40})
    try:
        assert instance.language_var.get() == "ru"
        assert instance.top_scale.label_widget.cget("text") == i18n.tr(
            "strip_screen")

        instance.bright_var.set(77)          # ещё не записано на диск
        instance.set_status({"state": "connected"})
        instance.language_buttons["en"].invoke()   # настоящий клик по переключателю

        assert i18n.current_language() == "en"
        assert instance.find_button.cget("text") == "Find lamp"
        assert instance.light_title_label.cget("text") == "Light"
        assert instance.top_scale.label_widget.cget("text") == "Screen strip, %"
        assert instance.zone_radio_2.cget("text") == "2 zones"
        assert instance.zone_note_var.get() == "The dial works on static screens only"
        assert "Lamp: 192.168.1.10" in instance.lamp_var.get()
        assert "Connected over UDP" in instance.status_var.get()
        assert read_config(tmp_path)["language"] == "en"
        assert instance.bright_var.get() == 77
        assert read_config(tmp_path)["bright"] == 77

        instance.language_buttons["ru"].invoke()
        assert instance.light_title_label.cget("text") == "Свет"
        assert read_config(tmp_path)["language"] == "ru"
    finally:
        i18n.set_language("en")
        instance.destroy()


def test_language_switch_keeps_front_slider_positions(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "language": "ru"})
    try:
        instance.front_bright_var.set(23)
        instance.front_ct_var.set(5200)
        instance.language_buttons["en"].invoke()
        assert instance.front_bright_var.get() == 23
        assert instance.front_ct_var.get() == 5200
        assert read_config(tmp_path)["front_bright"] == 23
        assert read_config(tmp_path)["front_ct"] == 5200
    finally:
        i18n.set_language("en")
        instance.destroy()


def test_front_sliders_write_front_json_and_save_config(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        assert instance.front_path == tmp_path / "front.json"
        instance.front_bright_var.set(22)
        instance.front_ct_var.set(5200)
        instance._flush_save()

        assert json.loads((tmp_path / "front.json").read_text(encoding="utf-8")) == {
            "bright": 22, "ct": 5200, "on": True}
        config = read_config(tmp_path)
        assert (config["front_bright"], config["front_ct"]) == (22, 5200)
        assert instance.front_bright_value_var.get() == "22%"
        assert instance.front_ct_value_var.get() == "5200 K"

        instance.front_bright_var.set(500)       # clamp
        instance.front_ct_var.set(1000)
        instance._flush_save()
        assert json.loads((tmp_path / "front.json").read_text(encoding="utf-8")) == {
            "bright": 100, "ct": 2700, "on": True}
        assert read_config(tmp_path)["front_bright"] == 100
        assert read_config(tmp_path)["front_ct"] == 2700
        assert instance._restart_job is None     # свет не требует рестарта движка
    finally:
        instance.destroy()


def test_front_json_is_seeded_from_saved_settings_on_launch(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10",
                                   "front_bright": 33, "front_ct": 4800})
    try:
        assert json.loads((tmp_path / "front.json").read_text(encoding="utf-8")) == {
            "bright": 33, "ct": 4800, "on": True}
        assert instance.front_bright_var.get() == 33
        assert instance.front_ct_var.get() == 4800
    finally:
        instance.destroy()

def test_selected_zone_and_language_are_accented(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "zones": 1,
                                   "language": "ru"})
    try:
        accent = app_module.PALETTE["accent"]
        idle = app_module.PALETTE["control"]
        assert instance.zone_radio_1.cget("bg") == accent
        assert instance.zone_radio_2.cget("bg") == idle
        assert instance.language_buttons["ru"].cget("bg") == accent
        assert instance.language_buttons["en"].cget("bg") == app_module.PALETTE["bg"]
        assert instance.language_buttons["en"].cget("highlightbackground") == \
            app_module.PALETTE["border"]

        instance.zone_radio_2.invoke()
        assert instance.zone_radio_2.cget("bg") == accent
        assert instance.zone_radio_1.cget("bg") == idle
    finally:
        i18n.set_language("en")
        instance.destroy()

def _install_fake_tray(monkeypatch, menu_items, stopped):
    class FakeMenuItem:
        def __init__(self, text, action, default=False):
            self.text = text
            self.action = action
            self.default = default

    class FakeMenu:
        def __init__(self, *items):
            self.items = items
            menu_items.extend(items)

    class FakeIcon:
        def __init__(self, name, image, title, menu):
            self.menu = menu

        def run_detached(self):
            pass

        def update_menu(self):
            pass

        def stop(self):
            stopped.append(1)

    fake_pystray = types.SimpleNamespace(
        Menu=FakeMenu, MenuItem=FakeMenuItem, Icon=FakeIcon)
    monkeypatch.setitem(sys.modules, "pystray", fake_pystray)


def test_language_switch_and_settings_do_not_restart_the_tray(tmp_path,
                                                              monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10",
                                   "language": "ru"})
    menu_items = []
    stopped = []
    _install_fake_tray(monkeypatch, menu_items, stopped)
    monkeypatch.setattr(instance, "_tray_image", lambda: object())
    try:
        assert instance._start_tray() is True
        icon = instance._tray_icon
        icon.title = "old"
        open_item = menu_items[0]
        assert open_item.text(None) == i18n.tr("open")

        instance.language_buttons["en"].invoke()
        assert instance._tray_icon is icon          # тот же значок
        assert stopped == []                        # не перезапускали
        assert open_item.text(None) == "Open"       # подпись живая
        assert icon.title == i18n.tr("app_title")   # и подсказка тоже

        instance.zones_var.set(1)                   # настройка — не трей
        assert instance._tray_icon is icon
        assert stopped == []
    finally:
        i18n.set_language("en")
        instance.destroy()


def test_front_slider_writes_are_debounced_to_the_last_value(tmp_path,
                                                             monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    calls = []
    monkeypatch.setattr(app_module.paths, "save_front",
                        lambda *args: calls.append(args))
    try:
        instance.front_bright_var.set(33)
        assert calls == []                    # запись отложена

        instance._flush_front_write()
        assert calls[-1][1:] == (33, 4000, True)

        instance.front_bright_var.set(44)
        instance.front_bright_var.set(55)
        assert len(calls) == 1                # пачка ещё не записана
        instance._flush_front_write()
        assert len(calls) == 2                # одна запись на пачку
        assert calls[-1][1:] == (55, 4000, True)    # последнее значение не потеряно
    finally:
        instance.destroy()


def test_front_write_failure_is_retried_once_and_never_shown(tmp_path,
                                                             monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    calls = []

    def locked(*args):
        calls.append(args)
        raise PermissionError("[WinError 5] front.json.123.tmp")

    monkeypatch.setattr(app_module.paths, "save_front", locked)
    try:
        instance.front_bright_var.set(41)
        instance._flush_front_write()
        assert len(calls) == 1
        assert instance._error is None
        assert "WinError" not in instance.status_var.get()

        deadline = time.monotonic() + 3.0
        while len(calls) < 2 and time.monotonic() < deadline:
            instance.root.update()
            time.sleep(0.01)

        assert len(calls) == 2                # ровно один повтор
        assert instance._front_retry_job is None

        # Третьего вызова быть не должно: после второго сбоя молчим.
        quiet_until = time.monotonic() + 0.3
        while time.monotonic() < quiet_until:
            instance.root.update()
            time.sleep(0.01)
        assert len(calls) == 2
        assert instance._error is None
        assert "WinError" not in instance.status_var.get()
    finally:
        instance.destroy()


def test_error_key_is_retranslated_on_language_switch(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10",
                                   "language": "ru"})
    try:
        instance._set_error("")               # ключ not_found
        assert instance.status_var.get() == i18n.tr("not_found")

        instance.language_buttons["en"].invoke()
        assert instance.status_var.get() == "No lamp found."
    finally:
        i18n.set_language("en")
        instance.destroy()


def test_custom_front_path_is_passed_to_the_engine(tmp_path):
    custom = tmp_path / "custom-front.json"
    instance = make_app(tmp_path, {"ip": "192.168.1.10"},
                        front_path=custom)
    try:
        command = instance.supervisor.command()
        assert command[command.index("--front-file") + 1] == str(custom)
    finally:
        instance.destroy()

def test_seed_write_failure_is_retried_once(tmp_path, monkeypatch):
    """Сбой первого заполнения front.json не оставляет свет неприменённым."""
    real = app_module.paths.save_front
    calls = []

    def flaky(*args):
        calls.append(args)
        if len(calls) == 1:
            raise PermissionError("locked")
        real(*args)

    monkeypatch.setattr(app_module.paths, "save_front", flaky)
    instance = make_app(tmp_path, {"ip": "192.168.1.10",
                                   "front_bright": 33, "front_ct": 4800})
    try:
        deadline = time.monotonic() + 3.0
        while len(calls) < 2 and time.monotonic() < deadline:
            instance.root.update()
            time.sleep(0.01)

        assert len(calls) == 2
        assert json.loads((tmp_path / "front.json").read_text(
            encoding="utf-8")) == {"bright": 33, "ct": 4800, "on": True}
    finally:
        instance.destroy()

def test_main_light_toggle_flips_saves_without_restart(tmp_path):
    class RunningSupervisor(FakeSupervisor):
        def is_running(self):
            return True

    instance = make_app(tmp_path, {"ip": "192.168.1.10",
                                   "front_on": True})
    instance.supervisor = RunningSupervisor()
    try:
        assert instance.front_on_var.get() is True
        assert instance.front_on_button.cget("text") == i18n.tr("light_on")

        instance.front_on_button.invoke()
        assert instance.front_on_var.get() is False
        assert read_config(tmp_path)["front_on"] is False
        assert instance.front_on_button.cget("text") == i18n.tr("light_off")
        assert instance._restart_job is None
        assert json.loads((tmp_path / "front.json").read_text(
            encoding="utf-8"))["on"] is False

        instance.front_on_button.invoke()
        assert instance.front_on_var.get() is True
        assert read_config(tmp_path)["front_on"] is True
        assert instance._restart_job is None
        assert json.loads((tmp_path / "front.json").read_text(
            encoding="utf-8"))["on"] is True
    finally:
        instance.destroy()

def test_version_label_shows_dev_without_a_build_version(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "APP_VERSION", "dev")
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        assert instance.version_label.cget("text") == "dev"
    finally:
        instance.destroy()


def test_version_label_shows_the_build_version(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "APP_VERSION", "1.2.1")
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        assert instance.version_label.cget("text") == "v1.2.1"
    finally:
        instance.destroy()


def test_version_label_survives_a_language_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "APP_VERSION", "1.2.1")
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "language": "ru"})
    try:
        old = instance.version_label
        instance.language_buttons["en"].invoke()
        assert instance.version_label is not old
        assert instance.version_label.cget("text") == "v1.2.1"
    finally:
        i18n.set_language("en")
        instance.destroy()

def test_live_settings_do_not_restart_the_engine_but_brightness_does(tmp_path):
    class RunningSupervisor(FakeSupervisor):
        def is_running(self):
            return True

    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    instance.supervisor = RunningSupervisor()
    try:
        instance.sat_var.set(2.0)
        instance.zones_var.set(2)
        instance.fps_var.set(25)
        instance.min_bright_var.set(4)
        assert instance._restart_job is None

        instance.bright_var.set(50)
        assert instance._restart_job is not None
    finally:
        instance.destroy()

def test_monitor_labels_are_numbered_and_mark_the_primary():
    i18n.set_language("en")
    labels = app_module.monitor_choices([
        {"width": 2560, "height": 1440},
        {"width": 1920, "height": 1080},
    ])
    assert labels == {
        "1 — 2560×1440 (primary)": 1,
        "2 — 1920×1080": 2,
    }
    i18n.set_language("ru")
    ru = app_module.monitor_choices([{"width": 800, "height": 600}])
    assert list(ru) == ["1 — 800×600 (основной)"]


def test_selecting_a_monitor_updates_config_without_restart(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "monitor": 1})
    try:
        labels = {"1 — 100×100 (primary)": 1, "2 — 200×200": 2}
        instance._monitor_labels = labels
        instance.monitor_combo.configure(values=list(labels))
        instance.monitor_var.set("2 — 200×200")
        instance._on_change()
        instance._flush_save()
        assert read_config(tmp_path)["monitor"] == 2
        assert instance._restart_job is None
    finally:
        instance.destroy()


def test_pause_action_from_the_queue_updates_state_and_label(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "paused": False})
    try:
        instance._actions.put("pause")
        instance._drain_actions()
        assert instance.settings.paused is True
        assert instance.pause_button.cget("text") == i18n.tr("resume")

        instance._actions.put("pause")
        instance._drain_actions()
        assert instance.settings.paused is False
    finally:
        instance.destroy()


def test_diagnostics_payload_contains_version_paths_and_status(tmp_path,
                                                              monkeypatch):
    monkeypatch.setattr(app_module, "APP_VERSION", "1.3.0")
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    instance.supervisor = FakeSupervisor()
    try:
        text = instance.diagnostics_payload()
        assert "v1.3.0" in text
        assert str(instance.config_path) in text
        assert str(instance.log_path) in text
        assert "stopped" in text
    finally:
        instance.destroy()


def test_diagnostics_dialog_builds_and_closes(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance.show_diagnostics()
        assert instance._diagnostics_window is not None
        instance._diagnostics_window.destroy()
    finally:
        instance.destroy()


def test_failed_update_fetch_shows_nothing(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    monkeypatch.setattr(app_module.updates, "fetch_latest", lambda: None)
    try:
        instance._check_updates_worker()
        assert instance.update_var.get() == ""
    finally:
        instance.destroy()

def test_schedule_and_update_checkbox_are_saved_without_restart(tmp_path):
    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance.schedule_var.set(True)
        instance.schedule_off_var.set("23:30")
        instance.schedule_on_var.set("07:00")
        instance._on_change()
        instance._flush_save()
        assert read_config(tmp_path)["schedule_off"] == "23:30"
        assert read_config(tmp_path)["schedule_on"] == "07:00"

        instance.check_updates_var.set(False)
        instance._on_change()
        instance._flush_save()
        assert read_config(tmp_path)["check_updates"] is False
        assert instance._restart_job is None
    finally:
        instance.destroy()

def test_hotkey_pause_action_updates_the_tray_label(tmp_path, monkeypatch):
    instance = make_app(tmp_path, {"ip": "192.168.1.10", "paused": False})
    menu_items = []
    stopped = []
    _install_fake_tray(monkeypatch, menu_items, stopped)
    monkeypatch.setattr(instance, "_tray_image", lambda: object())
    try:
        assert instance._start_tray() is True
        pause_item = menu_items[1]
        assert pause_item.text(None) == i18n.tr("pause")

        instance._actions.put("pause")       # так делает горячая клавиша
        instance._drain_actions()
        assert instance.settings.paused is True
        assert pause_item.text(None) == i18n.tr("resume")
    finally:
        instance.destroy()

def test_window_height_covers_the_footer_after_every_reflow(tmp_path):
    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from descendants(child)

    instance = make_app(tmp_path, {"ip": "192.168.1.10"})
    try:
        instance.show()
        for _ in range(3):
            instance.root.update_idletasks()
            instance.root.update()
        assert instance.root.winfo_height() >= instance.root.winfo_reqheight()
        assert instance.pause_button.winfo_ismapped()
        assert instance.diagnostics_button.winfo_ismapped()
        collapsed_height = instance.root.winfo_height()
        collapsed_width = instance.root.winfo_width()
        assert not any(w.winfo_class() == "TScrollbar"
                       for w in descendants(instance.root))

        instance.language_buttons["en"].invoke()
        for _ in range(3):
            instance.root.update_idletasks()
            instance.root.update()
        assert instance.root.winfo_height() >= instance.root.winfo_reqheight()
        assert instance.pause_button.winfo_ismapped()
        assert instance.diagnostics_button.winfo_ismapped()

        instance.toggle_advanced()
        for _ in range(3):
            instance.root.update_idletasks()
            instance.root.update()
        assert instance.root.winfo_height() >= instance.root.winfo_reqheight()
        assert instance.pause_button.winfo_ismapped()
        assert instance.diagnostics_button.winfo_ismapped()
        assert instance.root.winfo_width() <= collapsed_width + 40
        rows = instance.advanced_frame.winfo_children()
        assert len(rows) == 13
        assert all(row.winfo_ismapped() for row in rows)
        for parent in [instance.advanced_frame] + list(rows):
            width = parent.winfo_width()
            height = parent.winfo_height()
            for child in parent.winfo_children():
                assert child.winfo_x() + child.winfo_width() <= width
                assert child.winfo_y() + child.winfo_height() <= height
        assert not any(w.winfo_class() == "TScrollbar"
                       for w in descendants(instance.root))

        instance.toggle_advanced()
        for _ in range(3):
            instance.root.update_idletasks()
            instance.root.update()
        assert instance.root.winfo_height() == collapsed_height
        assert instance.root.winfo_width() == collapsed_width
    finally:
        i18n.set_language("en")
        instance.destroy()
