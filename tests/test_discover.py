"""Тесты поиска лампы в локальной сети."""

import socketserver
import threading

import pytest

import discover


class _ReplyHandler(socketserver.BaseRequestHandler):
    """Отвечает заданными байтами на любой запрос (одно подключение)."""

    reply = b""

    def handle(self):
        self.request.recv(1024)
        self.request.sendall(self.reply)


def _serve(reply: bytes):
    """Поднять одноразовый TCP-сервер на 127.0.0.1 и вернуть сокет и поток."""
    handler = type("Reply", (_ReplyHandler,), {"reply": reply})
    server = socketserver.TCPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    return server, thread


def _probe_against(monkeypatch, reply: bytes, timeout: float = 1.0):
    server, thread = _serve(reply)
    monkeypatch.setattr(discover, "TCP_PORT", server.server_address[1])
    try:
        return discover.probe("127.0.0.1", timeout=timeout)
    finally:
        thread.join(timeout=2.0)
        server.server_close()


def test_parse_reply_reads_positional_result():
    raw = b'{"id":1,"result":["on","lamp15"]}\r\n'
    assert discover.parse_reply(raw) == {"power": "on", "model": "lamp15"}


def test_parse_reply_returns_empty_on_garbage():
    assert discover.parse_reply(b"HTTP/1.1 200 OK") == {}


def test_find_lamps_filters_non_lamp_models(monkeypatch):
    fake = {"192.168.1.10": discover.Lamp("192.168.1.10", "lamp15", "on"),
            "192.168.1.11": discover.Lamp("192.168.1.11", "desk-lamp", "on")}
    monkeypatch.setattr(discover, "probe", lambda ip, timeout=0.35: fake.get(ip))
    assert [l.ip for l in discover.find_lamps("192.168.1")] == ["192.168.1.10"]


def test_find_lamps_scans_254_addresses(monkeypatch):
    seen = []
    monkeypatch.setattr(discover, "probe", lambda ip, timeout=0.35: seen.append(ip))
    discover.find_lamps("10.0.0")
    assert len(seen) == 254 and seen[0] == "10.0.0.1" and seen[-1] == "10.0.0.254"


def test_probe_returns_none_on_non_string_model(monkeypatch):
    """Хост на 55443 ответил числом вместо модели — это не лампа, а не крах."""
    assert _probe_against(monkeypatch, b'{"id":1,"result":["on",15]}\r\n') is None


def test_probe_coerces_non_string_power(monkeypatch):
    lamp = _probe_against(monkeypatch, b'{"id":1,"result":[15,"lamp15"]}\r\n')
    assert lamp == discover.Lamp("127.0.0.1", "lamp15", "")


def test_find_lamps_survives_probe_returning_non_lamp(monkeypatch):
    """Подменённый probe вернул не Lamp — скан не падает и ничего не находит."""
    monkeypatch.setattr(discover, "probe", lambda ip, timeout=0.35: "not a lamp")
    assert discover.find_lamps("10.0.2", workers=8) == []


class _SlowSocket:
    """Отдаёт данные, сдвигая подменённое время; перевода строки не будет."""

    def __init__(self, clock):
        self.clock = clock
        self.calls = 0

    def settimeout(self, _timeout):
        pass

    def connect(self, _address):
        pass

    def sendall(self, _data):
        pass

    def recv(self, _size):
        self.calls += 1
        self.clock["now"] += 0.1
        return b"x"

    def close(self):
        pass


def test_probe_read_loop_is_bounded_by_a_total_deadline(monkeypatch):
    """Медленная служба не растягивает timeout на каждый recv."""
    clock = {"now": 0.0}
    fake = _SlowSocket(clock)
    monkeypatch.setattr(discover.socket, "socket", lambda *a, **k: fake)
    monkeypatch.setattr(discover.time, "monotonic", lambda: clock["now"])

    assert discover.probe("127.0.0.1", timeout=0.35) is None
    # Без общего дедлайна цикл читал бы до 4096 байт.
    assert fake.calls <= 5


def test_find_lamps_swallows_network_errors_only():
    def unreachable(_ip, timeout=0.35):
        raise OSError("unreachable")

    assert discover.find_lamps("10.9.0", workers=4, probe=unreachable) == []

    def bug(_ip, timeout=0.35):
        raise ValueError("not a network error")

    with pytest.raises(ValueError):
        discover.find_lamps("10.9.0", workers=4, probe=bug)
