# -*- coding: utf-8 -*-
"""Живые настройки, адаптивный fps и перезапуск переднего света без рестарта."""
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
    def __init__(self):
        self.monitors = [
            {"top": 0, "left": 0, "width": 2000, "height": 2000},
            {"top": 0, "left": 0, "width": 100, "height": 100},
            {"top": 0, "left": 500, "width": 100, "height": 100},
        ]

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def close(self):
        pass


class DummyTcp:
    def __init__(self, _ip):
        pass

    def cmd(self, _method, _params):
        return True

    def close(self):
        pass


class DummyUdp:
    def __init__(self):
        self.token = "session-1"
        self.last_keepalive = time.time()
        self.fail_since = 0.0
        self.reopens = []
        self.calls = []

    def bright(self, value):
        self.calls.append((time.monotonic(), "bg_set_bright", value))
        return True

    def segments(self, colors):
        self.calls.append((time.monotonic(), "set_segment_rgb", None))
        return True

    def frame(self, r, g, b, bright):
        self.calls.append((time.monotonic(), "bg_set_scene", bright))
        return True

    def keepalive(self):
        self.last_keepalive = time.time()
        return True

    def poll(self):
        return False

    def reopen(self):
        self.reopens.append(time.monotonic())
        self.calls.append((time.monotonic(), "udp_sess_new", None))
        self.token = "session-%d" % (len(self.reopens) + 1)
        self.last_keepalive = time.time()
        return True

    def close(self):
        pass


class RecordingFrontTcp:
    def __init__(self, _ip):
        self.calls = []

    def ensure_main_power(self, want_on):
        self.calls.append((time.monotonic(), "main_power", want_on))
        return True

    def send(self, method, params):
        self.calls.append((time.monotonic(), method, params))
        return True

    def idle(self):
        pass

    def close(self):
        pass


def write_config(path, **values):
    data = {
        "ip": "127.0.0.1", "fps": 30, "fps_idle": 10, "monitor": 1,
        "zones": 1, "mode": "top", "top": 0.25, "saturation": 1.35,
        "min_bright": 8, "smooth_ms": 150, "bright": 80,
        "front_bright": 60, "front_ct": 4000, "front_on": True,
    }
    data.update(values)
    path.write_text(json.dumps(data), encoding="utf-8")


def start(engine, monkeypatch, tmp_path, seconds, grab, udp=None,
          front_tcp=None):
    cfg = tmp_path / "config.json"
    status = tmp_path / "status.json"
    pin_globals(monkeypatch, engine)
    monkeypatch.setattr(engine, "Tcp", DummyTcp)
    monkeypatch.setattr(engine, "Udp", lambda _ip: udp or DummyUdp())
    monkeypatch.setattr(engine.mss, "MSS", FakeScreen)
    monkeypatch.setattr(engine, "grab_zones", grab)
    if front_tcp is not None:
        monkeypatch.setattr(engine, "FrontTcp", lambda _ip: front_tcp)
    monkeypatch.setattr(sys, "argv", [
        "ambilight.py", "--engine", "--config", str(cfg),
        "--ip", "127.0.0.1", "--seconds", str(seconds),
        "--status", str(status)])
    return engine.main()


def test_live_settings_change_without_new_session(engine_module, monkeypatch,
                                                  tmp_path):
    engine = engine_module
    cfg = tmp_path / "config.json"
    write_config(cfg)
    records = []
    saturations = []
    start_at = time.monotonic()
    changed = {"done": False}
    real_boost = engine.boost

    def recording_boost(color, k):
        saturations.append(k)
        return real_boost(color, k)

    def grab(_sct, monitor, mode, top, zones):
        elapsed = time.monotonic() - start_at
        records.append((elapsed, zones, mode, top, monitor.get("left")))
        if elapsed >= 1.2 and not changed["done"]:
            changed["done"] = True
            write_config(cfg, zones=2, mode="average", top=0.5,
                         monitor=2, saturation=2.0)
        return ([[100, 50, 50] for _ in range(zones)],
                [100.0 for _ in range(zones)])

    class Udp(DummyUdp):
        def reopen(self):
            raise AssertionError("live settings must not reopen the session")

    udp = Udp()
    monkeypatch.setattr(engine, "boost", recording_boost)
    assert start(engine, monkeypatch, tmp_path, 3.8, grab, udp=udp) == 0

    later = [item for item in records if item[0] > 2.3]
    assert later, records
    assert any(item[1] == 2 and item[2] == "average"
               and abs(item[3] - 0.5) < 1e-6 and item[4] == 500
               for item in later), later
    assert 2.0 in saturations
    assert udp.reopens == []


