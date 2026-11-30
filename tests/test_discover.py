"""Тесты поиска лампы в локальной сети."""

import discover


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
