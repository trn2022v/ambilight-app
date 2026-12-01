import json
import os
import time
from pathlib import Path

import pytest

import paths


def test_config_path_uses_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert paths.app_config_path() == tmp_path / "Ambilight" / "config.json"


def test_load_config_returns_defaults_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    cfg = paths.load_config()
    assert cfg["shutdown"] == "rear"
    assert cfg["zones"] == 3
    assert cfg["fps"] == 30


def test_save_then_load_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    paths.save_config({"ip": "192.168.1.10", "zones": 2})
    assert paths.load_config()["zones"] == 2


def test_import_legacy_takes_first_existing(tmp_path):
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    b.write_text('{"fps": 15, "zones": 4}', encoding="utf-8")
    assert paths.import_legacy([a, b])["zones"] == 4


def test_load_config_ignores_broken_json(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    cfg_path = paths.app_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text("{not json", encoding="utf-8")
    assert paths.load_config() == paths.DEFAULT_CONFIG


def test_save_config_creates_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    paths.save_config({"zones": 1})
    assert paths.app_config_path().is_file()


def test_import_legacy_skips_broken_file(tmp_path):
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    a.write_text("{not json", encoding="utf-8")
    b.write_text('{"zones": 4}', encoding="utf-8")
    assert paths.import_legacy([a, b])["zones"] == 4


def test_import_legacy_returns_none_when_nothing_exists(tmp_path):
    assert paths.import_legacy([tmp_path / "a.json"]) is None


def test_failed_save_keeps_previous_config(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    paths.save_config({"ip": "192.168.1.10", "zones": 2})

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(paths.os, "replace", boom)
    with pytest.raises(OSError):
        paths.save_config({"ip": "10.0.0.1", "zones": 4})

    cfg = paths.load_config()
    assert cfg["ip"] == "192.168.1.10"
    assert cfg["zones"] == 2
    assert [p.name for p in paths.app_config_path().parent.iterdir()] == ["config.json"]


def test_local_dir_uses_localappdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert paths.local_dir() == tmp_path / "Ambilight"


def test_front_file_path_lives_next_to_status(tmp_path):
    assert paths.front_file_path(tmp_path / "status.json") == tmp_path / "front.json"
    assert paths.front_file_path("status.json") == Path("front.json")


def test_save_front_writes_atomic_json(tmp_path):
    target = tmp_path / "sub" / "front.json"
    paths.save_front(target, 42, 4100)
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "bright": 42, "ct": 4100}
    assert not list(target.parent.glob(".*.tmp"))

def test_save_front_sweeps_only_stale_temps(tmp_path):
    target = tmp_path / "front.json"
    stale = tmp_path / ".front.json.old.tmp"
    fresh = tmp_path / ".front.json.active.tmp"
    stale.write_text("x", encoding="utf-8")
    fresh.write_text("x", encoding="utf-8")
    old = time.time() - 120
    os.utime(stale, (old, old))

    paths.save_front(target, 50, 4000)

    assert not stale.exists()            # брошенный больше минуты — убран
    assert fresh.exists()                # свежий не трогаем
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "bright": 50, "ct": 4000}

def test_save_front_can_persist_power(tmp_path):
    target = tmp_path / "front.json"
    paths.save_front(target, 42, 4100, on=False)
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "bright": 42, "ct": 4100, "on": False}
