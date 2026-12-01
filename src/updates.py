"""Проверка обновлений GitHub: чистая логика + один HTTP-запрос."""

from __future__ import annotations

import json
import urllib.request

RELEASES_URL = ("https://api.github.com/repos/trn2022v/"
                "ambilight-app/releases/latest")


def parse_version(value: object) -> tuple[int, ...] | None:
    """``v1.2.3`` / ``1.2.3`` → ``(1, 2, 3)``; мусор и ``dev`` → ``None``."""
    if not isinstance(value, str):
        return None
    text = value.strip().lstrip("vV")
    if not text or text.lower() == "dev":
        return None
    parts = text.split(".")
    try:
        numbers = tuple(int(part) for part in parts)
    except ValueError:
        return None
    return numbers if numbers else None


def is_newer(latest: str | None, current: str | None) -> bool:
    """Верно ли, что ``latest`` новее ``current`` (``dev`` не сравниваем)."""
    new = parse_version(latest)
    old = parse_version(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


def fetch_latest(timeout: float = 5.0, url: str = RELEASES_URL) -> str | None:
    """``tag_name`` последнего релиза; любой сбой — ``None``, без исключений."""
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "Ambilight-update-check"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
    except Exception:
        return None
    tag = data.get("tag_name") if isinstance(data, dict) else None
    return tag if isinstance(tag, str) else None
