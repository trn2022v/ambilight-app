# -*- coding: utf-8 -*-
"""Порядок яркости и сегментов в одной UDP-сессии (замер на лампе)."""
import json
import sys
import time

import pytest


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

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def close(self):
        pass

    def grab(self, _region):
        raise AssertionError("grab_zones is patched in this test")


class OrderUdp:
    """Записывает порядок команд; после reopen даёт новую сессию."""

    def __init__(self):
        self.token = "session-1"
        self.last_keepalive = time.time()
        self.fail_since = 0.0
        self.calls = []
        self.reopens = 0

    def bright(self, value):
        self.calls.append(("bg_set_bright", value))
        return True

    def segments(self, colors):
        self.calls.append(("set_segment_rgb", None))
        return True

    def frame(self, r, g, b, bright):
        self.calls.append(("bg_set_scene", bright))
        return True

    def keepalive(self):
        self.last_keepalive = time.time()
        return True

    def poll(self):
        return False

    def reopen(self):
        self.reopens += 1
        self.calls.append(("reopen", None))
        self.token = "session-%d" % (self.reopens + 1)
        self.last_keepalive = time.time()
        return True

    def close(self):
        pass


class DummyTcp:
    def __init__(self, _ip):
        pass

    def cmd(self, _method, _params):
        return True

    def close(self):
        pass


class RecordingFrontTcp:
    def __init__(self, _ip):
        self.udp = None

    def ensure_main_power(self, want_on):
        self.udp.calls.append(("main_power", want_on))
        return True

    def send(self, _method, _params):
        return True

    def idle(self):
        pass

    def close(self):
        pass


def test_brightness_precedes_the_first_segment_once_per_session(
        engine_module, monkeypatch, tmp_path):
    engine = engine_module
    udp = OrderUdp()
    state = {"grab": 0, "dropped": False}

    def fake_grab(*_args):
        state["grab"] += 1
        if state["grab"] == 3 and not state["dropped"]:
            udp.token = None            # сессия умерла; reopen случится ~4 с
            state["dropped"] = True
        return ([[120, 80, 40] for _ in range(3)], [120.0, 110.0, 100.0])

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"ip": "127.0.0.1", "fps": 30, "zones": 3}),
                   encoding="utf-8")
    status = tmp_path / "status.json"
    pin_globals(monkeypatch, engine)
    monkeypatch.setattr(engine, "Tcp", DummyTcp)
    monkeypatch.setattr(engine, "Udp", lambda _ip: udp)
    front = RecordingFrontTcp("")
    front.udp = udp
    monkeypatch.setattr(engine, "FrontTcp", lambda _ip: front)
    monkeypatch.setattr(engine.mss, "MSS", FakeScreen)
    monkeypatch.setattr(engine, "grab_zones", fake_grab)
    monkeypatch.setattr(sys, "argv", [
        "ambilight.py", "--engine", "--config", str(cfg),
        "--ip", "127.0.0.1", "--seconds", "7", "--zones", "3",
        "--status", str(status)])

    assert engine.main() == 0
    assert udp.reopens == 1

    methods = [method for method, _ in udp.calls]
    assert methods.count("bg_set_bright") == 2      # ровно по одному на сессию

    # Каждая сессия: яркость до её первого сегмента и только один раз.
    sessions = [[]]
    for method, value in udp.calls:
        if method == "reopen":
            sessions.append([])
        else:
            sessions[-1].append((method, value))
    assert len(sessions) == 2
    for session in sessions:
        names = [method for method, _ in session]
        first_bright = names.index("bg_set_bright")
        first_segment = names.index("set_segment_rgb")
        asserts_main = names.index("main_power")
        assert asserts_main < first_segment
        assert first_bright < first_segment
        assert names.count("bg_set_bright") == 1
        assert names.count("main_power") == 1
