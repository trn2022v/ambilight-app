"""Поиск ламп Yeelight в локальной сети.

Лампа отвечает на TCP 55443 строкой JSON: ``{"id":1,"result":["on","lamp15"]}``.
Опрашиваем все 254 адреса подсети параллельно и оставляем только те, где
модель начинается с ``lamp``. SSDP на этой прошивке не отвечает, поэтому
сканирование — единственный способ.
"""

from __future__ import annotations

import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

TCP_PORT = 55443

# Ответ на get_prop: позиционный result — [power, model].
_PROP_NAMES = ("power", "model")
_QUERY = b'{"id":1,"method":"get_prop","params":["power","model"]}\r\n'


@dataclass(frozen=True)
class Lamp:
    """Найденная лампа."""

    ip: str
    model: str
    power: str


def parse_reply(raw: bytes) -> dict:
    """Разобрать ответ ``get_prop`` в ``{"power": ..., "model": ...}``.

    Всё, что не JSON-объект с полем ``result`` (HTTP-заголовок, обрезанный
    ответ, чужая служба), даёт пустой словарь.
    """
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = data.get("result")
    if not isinstance(result, list):
        return {}
    return {name: result[i] for i, name in enumerate(_PROP_NAMES) if i < len(result)}


def probe(ip: str, timeout: float = 0.35) -> Lamp | None:
    """Спросить лампу по адресу ``ip``; ``None``, если там не лампа.

    Сокет закрывается на любом пути, наружу не выходит ни одно исключение:
    недоступный адрес, таймаут и мусор в ответе — это просто ``None``.
    """
    sock = None
    raw = b""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((ip, TCP_PORT))
        sock.sendall(_QUERY)
        buf = b""
        deadline = time.monotonic() + timeout
        while b"\r\n" not in buf and len(buf) < 4096:
            # Общий дедлайн, а не таймаут на каждый recv: иначе медленная
            # или молчащая служба держит поток в разы дольше timeout.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            chunk = sock.recv(1024)
            if not chunk:
                break
            buf += chunk
        raw = buf
    except OSError:
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    info = parse_reply(raw)
    model = info.get("model")
    # Чужой ответ может прислать число вместо строки: это не лампа, и код
    # не должен падать на нестроковом поле.
    if not isinstance(model, str) or not model.startswith("lamp"):
        return None
    power = info.get("power")
    return Lamp(ip, model, power if isinstance(power, str) else "")


def find_lamps(
    prefix: str,
    *,
    timeout: float = 0.35,
    workers: int = 96,
    probe=None,
) -> list[Lamp]:
    """Просканировать ``prefix.1`` … ``prefix.254`` и вернуть лампы.

    Порядок результатов — по возрастанию последнего октета. Сбой одного
    адреса не мешает остальным.
    """
    if probe is None:
        probe = globals()["probe"]
    prefix = prefix.strip().rstrip(".")
    if not prefix:
        return []
    hosts = [f"{prefix}.{i}" for i in range(1, 255)]

    def one(ip: str) -> Lamp | None:
        try:
            lamp = probe(ip, timeout=timeout)
            if isinstance(lamp, Lamp) and lamp.model.startswith("lamp"):
                return lamp
        except OSError:
            pass                    # недоступный адрес — не повод для скан
        return None

    lamps: list[Lamp] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for lamp in pool.map(one, hosts):
            if lamp is not None:
                lamps.append(lamp)
    return lamps


def local_prefix() -> str:
    """Первые три октета адреса этой машины в локальной сети.

    Адрес узнаётся у ядра: UDP-сокет «подключается» к лампе, пакеты при этом
    не отправляются, а ``getsockname`` показывает, с какого адреса пойдёт
    трафик. Нет маршрута — пустая строка.
    """
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("192.168.1.10", TCP_PORT))
        ip = sock.getsockname()[0]
    except OSError:
        return ""
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    if ip in ("", "0.0.0.0") or ip.count(".") != 3:
        return ""
    return ip.rsplit(".", 1)[0]