def test_adaptive_fps_idles_and_wakes_on_change(engine_module, monkeypatch,
                                                tmp_path):
    engine = engine_module
    cfg = tmp_path / "config.json"
    write_config(cfg, zones=3, fps=30, fps_idle=10)
    times = []
    start_at = time.monotonic()

    def grab(_sct, _monitor, _mode, _top, zones):
        elapsed = time.monotonic() - start_at
        times.append(elapsed)
        color = [200, 40, 40] if elapsed < 3.8 else [40, 200, 40]
        return ([color for _ in range(zones)], [120.0 for _ in range(zones)])

    assert start(engine, monkeypatch, tmp_path, 5.8, grab) == 0

    idle = [t for t in times if 2.8 <= t < 3.5]
    active = [t for t in times if 4.3 <= t < 5.3]
    assert len(idle) <= 12, (len(idle), idle)
    assert len(active) >= 18, (len(active), active)


def test_front_change_reopens_before_segments(engine_module, monkeypatch,
                                              tmp_path):
    engine = engine_module
    cfg = tmp_path / "config.json"
    write_config(cfg, zones=3)
    front = tmp_path / "front.json"
    front.write_text(json.dumps({"bright": 60, "ct": 4000, "on": True}),
                     encoding="utf-8")
    udp = DummyUdp()
    front_tcp = RecordingFrontTcp("")
    start_at = time.monotonic()
    changed = {"done": False}

    def grab(_sct, _monitor, _mode, _top, zones):
        elapsed = time.monotonic() - start_at
        if elapsed >= 1.3 and not changed["done"]:
            changed["done"] = True
            front.write_text(json.dumps(
                {"bright": 35, "ct": 3200, "on": False}), encoding="utf-8")
        return ([[100, 50, 50] for _ in range(zones)],
                [100.0 for _ in range(zones)])

    assert start(engine, monkeypatch, tmp_path, 4.0, grab, udp=udp,
                 front_tcp=front_tcp) == 0

    combined = sorted(udp.calls + front_tcp.calls)
    reopen_at = next(t for t, method, _ in combined
                     if method == "udp_sess_new")
    after = [(t, method, params) for t, method, params in combined
             if t >= reopen_at]
    methods = [method for _, method, _ in after]
    assert ("main_power", False) in [(method, params)
                                     for _, method, params in after]
    assert "set_bright" in methods and "set_ct_abx" in methods
    assert methods.index("main_power") < methods.index("set_bright")
    assert methods.index("set_bright") < methods.index("set_ct_abx")
    assert methods.index("set_ct_abx") < methods.index("set_segment_rgb")
    resume_at = after[methods.index("set_segment_rgb")][0]
    assert resume_at - reopen_at <= 1.8

def test_small_periodic_noise_does_not_reset_idle(engine_module, monkeypatch,
                                                  tmp_path):
    """Живой рабочий стол мигает мелочью: она не должна держать 30 fps."""
    engine = engine_module
    cfg = tmp_path / "config.json"
    write_config(cfg, zones=3, fps=30, fps_idle=2)
    times = []
    start_at = time.monotonic()

    def grab(_sct, _monitor, _mode, _top, zones):
        elapsed = time.monotonic() - start_at
        times.append(elapsed)
        # Небольшое изменение (12 на канал) раз в 0.4 с: сегмент уходит,
        # но это не смена сцены и будить fps не должно.
        shade = 112 if int(elapsed / 0.4) % 2 else 100
        color = [shade, 50, 50]
        return ([color for _ in range(zones)], [100.0 for _ in range(zones)])

    assert start(engine, monkeypatch, tmp_path, 5.0, grab) == 0
    late = [t for t in times if 2.5 <= t < 4.8]
    # При 2 fps это 2-4 кадра в секунду; при сбросе idle было бы ~30.
    assert len(late) <= 12, (len(late), late)
