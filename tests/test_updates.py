# -*- coding: utf-8 -*-
"""Сравнение версий и безопасная проверка обновлений."""
import io
import json

import updates


def test_version_comparison_is_numeric():
    assert updates.is_newer("1.10.0", "1.9.9")
    assert not updates.is_newer("1.9.9", "1.10.0")
    assert not updates.is_newer("1.2.1", "1.2.1")
    assert updates.is_newer("1.2.2", "1.2.1")


def test_v_prefix_is_ignored():
    assert updates.is_newer("v1.3.0", "1.2.1")
    assert updates.is_newer("1.3.0", "v1.2.1")
    assert updates.parse_version("v1.2.3") == (1, 2, 3)


def test_dev_is_never_compared():
    assert not updates.is_newer("v1.3.0", "dev")
    assert not updates.is_newer("dev", "1.2.1")
    assert updates.parse_version("dev") is None


def test_failed_fetch_returns_none(monkeypatch):
    def boom(*_args, **_kwargs):
        raise OSError("offline")

    monkeypatch.setattr(updates.urllib.request, "urlopen", boom)
    assert updates.fetch_latest(timeout=0.1) is None


def test_fetch_returns_tag_name(monkeypatch):
    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

    payload = json.dumps({"tag_name": "v1.3.0"}).encode()
    monkeypatch.setattr(updates.urllib.request, "urlopen",
                        lambda *_args, **_kwargs: Response(payload))
    assert updates.fetch_latest(timeout=0.1) == "v1.3.0"
