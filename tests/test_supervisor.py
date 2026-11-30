# -*- coding: utf-8 -*-
"""Супервизор движка: запуск дочерним процессом, статус, остановка.

Вместо настоящего движка запускается ``tests/fake_engine.py``: те же флаги
и тот же контракт status.json, но без экрана и лампы.
"""
import json
import os
import sys
import threading
import time

import pytest

import supervisor

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE = os.path.join(HERE, "tests", "fake_engine.py")


def make_supervisor(tmp_path, *extra):
    return supervisor.Supervisor(
        [sys.executable, FAKE] + list(extra),
        tmp_path / "c.json", tmp_path / "l.log",
        tmp_path / "s.json", tmp_path / "p.flag")


def wait_state(sup, state, timeout=10.0):
    deadline = time.time() + timeout
    data = {}
    while time.time() < deadline:
        data = sup.status()
        if data.get("state") == state:
            return data
        time.sleep(0.05)
    raise AssertionError("статус %r не наступил за %.1f с: %r" % (state, timeout, data))


@pytest.fixture()
def sup(tmp_path):
    instance = make_supervisor(tmp_path)
    try:
        yield instance
    finally:
        instance.stop()


def test_start_writes_status_and_stop_terminates(sup):
    sup.start()
    time.sleep(1.5)
    data = sup.status()
    assert data["state"] == "connected"
    # прочие ключи движка не теряются
    assert {"ts", "ip", "udp", "last_frame_ts", "error"} <= set(data)
    assert sup.is_running()

    sup.stop()
    assert not sup.is_running()
    assert sup.status()["state"] == "stopped"


def test_status_is_crashed_when_status_file_is_stale(tmp_path):
    sup = supervisor.Supervisor([], tmp_path / "c.json", tmp_path / "l.log",
                                tmp_path / "s.json", tmp_path / "p.flag")
    (tmp_path / "s.json").write_text('{"ts": 0, "state": "connected"}')
    assert sup.status()["state"] == "crashed"


def test_crashed_engine_reports_crashed(tmp_path):
    """Движок умер сам: свежий status.json его не оживляет."""
    sup = make_supervisor(tmp_path, "--exit-after", "0.4")
    try:
        sup.start()
        time.sleep(0.9)
        assert not sup.is_running()
        assert sup.status()["state"] == "crashed"
    finally:
        sup.stop()


def test_fresh_already_running_is_reported_not_crashed(tmp_path):
    """Дочерний процесс, увидевший чужой мьютекс, не должен выглядеть крахом."""
    sup = supervisor.Supervisor([], tmp_path / "c.json", tmp_path / "l.log",
                                tmp_path / "s.json", tmp_path / "p.flag")
    (tmp_path / "s.json").write_text(json.dumps(
        {"ts": time.time(), "state": "already_running", "ip": "192.168.1.10"}),
        encoding="utf-8")

    assert sup.status()["state"] == "already_running"

    # Ребёнок уже вышел, файл протух — это всё ещё не «упал»: Restart
    # зациклил бы запуск, пока жив чужой движок.
    (tmp_path / "s.json").write_text(
        '{"ts": 0, "state": "already_running"}', encoding="utf-8")
    assert sup.status()["state"] == "already_running"


def test_stale_already_running_falls_back_to_crashed(tmp_path):
    sup = supervisor.Supervisor([], tmp_path / "c.json", tmp_path / "l.log",
                                tmp_path / "s.json", tmp_path / "p.flag")
    (tmp_path / "s.json").write_text(
        '{"ts": 0, "state": "already_running"}', encoding="utf-8")

    assert sup.status()["state"] == "crashed"


def test_start_is_idempotent(sup):
    sup.start()
    wait_state(sup, "connected")
    sup.start()
    time.sleep(0.8)
    assert sup.log_path.read_text(encoding="utf-8").count("engine started") == 1
    assert sup.status()["state"] == "connected"


def test_stop_when_not_running_is_noop(tmp_path):
    sup = make_supervisor(tmp_path)
    sup.stop()
    assert not sup.is_running()
    sup.stop()                      # повторная остановка тоже не ошибка


