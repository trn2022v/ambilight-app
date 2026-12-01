# -*- coding: utf-8 -*-
"""Передний свет: файл окна → UDP-команды движка.

Всё на 127.0.0.1: настоящая лампа не трогается. Полный цикл движка
запускается в этом же процессе, чтобы подменить порты на локальные
заглушки — иначе на мёртвом loopback отправок не видно.
"""
import json
import socket
import sys
import threading
import time

import pytest


@pytest.fixture()
def engine_module():
    """Движок в этом же процессе: так подменяются порты и заглушки."""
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
    cfg = tmp_path / "config.json"
    data = {"ip": "127.0.0.1", "fps": 30, "zones": 1}
    data.update(extra)
    cfg.write_text(json.dumps(data), encoding="utf-8")
    return cfg


class LoopbackLamp:
    """UDP/TCP-заглушки лампы: UDP даёт токен, TCP принимает команды."""

    def __init__(self, engine, monkeypatch):
        self.received = []
        self.received_tcp = []
        self.bright = 60
        self.ct = 4000
        self.main_power = "on"
        self.stop_event = threading.Event()
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.udp.settimeout(0.1)
        self.tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.tcp.bind(("127.0.0.1", 0))
        self.tcp.listen(4)
        self.tcp.settimeout(0.1)
        self.conns = []
        monkeypatch.setattr(engine, "UDP_PORT", self.udp.getsockname()[1])
        monkeypatch.setattr(engine, "TCP_PORT", self.tcp.getsockname()[1])
        threading.Thread(target=self._udp_loop, daemon=True).start()
        threading.Thread(target=self._tcp_loop, daemon=True).start()

    def _udp_loop(self):
        while not self.stop_event.is_set():
            try:
                data, addr = self.udp.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                obj = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                continue
            self.received.append((time.monotonic(), obj))
            if obj.get("method") == "udp_sess_new":
                reply = json.dumps({"id": obj.get("id"),
                                    "method": "udp_sess_new",
                                    "params": {"token": "test-token"}}) + "\r\n"
                self.udp.sendto(reply.encode(), addr)

    def _tcp_loop(self):
        while not self.stop_event.is_set():
            try:
                conn, _ = self.tcp.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.conns.append(conn)
            threading.Thread(target=self._read_conn, args=(conn,),
                             daemon=True).start()

    def _read_conn(self, conn):
        buf = b""
        conn.settimeout(0.1)
        while not self.stop_event.is_set():
            try:
                chunk = conn.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\r\n" in buf:
                line, buf = buf.split(b"\r\n", 1)
                try:
                    obj = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                self.received_tcp.append((time.monotonic(), obj))
                method = obj.get("method")
                params = obj.get("params") or []
                if method == "set_bright":
                    try:
                        self.bright = int(float(params[0]))
                    except (IndexError, TypeError, ValueError):
                        pass
                elif method == "set_ct_abx":
                    try:
                        self.ct = int(float(params[0]))
                    except (IndexError, TypeError, ValueError):
                        pass
                elif method == "toggle":
                    self.main_power = ("off" if self.main_power == "on"
                                       else "on")
                if method == "get_prop":
                    values = []
                    for prop in params:
                        values.append({"bright": str(self.bright),
                                       "ct": str(self.ct),
                                       "power": "on",
                                       "main_power": self.main_power}.get(
                                           prop, "ok"))
                    reply = {"id": obj.get("id"), "result": values}
                else:
                    reply = {"id": obj.get("id"), "result": ["ok"]}
                try:
                    conn.sendall((json.dumps(reply) + "\r\n").encode())
                except OSError:
                    break

    def front_commands(self):
        return [(ts, obj) for ts, obj in list(self.received_tcp)
                if obj.get("method") in ("set_bright", "set_ct_abx")]

    def close(self):
        self.stop_event.set()
        for sock in (self.udp, self.tcp):
            try:
                sock.close()
            except OSError:
                pass
        for conn in self.conns:
            try:
                conn.close()
            except OSError:
                pass


