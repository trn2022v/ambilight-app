# -*- coding: utf-8 -*-
"""Захват экрана без рабочего стола: движок ждёт, а не падает."""
import json
import sys
import time

import pytest
from mss.exception import ScreenShotError


@pytest.fixture()
def engine_module():
    saved_hook = sys.excepthook
    import ambilight
    sys.excepthook = saved_hook
    try:
        yield ambilight
    finally:
        sys.excepthook = saved_hook


def pin_globals(monkeypatch, engine):
    for name in ("CONFIG", "LOG", "ERROR_LOG", "PIDFILE"):
        monkeypatch.setattr(engine, name, getattr(engine, name))
    monkeypatch.setattr(engine, "_shutting_down", False)


class FakeScreen:
    monitors = [None, {"top": 0, "left": 0, "width": 100, "height": 100}]

    def __init__(self):
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.closed = True

    def close(self):
        self.closed = True

    def grab(self, _region):
        raise ScreenShotError(
            "Windows graphics function failed: BitBlt: file not found")


class DummyUdp:
    def __init__(self):
        self.token = "test"
        self.last_keepalive = 0.0
        self.fail_since = 0.0
        self.frames = []
        self.segments = []
        self.brights = []

    def frame(self, r, g, b, bright):
        self.frames.append((r, g, b, bright))
        return True

    def segments(self, colors):
        self.segments.append(colors)
        return True

    def bright(self, value):
        self.brights.append(value)
        return True

    def keepalive(self):
        self.last_keepalive = time.time()
        return True

    def poll(self):
        return False

    def reopen(self):
        return False

    def close(self):
        pass


class DummyTcp:
    def __init__(self, _ip):
        self.commands = []

    def cmd(self, method, params):
        self.commands.append((method, params))
        return True

    def close(self):
        pass


def run_engine(engine, monkeypatch, tmp_path, seconds=2, grab=None,
               udp=None, mss_factory=None):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"ip": "127.0.0.1", "fps": 30, "zones": 1}),
                   encoding="utf-8")
    status = tmp_path / "status.json"
    udp = udp or DummyUdp()
    pin_globals(monkeypatch, engine)
    monkeypatch.setattr(engine, "Tcp", DummyTcp)
    monkeypatch.setattr(engine, "Udp", lambda _ip: udp)
    monkeypatch.setattr(engine.mss, "MSS", mss_factory or FakeScreen)
    if grab is not None:
        monkeypatch.setattr(engine, "grab_zones", grab)
    monkeypatch.setattr(sys, "argv", [
        "ambilight.py", "--engine", "--config", str(cfg),
        "--ip", "127.0.0.1", "--seconds", str(seconds),
        "--status", str(status)])
    code = engine.main()
    data = None
    if status.exists():
        data = json.loads(status.read_text(encoding="utf-8"))
    return code, data, udp


def test_grab_zones_returns_none_when_screen_is_unavailable(engine_module):
    engine = engine_module
    screen = FakeScreen()
    assert engine.grab_zones(
        screen, screen.monitors[1], "top", 0.25, 1) is None


def test_engine_rides_out_an_unavailable_desktop(engine_module, monkeypatch,
                                                 tmp_path):
    engine = engine_module
    code, data, _udp = run_engine(engine, monkeypatch, tmp_path, seconds=2)
    assert code == 0
    assert data is not None
    assert data["state"] == "stopped"


def test_engine_recovers_after_capture_failures(engine_module, monkeypatch,
                                                tmp_path):
    engine = engine_module
    calls = {"n": 0}
    statuses = []
    real_write = engine.write_status

    def fake_grab(*_args):
        calls["n"] += 1
        if calls["n"] <= 2:
            return None
        return ([[100, 150, 200]], [120.0])

    def record(path, payload):
        statuses.append(dict(payload))
        real_write(path, payload)

    monkeypatch.setattr(engine, "SCREEN_ERROR_AFTER", 0.0)
    monkeypatch.setattr(engine, "write_status", record)
    code, data, udp = run_engine(engine, monkeypatch, tmp_path, seconds=2,
                            grab=fake_grab)

    assert code == 0
    assert any(item["error"] == engine.SCREEN_UNAVAILABLE
               for item in statuses)
    assert statuses[-1]["error"] == ""
    assert data["error"] == ""
    assert calls["n"] >= 3                 # два провала, потом успех
    assert udp.frames                      # кадры снова пошли на лампу

def test_engine_waits_for_mss_creation(engine_module, monkeypatch, tmp_path):
    engine = engine_module
    attempts = {"n": 0}

    def factory():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ScreenShotError("no desktop yet")
        return FakeScreen()

    code, data, udp = run_engine(
        engine, monkeypatch, tmp_path, seconds=2,
        grab=lambda *_args: ([[100, 150, 200]], [120.0]),
        mss_factory=factory)

    assert code == 0
    assert attempts["n"] >= 2            # первая попытка упала, вторая прошла
    assert data["state"] == "stopped"
    assert udp.frames