def test_status_does_not_wait_for_a_held_lock(tmp_path):
    """Таймер окна не замирает, пока restart держит блокировку."""
    sup = make_supervisor(tmp_path)
    cached = sup.status()           # без процесса — crashed, кладём в кэш
    held = threading.Event()
    release = threading.Event()

    def hold_lock():
        with sup._lock:
            held.set()
            release.wait(2)

    thread = threading.Thread(target=hold_lock)
    thread.start()
    try:
        assert held.wait(2)
        began = time.monotonic()
        data = sup.status()
        elapsed = time.monotonic() - began
    finally:
        release.set()
        thread.join(2)

    assert elapsed < 0.2
    assert data == cached


def test_status_without_cache_while_lock_is_held_is_starting(tmp_path):
    sup = make_supervisor(tmp_path)
    held = threading.Event()
    release = threading.Event()

    def hold_lock():
        with sup._lock:
            held.set()
            release.wait(2)

    thread = threading.Thread(target=hold_lock)
    thread.start()
    try:
        assert held.wait(2)
        assert sup.status() == {"state": "starting"}
    finally:
        release.set()
        thread.join(2)


def test_shutdown_prevents_later_start_and_restart(tmp_path):
    sup = make_supervisor(tmp_path)
    sup.shutdown()
    sup.start()
    sup.restart()
    assert not sup.is_running()
    assert not sup.log_path.exists()      # процесс так и не был запущен


def test_status_starting_until_engine_writes_first_status(tmp_path):
    """Движок стартует ~4 с; до первого status.json он «starting», не «crashed»."""
    sup = make_supervisor(tmp_path, "--first-delay", "1.5")
    try:
        sup.start()
        assert sup.status() == {"state": "starting"}
        wait_state(sup, "connected", timeout=5.0)
    finally:
        sup.stop()


def test_stale_status_after_a_fresh_one_is_crashed(tmp_path):
    """Свежий статус был, потом файл протух при живом процессе — движок завис."""
    sup = make_supervisor(tmp_path, "--tick", "30")
    try:
        sup.start()
        wait_state(sup, "connected")
        sup.status_path.write_text(
            json.dumps({"ts": 0, "state": "connected", "ip": "192.168.1.10"}),
            encoding="utf-8")
        data = sup.status()
        assert data["state"] == "crashed"
        assert data["ip"] == "192.168.1.10"      # прочие ключи сохраняются
    finally:
        sup.stop()


def test_stale_status_without_any_fresh_status_is_starting(tmp_path):
    """Пока движок ни разу не отчитался, протухший файл не значит «упал»."""
    sup = make_supervisor(tmp_path, "--first-delay", "5")
    try:
        sup.start()
        sup.status_path.write_text(
            json.dumps({"ts": 0, "state": "connected"}), encoding="utf-8")
        assert sup.status()["state"] == "starting"
    finally:
        sup.stop()


def test_stop_waits_for_warm_scene_before_terminate(tmp_path):
    """R13: пауза-флаг → тёплый кадр → terminate, а не наоборот."""
    sup = make_supervisor(tmp_path)
    try:
        sup.start()
        wait_state(sup, "connected")
        sup.stop(timeout=5.0)
        log = sup.log_path.read_text(encoding="utf-8")
        assert "bg_set_scene WARM 35" in log
        assert not sup.is_running()
        assert not sup.pause_path.exists()       # флаг убран за собой
    finally:
        sup.stop()


def test_restart_spawns_new_engine(sup):
    sup.start()
    wait_state(sup, "connected")
    sup.restart()
    wait_state(sup, "connected")
    assert sup.log_path.read_text(encoding="utf-8").count("engine started") == 2
    assert sup.is_running()


def test_leftover_pause_flag_is_cleared_on_start(sup):
    """Флаг паузы от прошлого запуска не должен останавливать новый движок."""
    sup.pause_path.write_text("1", encoding="utf-8")
    try:
        sup.start()
        assert wait_state(sup, "connected")["state"] == "connected"
        assert not sup.pause_path.exists()
    finally:
        sup.stop()

def test_command_passes_the_front_file_path(tmp_path):
    sup = make_supervisor(tmp_path)
    cmd = sup.command()
    assert cmd[cmd.index("--front-file") + 1] == str(
        tmp_path / "front.json")
