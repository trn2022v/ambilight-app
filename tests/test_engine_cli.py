# -*- coding: utf-8 -*-
"""Контракт движка с оболочкой: флаги, status.json, файл-флаг паузы.

Все запуски идут на 127.0.0.1 — настоящую лампу тесты не трогают,
«connection refused» здесь штатный путь.
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = [sys.executable, os.path.join(HERE, "src", "ambilight.py")]
PIDFILE = os.path.join(HERE, "src", "ambilight.pid")


def write_cfg(tmp_path, **extra):
    """Временный конфиг, чтобы не читать и не писать боевой config.json."""
    cfg = tmp_path / "config.json"
    data = {"ip": "127.0.0.1", "fps": 30, "zones": 1}
    data.update(extra)
    cfg.write_text(json.dumps(data), encoding="utf-8")
    return cfg


def read_status(path, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                pass
        time.sleep(0.05)
    raise AssertionError("status.json так и не появился: %s" % path)


def test_status_file_written_with_contract_keys(tmp_path):
    cfg = write_cfg(tmp_path)
    status = tmp_path / "status.json"
    proc = subprocess.run(ENGINE + ["--engine", "--config", str(cfg),
                                    "--ip", "127.0.0.1", "--seconds", "1",
                                    "--status", str(status)], timeout=60)
    assert proc.returncode == 0
    data = json.loads(status.read_text(encoding="utf-8"))
    assert set(data) >= {"ts", "state", "ip", "udp", "last_frame_ts", "error"}
    assert data["ip"] == "127.0.0.1"
    assert data["state"] == "stopped"          # чистый выход по --seconds


def test_pause_file_keeps_engine_alive(tmp_path):
    cfg = write_cfg(tmp_path)
    pause = tmp_path / "pause.flag"
    pause.write_text("1", encoding="utf-8")
    status = tmp_path / "status.json"
    proc = subprocess.run(ENGINE + ["--engine", "--config", str(cfg),
                                    "--ip", "127.0.0.1", "--seconds", "2",
                                    "--status", str(status),
                                    "--pause-file", str(pause)], timeout=60)
    assert proc.returncode == 0
    assert json.loads(status.read_text(encoding="utf-8"))["state"] == "paused"


def test_config_flag_is_honoured(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text('{"ip": "127.0.0.1", "fps": 15}', encoding="utf-8")
    status = tmp_path / "status.json"
    proc = subprocess.run(ENGINE + ["--engine", "--config", str(cfg),
                                    "--seconds", "1", "--status", str(status)],
                          timeout=60)
    assert proc.returncode == 0
    # ip без --ip взят из временного конфига, а не из src/config.json
    assert json.loads(status.read_text(encoding="utf-8"))["ip"] == "127.0.0.1"
    assert json.loads(cfg.read_text(encoding="utf-8"))["fps"] == 15


def test_smoke_run_leaves_pid_file_alone(tmp_path):
    """--seconds не должен ни занимать мьютекс, ни трогать pid-файл демона."""
    cfg = write_cfg(tmp_path)
    before = None
    if os.path.exists(PIDFILE):
        with open(PIDFILE, "rb") as f:
            before = (os.stat(PIDFILE).st_mtime_ns, f.read())
    proc = subprocess.run(ENGINE + ["--engine", "--config", str(cfg),
                                    "--ip", "127.0.0.1", "--seconds", "1"],
                          timeout=60)
    assert proc.returncode == 0
    if before is None:
        assert not os.path.exists(PIDFILE), "smoke-запуск создал pid-файл"
    else:
        with open(PIDFILE, "rb") as f:
            assert (os.stat(PIDFILE).st_mtime_ns, f.read()) == before


def test_log_flag_captures_output(tmp_path):
    cfg = write_cfg(tmp_path)
    log = tmp_path / "engine.log"
    proc = subprocess.run(ENGINE + ["--engine", "--config", str(cfg),
                                    "--ip", "127.0.0.1", "--seconds", "1",
                                    "--log", str(log)], timeout=60)
    assert proc.returncode == 0
    text = log.read_text(encoding="utf-8")
    assert "лампа: 127.0.0.1" in text


def test_engine_leaves_pause_and_keeps_running(tmp_path):
    """Файл сняли — движок жив, не падает и меняет state."""
    cfg = write_cfg(tmp_path)
    pause = tmp_path / "pause.flag"
    pause.write_text("1", encoding="utf-8")
    status = tmp_path / "status.json"
    proc = subprocess.Popen(ENGINE + ["--engine", "--config", str(cfg),
                                      "--ip", "127.0.0.1", "--seconds", "20",
                                      "--status", str(status),
                                      "--pause-file", str(pause)])
    try:
        assert read_status(status, 20)["state"] == "paused"
        pause.unlink()
        deadline = time.time() + 10
        data = {}
        while time.time() < deadline:
            data = read_status(status, 5)
            if data["state"] != "paused":
                break
            time.sleep(0.1)
        assert data["state"] in ("connected", "tcp_fallback", "lamp_silent")
        assert proc.poll() is None, "движок завершился после снятия паузы"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_compute_state_contract():
    """paused > lamp_silent > connected/tcp_fallback — ровно по контракту."""
    code = (
        "import sys; sys.path.insert(0, 'src'); import ambilight as a\n"
        "now = 1000.0\n"
        "print(a.compute_state(True, False, 0, now))\n"
        "print(a.compute_state(True, True, now, now))\n"
        "print(a.compute_state(False, True, now, now))\n"
        "print(a.compute_state(False, False, now, now))\n"
        "print(a.compute_state(False, True, now - 11, now))\n"
        "print(a.compute_state(False, True, now - 9, now))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=HERE,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["paused", "paused", "connected",
                                   "tcp_fallback", "lamp_silent", "connected"]


def test_helpers_are_safe_on_bad_paths(tmp_path):
    """write_status/pause_requested не бросают исключений даже без каталога."""
    code = (
        "import sys; sys.path.insert(0, 'src'); import ambilight\n"
        "missing = sys.argv[1]\n"
        "ambilight.write_status(missing, {'state': 'x'})\n"
        "print(ambilight.pause_requested(None), ambilight.pause_requested(sys.argv[2]))\n"
        "ambilight.write_status(sys.argv[3], {'state': 'x'})\n"
    )
    ok = tmp_path / "ok.json"
    proc = subprocess.run([sys.executable, "-c", code,
                           str(tmp_path / "no" / "dir" / "status.json"),
                           str(tmp_path), str(ok)],
                          cwd=HERE, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["False", "True"]
    assert json.loads(ok.read_text(encoding="utf-8"))["state"] == "x"


def test_status_uses_paused_over_everything(tmp_path):
    """paused важнее lamp_silent даже если кадров не было вовсе."""
    cfg = write_cfg(tmp_path)
    pause = tmp_path / "pause.flag"
    pause.write_text("1", encoding="utf-8")
    status = tmp_path / "status.json"
    proc = subprocess.run(ENGINE + ["--engine", "--config", str(cfg),
                                    "--ip", "127.0.0.1", "--seconds", "1",
                                    "--status", str(status),
                                    "--pause-file", str(pause)], timeout=60)
    assert proc.returncode == 0
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["state"] == "paused"
    assert data["udp"] is False
    assert data["error"] == ""
