# -*- coding: utf-8 -*-
"""Контракт движка с оболочкой: флаги, status.json, файл-флаг паузы.

Все запуски идут на 127.0.0.1 — настоящую лампу тесты не трогают,
«connection refused» здесь штатный путь.
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = [sys.executable, os.path.join(HERE, "src", "ambilight.py")]
PIDFILE = os.path.join(HERE, "src", "ambilight.pid")


@pytest.fixture()
def engine_module():
    """Движок в этом же процессе: так подменяются порты, класс Tcp и мьютекс."""
    saved_hook = sys.excepthook
    import ambilight
    sys.excepthook = saved_hook          # импорт ставит свой _log_crash
    try:
        yield ambilight
    finally:
        sys.excepthook = saved_hook


def pin_globals(monkeypatch, engine):
    """Вернуть глобалы движка после main(): он пишет в них напрямую."""
    for name in ("CONFIG", "LOG", "ERROR_LOG", "PIDFILE"):
        monkeypatch.setattr(engine, name, getattr(engine, name))
    monkeypatch.setattr(engine, "_shutting_down", False)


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
    assert set(data) == {"ts", "state", "ip", "udp", "last_frame_ts", "error"}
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
    """paused > отказы > connected/tcp_fallback; тишина без попыток — не ошибка."""
    code = (
        "import sys; sys.path.insert(0, 'src'); import ambilight as a\n"
        "now = 1000.0\n"
        "print(a.compute_state(True, False, 0, 0, 0, now))\n"
        "print(a.compute_state(False, True, 0, 0, 0, now))\n"
        "print(a.compute_state(False, False, 0, 0, 0, now))\n"
        "print(a.compute_state(False, True, now - 100, 0, now - 100, now))\n"
        "print(a.compute_state(False, True, now - 5, now - 1, now - 1, now))\n"
        "print(a.compute_state(False, False, now - 5, now - 1, now - 1, now))\n"
        "print(a.compute_state(False, True, now - 5, now - 4, now - 1, now))\n"
        "print(a.compute_state(False, True, now - 11, 0, now - 1, now))\n"
        "print(a.compute_state(False, True, now - 30, now - 20, now - 20, now))\n"
        "print(a.compute_state(False, True, now - 5, now - 5, now - 5, now))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=HERE,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == [
        "paused",          # пауза важнее всего
        "connected",       # попыток не было — простой, не ошибка
        "tcp_fallback",    # простой без UDP-сессии
        "connected",       # долгий простой после успеха — всё ещё норма
        "connected",       # свежий отказ (< 3 с) — ещё не «молчит»
        "tcp_fallback",    # то же на TCP
        "lamp_silent",     # серия отказов живёт > 3 с, попытка недавняя
        "lamp_silent",     # успеха нет > 10 с, попытки продолжаются
        "connected",       # отказ брошен, попыток нет 10 с — снова простой
        "connected",       # одиночный отказ без повтора — не «молчит» (R10)
    ]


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


def test_failed_sends_become_lamp_silent(tmp_path):
    """Попытки идут и падают дольше 3 с — только это «лампа не отвечает»."""
    cfg = write_cfg(tmp_path)
    status = tmp_path / "status.json"
    # 8 с: на этой машине первый TCP-коннект к loopback идёт ~2 с,
    # поэтому серия отказов успевает перерасти порог 3 с до выхода.
    proc = subprocess.Popen(ENGINE + ["--engine", "--config", str(cfg),
                                      "--ip", "127.0.0.1", "--seconds", "8",
                                      "--status", str(status)])
    states = []
    try:
        deadline = time.time() + 30
        while time.time() < deadline and proc.poll() is None:
            if status.exists():
                try:
                    data = json.loads(status.read_text(encoding="utf-8"))
                except ValueError:
                    data = {}
                if data.get("state") and (not states or states[-1] != data["state"]):
                    states.append(data["state"])
                if data.get("state") == "lamp_silent":
                    break
            time.sleep(0.05)
        assert "lamp_silent" in states, states
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def test_persists_config_rule():
    """CLI-переопределения сохраняются только для старого .bat-запуска."""
    code = (
        "import sys, types; sys.path.insert(0, 'src'); import ambilight as a\n"
        "print(a.persists_config(types.SimpleNamespace(seconds=0, config=None)),\n"
        "      a.persists_config(types.SimpleNamespace(seconds=0, config='c.json')),\n"
        "      a.persists_config(types.SimpleNamespace(seconds=1, config=None)))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=HERE,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["True", "False", "False"]


def test_save_config_is_atomic_and_never_raises(engine_module, monkeypatch,
                                                tmp_path):
    engine = engine_module
    target = tmp_path / "config.json"
    target.write_text('{"ip": "old"}', encoding="utf-8")
    monkeypatch.setattr(engine, "CONFIG", str(target))

    engine.save_config({"ip": "10.0.0.1"})
    assert json.loads(target.read_text(encoding="utf-8"))["ip"] == "10.0.0.1"
    assert not list(tmp_path.glob(".*.tmp"))     # временный файл убран

    def broken(_cfg, _path):
        raise OSError("disk full")

    monkeypatch.setattr(engine.paths, "save_config", broken)
    engine.save_config({"ip": "10.0.0.2"})       # OSError не выходит наружу
    assert json.loads(target.read_text(encoding="utf-8"))["ip"] == "10.0.0.1"


def test_pid_file_rule():
    """pid пишем только standalone: не smoke и не --status.

    Живой прогон без --seconds здесь невозможен: рабочий движок автора
    держит мьютекс `Local\\AmbilightAmbient`, и тестовый экземпляр честно
    откажется стартовать. Поэтому проверяем само правило.
    """
    code = (
        "import sys; sys.path.insert(0, 'src'); import ambilight as a\n"
        "print(a.writes_pid(0, None), a.writes_pid(1, None), a.writes_pid(0, 's.json'))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=HERE,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["True", "False", "False"]


def test_log_rotates_at_one_mb(tmp_path):
    cfg = write_cfg(tmp_path)
    log = tmp_path / "engine.log"
    log.write_bytes(b"x" * (1024 * 1024 + 1))
    proc = subprocess.run(ENGINE + ["--engine", "--config", str(cfg),
                                    "--ip", "127.0.0.1", "--seconds", "1",
                                    "--log", str(log)], timeout=60)
    assert proc.returncode == 0
    rotated = tmp_path / "engine.log.1"
    assert rotated.exists()
    assert rotated.stat().st_size > 1024 * 1024
    assert log.stat().st_size < 1024 * 1024


def test_error_log_lives_next_to_log(tmp_path):
    """Под onefile HERE — temp, поэтому лог падений кладём рядом с --log."""
    code = (
        "import sys; sys.path.insert(0, 'src'); import ambilight as a\n"
        "print(a.error_log_for(sys.argv[1]))\n"
        "print(a.error_log_for(None) == a.ERROR_LOG)\n"
    )
    log = tmp_path / "sub" / "engine.log"
    proc = subprocess.run([sys.executable, "-c", code, str(log)], cwd=HERE,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0] == str(tmp_path / "sub" / "ambilight-error.log")
    assert lines[1] == "True"


def test_status_uses_paused_over_everything(tmp_path):
    """paused важнее простоя и отказов: пауза — не ошибка лампы."""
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


def test_pause_really_stops_colour_sends_one_warm_and_resumes(
        engine_module, monkeypatch, tmp_path):
    """Пауза: ни цвета, ни яркости; тёплый ровно один; после снятия — кадр.

    Движок запускается в этом процессе, чтобы подменить порты на локальные
    UDP/TCP-заглушки: иначе на мёртвом 127.0.0.1 отправок не видно вообще.
    """
    engine = engine_module
    pin_globals(monkeypatch, engine)

    received = []
    stop = threading.Event()

    udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_sock.bind(("127.0.0.1", 0))
    udp_sock.settimeout(0.1)
    udp_port = udp_sock.getsockname()[1]

    def udp_loop():
        while not stop.is_set():
            try:
                data, addr = udp_sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                obj = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                continue
            received.append((time.time(), obj))
            if obj.get("method") == "udp_sess_new":
                reply = json.dumps({"id": obj.get("id"), "method": "udp_sess_new",
                                    "params": {"token": "test-token"}}) + "\r\n"
                udp_sock.sendto(reply.encode(), addr)

    threading.Thread(target=udp_loop, daemon=True).start()

    tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    tcp_sock.bind(("127.0.0.1", 0))
    tcp_sock.listen(4)
    tcp_sock.settimeout(0.1)
    tcp_port = tcp_sock.getsockname()[1]
    conns = []

    def tcp_loop():
        while not stop.is_set():
            try:
                conn, _ = tcp_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conns.append(conn)

    threading.Thread(target=tcp_loop, daemon=True).start()

    monkeypatch.setattr(engine, "UDP_PORT", udp_port)
    monkeypatch.setattr(engine, "TCP_PORT", tcp_port)

    cfg = write_cfg(tmp_path, fps=20, zones=1)
    pause = tmp_path / "pause.flag"
    pause.write_text("1", encoding="utf-8")
    status = tmp_path / "status.json"
    monkeypatch.setattr(sys, "argv", [
        "ambilight.py", "--engine", "--config", str(cfg), "--ip", "127.0.0.1",
        "--fps", "20", "--zones", "1", "--seconds", "10",
        "--status", str(status), "--pause-file", str(pause)])

    result = {}

    def run():
        try:
            result["code"] = engine.main()
        except BaseException as exc:          # noqa: BLE001 — тест должен это увидеть
            result["error"] = repr(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    colour = {"bg_set_scene", "set_segment_rgb", "bg_set_bright"}
    warm_params = ["color", engine.WARM, 35]
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            if any(d.get("method") == "bg_set_scene" and d.get("params") == warm_params
                   for _, d in list(received)):
                break
            assert thread.is_alive(), result
            time.sleep(0.02)
        else:
            raise AssertionError("тёплый кадр на входе в паузу не пришёл: %r" % received)

        warm_before = [d for _, d in list(received)
                       if d.get("method") == "bg_set_scene" and d.get("params") == warm_params]
        assert len(warm_before) == 1, warm_before

        paused_at = time.time()
        time.sleep(1.2)
        during = [d for ts, d in list(received)
                  if ts > paused_at and d.get("method") in colour]
        assert during == [], during

        pause.unlink()
        resumed_at = time.time()
        frame = None
        while time.time() < resumed_at + 2.0:
            frames = [(ts, d) for ts, d in list(received)
                      if ts > resumed_at and d.get("method") in colour]
            if frames:
                frame = frames[0]
                break
            time.sleep(0.01)
        assert frame is not None, "после снятия паузы цвет не пошёл"
        assert frame[0] - resumed_at < 0.5, frame[0] - resumed_at
    finally:
        engine._shutting_down = True
        thread.join(15)
        stop.set()
        udp_sock.close()
        tcp_sock.close()
        for conn in conns:
            try:
                conn.close()
            except OSError:
                pass

    assert "error" not in result, result
    assert result.get("code") == 0


def test_ctrl_c_during_startup_still_writes_status(
        engine_module, monkeypatch, tmp_path):
    """Ctrl+C в первые секунды запуска: финальный статус всё равно пишется."""
    engine = engine_module
    pin_globals(monkeypatch, engine)
    cfg = write_cfg(tmp_path)
    status = tmp_path / "status.json"

    class DummyTcp:
        def __init__(self, ip):
            self.ip = ip

        def cmd(self, method, params):
            return True

        def close(self):
            pass

    def interrupt():
        raise KeyboardInterrupt

    monkeypatch.setattr(engine, "Tcp", DummyTcp)
    monkeypatch.setattr(engine, "single_instance", interrupt)
    monkeypatch.setattr(sys, "argv", [
        "ambilight.py", "--engine", "--config", str(cfg), "--ip", "127.0.0.1",
        "--status", str(status)])

    assert engine.main() == 0
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["state"] == "stopped"
    assert data["ip"] == "127.0.0.1"


def test_already_running_writes_a_status_before_exiting(
        engine_module, monkeypatch, tmp_path):
    """Чужой мьютекс: окно должно увидеть already_running, а не «упал»."""
    engine = engine_module
    pin_globals(monkeypatch, engine)
    cfg = write_cfg(tmp_path)
    status = tmp_path / "status.json"
    monkeypatch.setattr(engine, "single_instance", lambda: None)
    monkeypatch.setattr(sys, "argv", [
        "ambilight.py", "--engine", "--config", str(cfg),
        "--ip", "127.0.0.1", "--status", str(status)])

    assert engine.main() == 0
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["state"] == "already_running"
    assert data["ip"] == "127.0.0.1"