class EngineRun:
    def __init__(self, engine, monkeypatch, tmp_path, seconds=8.0,
                 front_file=None):
        self.engine = engine
        self.cfg = write_cfg(tmp_path)
        self.status = tmp_path / "status.json"
        self.result = {}
        extra = [] if front_file is None else ["--front-file", str(front_file)]
        pin_globals(monkeypatch, engine)
        monkeypatch.setattr(sys, "argv", [
            "ambilight.py", "--engine", "--config", str(self.cfg),
            "--ip", "127.0.0.1", "--seconds", str(seconds),
            "--status", str(self.status)] + extra)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self.result["code"] = self.engine.main()
        except BaseException as exc:          # noqa: BLE001 — тест должен видеть
            self.result["error"] = repr(exc)

    def wait_for(self, predicate, timeout=6.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            if not self.thread.is_alive():
                return predicate()
            time.sleep(0.02)
        return predicate()

    def stop(self):
        self.engine._shutting_down = True
        self.thread.join(15)


def test_front_file_applies_once_and_ignores_repeat(engine_module, monkeypatch,
                                                    tmp_path):
    engine = engine_module
    front = tmp_path / "front.json"      # рядом со status.json — путь по умолчанию
    front.write_text('{"bright": 60, "ct": 4000}', encoding="utf-8")
    lamp = LoopbackLamp(engine, monkeypatch)
    run = EngineRun(engine, monkeypatch, tmp_path, seconds=9.0)
    try:
        assert run.wait_for(lambda: len(lamp.front_commands()) >= 2)
        assert [obj["params"] for _, obj in lamp.front_commands()] == [
            [60, "smooth", 200], [4000, "smooth", 200]]
        assert all("token" not in obj for _, obj in lamp.front_commands())

        front.write_text('{"bright": 20, "ct": 3000}', encoding="utf-8")
        assert run.wait_for(lambda: len(lamp.front_commands()) >= 4)
        commands = lamp.front_commands()[2:]
        assert [obj["params"] for _, obj in commands] == [
            [20, "smooth", 200], [3000, "smooth", 200]]
        # две команды — не чаще одной в секунду (TCP-квота лампы)
        assert commands[1][0] - commands[0][0] >= 0.9

        # Тот же файл ещё раз: содержимое не изменилось — команд нет.
        front.write_text('{"bright": 20, "ct": 3000}', encoding="utf-8")
        time.sleep(0.7)
        assert len(lamp.front_commands()) == 4

        # Битый JSON: движок жив, сессия не рвётся, старые значения остаются.
        front.write_text("{not json", encoding="utf-8")
        time.sleep(0.5)
        assert run.thread.is_alive()
        assert len(lamp.front_commands()) == 4

        front.write_text('{"bright": 70, "ct": 5000}', encoding="utf-8")
        assert run.wait_for(lambda: len(lamp.front_commands()) >= 6)
        assert [obj["params"] for _, obj in lamp.front_commands()[4:]] == [
            [70, "smooth", 200], [5000, "smooth", 200]]
    finally:
        run.stop()
        lamp.close()

    assert "error" not in run.result, run.result
    assert run.result.get("code") == 0


def test_front_values_are_applied_at_startup(engine_module, monkeypatch,
                                             tmp_path):
    engine = engine_module
    (tmp_path / "front.json").write_text(
        '{"bright": 35, "ct": 3500}', encoding="utf-8")
    lamp = LoopbackLamp(engine, monkeypatch)
    run = EngineRun(engine, monkeypatch, tmp_path, seconds=5.0)
    try:
        assert run.wait_for(lambda: len(lamp.front_commands()) >= 2)
        assert [obj["params"] for _, obj in lamp.front_commands()] == [
            [35, "smooth", 200], [3500, "smooth", 200]]
    finally:
        run.stop()
        lamp.close()

    assert "error" not in run.result, run.result
    assert run.result.get("code") == 0


def test_explicit_front_file_overrides_the_status_directory(
        engine_module, monkeypatch, tmp_path):
    engine = engine_module
    custom = tmp_path / "custom.json"
    lamp = LoopbackLamp(engine, monkeypatch)
    run = EngineRun(engine, monkeypatch, tmp_path, seconds=5.0,
                    front_file=custom)
    try:
        # Пока файла нет, дефолты из config.json не должны трогать лампу.
        time.sleep(0.8)
        assert lamp.front_commands() == []
        # значение рядом со status.json не должно читаться
        (tmp_path / "front.json").write_text(
            '{"bright": 10, "ct": 2800}', encoding="utf-8")
        time.sleep(0.6)
        assert len(lamp.front_commands()) == 0

        custom.write_text('{"bright": 45, "ct": 4300}', encoding="utf-8")
        assert run.wait_for(lambda: len(lamp.front_commands()) >= 2)
        assert [obj["params"] for _, obj in lamp.front_commands()] == [
            [45, "smooth", 200], [4300, "smooth", 200]]
    finally:
        run.stop()
        lamp.close()

    assert "error" not in run.result, run.result
    assert run.result.get("code") == 0


def test_read_front_handles_missing_broken_and_out_of_range(tmp_path):
    import ambilight

    assert ambilight.read_front(None) is None
    assert ambilight.read_front(tmp_path / "no.json") is None

    path = tmp_path / "front.json"
    path.write_text("{not json", encoding="utf-8")
    assert ambilight.read_front(path) is None

    path.write_text('{"bright": "ярко", "ct": 4000}', encoding="utf-8")
    assert ambilight.read_front(path) is None

    path.write_text('{"bright": 0, "ct": 100}', encoding="utf-8")
    assert ambilight.read_front(path) == (1, 2700, None)

    path.write_text('{"bright": 500, "ct": 9000}', encoding="utf-8")
    assert ambilight.read_front(path) == (100, 6500, None)

    path.write_text('{"bright": 61, "ct": 4100, "on": false}',
                    encoding="utf-8")
    assert ambilight.read_front(path) == (61, 4100, False)


class FakeSender:
    """Подмена ``_fire``: callable(method, params) -> bool."""

    def __init__(self):
        self.sent = []
        self.broken = False
        self.connections = 0

    def __call__(self, method, params):
        self.connections += 1          # каждое «отправлено» — новое соединение
        if self.broken:
            return False
        self.sent.append((method, params))
        return True


def test_front_light_waits_for_the_first_successful_read(tmp_path):
    import ambilight

    path = tmp_path / "front.json"
    sender = FakeSender()
    front = ambilight.FrontLight(path, 40, 3000, send=sender)

    assert front.tick(now=10.0) is None                 # файла ещё нет
    path.write_text('{"bright": 45, "ct": 3100}', encoding="utf-8")
    front.poll(now=10.1)
    assert front.tick(now=10.2) == "set_bright"
    assert sender.sent[0] == ("set_bright", [45, "smooth", 200])


def test_front_light_sends_at_most_one_command_per_second():
    import ambilight

    sender = FakeSender()
    front = ambilight.FrontLight(None, 40, 3000, send=sender)
    front.seen = True

    assert front.tick(now=10.0) == "set_bright"
    assert front.tick(now=10.50) is None          # рано для TCP-квоты
    assert front.tick(now=11.0) == "set_ct_abx"
    assert front.tick(now=11.5) is None           # то же самое — молчим
    assert sender.sent == [("set_bright", [40, "smooth", 200]),
                           ("set_ct_abx", [3000, "smooth", 200])]
    assert sender.connections == 2                # по соединению на команду


def test_a_later_value_replaces_a_pending_one(tmp_path):
    """Драг не копит очередь: уходит только последнее значение."""
    import ambilight

    path = tmp_path / "front.json"
    path.write_text('{"bright": 20, "ct": 3000}', encoding="utf-8")
    sender = FakeSender()
    front = ambilight.FrontLight(path, 40, 4000, send=sender)
    front.poll(now=10.0)

    assert front.tick(now=10.1) == "set_bright"   # 20
    path.write_text('{"bright": 21, "ct": 3000}', encoding="utf-8")
    front.poll(now=10.3)
    path.write_text('{"bright": 30, "ct": 3000}', encoding="utf-8")
    front.poll(now=10.6)
    assert front.tick(now=11.2) == "set_bright"   # не 21, а 30
    assert front.tick(now=12.3) == "set_ct_abx"
    assert sender.sent == [("set_bright", [20, "smooth", 200]),
                           ("set_bright", [30, "smooth", 200]),
                           ("set_ct_abx", [3000, "smooth", 200])]


def test_front_light_survives_a_failed_send():
    import ambilight

    sender = FakeSender()
    sender.broken = True
    front = ambilight.FrontLight(None, 40, 3000, send=sender)
    front.seen = True

    assert front.tick(now=10.0) is None            # ошибка не выходит
    sender.broken = False
    assert front.tick(now=11.0) == "set_bright"    # повтор после сбоя
    assert front.tick(now=12.0) == "set_ct_abx"
    assert sender.sent == [("set_bright", [40, "smooth", 200]),
                           ("set_ct_abx", [3000, "smooth", 200])]

class ScriptedLamp:
    """Loopback TCP-лампа: отвечает заготовками и умеет рвать соединение."""

    def __init__(self, *replies, close_after=None, ignore_first=(),
                 main_power="on", ignore_first_toggle=False):
        self.script = list(replies)
        self.close_after = close_after
        self.ignored = set(ignore_first)
        self.bright = 60
        self.ct = 4000
        self.main_power = main_power
        self.ignore_first_toggle = ignore_first_toggle
        self.connections = 0
        self.received = []
        self.stop_event = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _apply(self, obj):
        method = obj.get("method")
        params = obj.get("params") or []
        if method in self.ignored:
            self.ignored.remove(method)      # первый раз «приняла, но не меняет»
            return
        try:
            if method == "set_bright":
                self.bright = int(float(params[0]))
            elif method == "set_ct_abx":
                self.ct = int(float(params[0]))
            elif method == "toggle":
                if self.ignore_first_toggle:
                    self.ignore_first_toggle = False
                else:
                    self.main_power = ("off" if self.main_power == "on"
                                       else "on")
        except (IndexError, TypeError, ValueError):
            pass

    def _default_reply(self, obj):
        if obj.get("method") != "get_prop":
            return {"id": obj.get("id"), "result": ["ok"]}
        values = []
        for prop in obj.get("params") or []:
            if prop == "bright":
                values.append(str(self.bright))
            elif prop == "ct":
                values.append(str(self.ct))
            elif prop == "power":
                values.append("on")
            elif prop == "main_power":
                values.append(self.main_power)
            else:
                values.append("ok")
        return {"id": obj.get("id"), "result": values}

    def _accept_loop(self):
        while not self.stop_event.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections += 1
            threading.Thread(target=self._serve, args=(conn,),
                             daemon=True).start()

    def _serve(self, conn):
        conn.settimeout(1.0)
        buf = b""
        served = 0
        while not self.stop_event.is_set():
            try:
                chunk = conn.recv(4096)
            except (socket.timeout, OSError):
                break
            if not chunk:
                break
            buf += chunk
            while b"\r\n" in buf:
                line, buf = buf.split(b"\r\n", 1)
                try:
                    obj = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                self.received.append(obj)
                self._apply(obj)
                reply = (self.script.pop(0) if self.script
                         else self._default_reply(obj))
                if "id" not in reply and "method" not in reply:
                    reply["id"] = obj.get("id")
                try:
                    conn.sendall((json.dumps(reply) + "\r\n").encode())
                    if "method" in reply:
                        # уведомление props + отдельный ack, как у живой лампы
                        conn.sendall((json.dumps(
                            self._default_reply(obj)) + "\r\n").encode())
                except OSError:
                    break
                served += 1
                if self.close_after is not None and served >= self.close_after:
                    conn.close()
                    return
        try:
            conn.close()
        except OSError:
            pass

    def close(self):
        self.stop_event.set()
        try:
            self.sock.close()
        except OSError:
            pass


def _wait(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_front_tcp_reconnects_once_when_the_server_closes(tmp_path):
    import ambilight

    lamp = ScriptedLamp(close_after=2)
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.send("set_bright", [35, "smooth", 200]) is True
        assert _wait(lambda: lamp.connections == 1)
        time.sleep(0.15)             # сервер уже закрыл первое соединение

        assert client.send("set_ct_abx", [3200, "smooth", 200]) is True
        assert lamp.connections == 2  # ровно один реконнект
        assert [obj["method"] for obj in lamp.received] == [
            "set_bright", "get_prop", "set_ct_abx", "get_prop"]
    finally:
        client.close()
        lamp.close()


def test_front_tcp_reuses_one_connection(tmp_path):
    import ambilight

    lamp = ScriptedLamp()
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.send("set_bright", [35, "smooth", 200]) is True
        assert client.send("set_ct_abx", [3200, "smooth", 200]) is True
        assert lamp.connections == 1
    finally:
        client.close()
        lamp.close()


def test_error_reply_is_not_marked_as_applied(tmp_path):
    import ambilight

    lamp = ScriptedLamp({"error": {"code": -1, "message": "no"}})
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    path = tmp_path / "front.json"
    path.write_text('{"bright": 50, "ct": 3000}', encoding="utf-8")
    front = ambilight.FrontLight(path, 40, 4000, send=client.send)
    try:
        front.poll(now=10.0)
        assert front.tick(now=10.1) is None
        assert front.sent_bright is None       # ошибка не считается применением
        assert front.tick(now=11.2) == "set_bright"
        assert front.sent_bright == 50
        assert lamp.connections == 1           # соединение не пересоздавали
    finally:
        client.close()
        lamp.close()

def test_front_tcp_ignores_props_notifications(tmp_path):
    import ambilight

    lamp = ScriptedLamp({"method": "props", "params": {"bright": 35}})
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.send("set_bright", [35, "smooth", 200]) is True
        assert lamp.connections == 1
    finally:
        client.close()
        lamp.close()


def test_front_tcp_releases_the_socket_when_idle(tmp_path):
    import ambilight

    lamp = ScriptedLamp()
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port, idle_close=0.1)
    try:
        assert client.send("set_bright", [35, "smooth", 200]) is True
        time.sleep(0.15)
        client.idle()
        assert client.sock is None          # слот отпущен
        assert client.send("set_ct_abx", [3200, "smooth", 200]) is True
        assert lamp.connections == 2        # новое соединение после паузы
    finally:
        client.close()
        lamp.close()

def test_ct_change_is_confirmed_with_one_readback():
    import ambilight

    lamp = ScriptedLamp()
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.send("set_ct_abx", [5200, "smooth", 200]) is True
        assert [obj["method"] for obj in lamp.received] == [
            "set_ct_abx", "get_prop"]
        assert lamp.received[1]["params"] == ["ct"]
    finally:
        client.close()
        lamp.close()


def test_ignored_ct_is_resent_and_confirmed():
    import ambilight

    lamp = ScriptedLamp(ignore_first=("set_ct_abx",))
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.send("set_ct_abx", [5200, "smooth", 200]) is True
        assert [obj["method"] for obj in lamp.received] == [
            "set_ct_abx", "get_prop", "set_ct_abx", "get_prop"]
        assert lamp.ct == 5200
    finally:
        client.close()
        lamp.close()


def test_error_reply_is_not_resent():
    import ambilight

    lamp = ScriptedLamp({"error": {"code": -1, "message": "no"}})
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.send("set_ct_abx", [5200, "smooth", 200]) is False
        assert [obj["method"] for obj in lamp.received] == ["set_ct_abx"]
    finally:
        client.close()
        lamp.close()

def test_main_power_toggles_when_needed():
    import ambilight

    lamp = ScriptedLamp(main_power="off")
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.ensure_main_power(True) is True
        assert [obj["method"] for obj in lamp.received] == [
            "get_prop", "toggle", "get_prop"]
        assert lamp.received[0]["params"] == ["main_power"]
        assert lamp.main_power == "on"
    finally:
        client.close()
        lamp.close()


def test_main_power_already_on_sends_no_toggle():
    import ambilight

    lamp = ScriptedLamp(main_power="on")
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.ensure_main_power(True) is True
        assert [obj["method"] for obj in lamp.received] == ["get_prop"]
    finally:
        client.close()
        lamp.close()


def test_main_power_retries_toggle_once():
    import ambilight

    lamp = ScriptedLamp(main_power="off", ignore_first_toggle=True)
    client = ambilight.FrontTcp("127.0.0.1", port=lamp.port)
    try:
        assert client.ensure_main_power(True) is True
        methods = [obj["method"] for obj in lamp.received]
        assert methods == ["get_prop", "toggle", "get_prop",
                           "toggle", "get_prop"]
        assert lamp.main_power == "on"
    finally:
        client.close()
        lamp.close()
