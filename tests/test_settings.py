"""Тесты модели настроек: значения из конфига, границы, подпись зон."""

import pytest

import paths
import settings


def test_defaults_match_default_config():
    """Умолчания модели — ровно конфиг по умолчанию, без дрейфа."""
    assert settings.Settings().to_dict() == paths.DEFAULT_CONFIG


def test_to_dict_has_exactly_config_keys():
    assert set(settings.Settings().to_dict()) == set(paths.DEFAULT_CONFIG)


def test_from_dict_keeps_zones_2_and_4():
    assert settings.Settings.from_dict({"zones": 2}).zones == 2
    assert settings.Settings.from_dict({"zones": 4}).zones == 4


def test_from_dict_coerces_hand_edited_numbers():
    s = settings.Settings.from_dict(
        {"zones": "3", "bright": "75", "top": "0.5", "fps": 24.0}
    )
    assert (s.zones, s.bright, s.top, s.fps) == (3, 75, 0.5, 24)


def test_from_dict_falls_back_on_bad_types():
    s = settings.Settings.from_dict(
        {
            "zones": None,
            "bright": "ярко",
            "top": {},
            "fps": [30],
            "saturation": float("inf"),
            "ip": 42,
            "autostart": "yes",
        }
    )
    assert s.zones == paths.DEFAULT_CONFIG["zones"]
    assert s.bright == paths.DEFAULT_CONFIG["bright"]
    assert s.top == paths.DEFAULT_CONFIG["top"]
    assert s.fps == paths.DEFAULT_CONFIG["fps"]
    assert s.saturation == paths.DEFAULT_CONFIG["saturation"]
    assert s.ip == paths.DEFAULT_CONFIG["ip"]
    assert s.autostart == paths.DEFAULT_CONFIG["autostart"]


@pytest.mark.parametrize("bad", [None, "x", {}, [], object()])
def test_from_dict_never_raises_on_numeric_junk(bad):
    s = settings.Settings.from_dict(
        {
            "zones": bad,
            "bright": bad,
            "top": bad,
            "fps": bad,
            "saturation": bad,
            "min_bright": bad,
            "smooth_ms": bad,
        }
    )
    assert s.to_dict() == paths.DEFAULT_CONFIG


def test_from_dict_ignores_unknown_keys_and_non_dict():
    assert settings.Settings.from_dict({"junk": 1}).to_dict() == paths.DEFAULT_CONFIG
    assert settings.Settings.from_dict(None).to_dict() == paths.DEFAULT_CONFIG


def test_clamp_bounds_values():
    s = settings.Settings.from_dict({"zones": 9, "bright": 200, "top": 2.0}).clamp()
    assert (s.zones, s.bright, s.top) == (4, 100, 1.0)


def test_clamp_bounds_both_ends_of_every_number():
    low = settings.Settings(
        zones=0,
        bright=-5,
        saturation=0.1,
        top=0.0,
        fps=1,
        min_bright=-1,
        smooth_ms=0,
    ).clamp()
    assert (
        low.zones,
        low.bright,
        low.saturation,
        low.top,
        low.fps,
        low.min_bright,
        low.smooth_ms,
    ) == (1, 0, 1.0, 0.05, 5, 0, 20)

    high = settings.Settings(
        zones=5,
        bright=101,
        saturation=9.0,
        top=1.5,
        fps=61,
        min_bright=51,
        smooth_ms=1001,
    ).clamp()
    assert (
        high.zones,
        high.bright,
        high.saturation,
        high.top,
        high.fps,
        high.min_bright,
        high.smooth_ms,
    ) == (4, 100, 2.5, 1.0, 60, 50, 1000)


def test_clamp_keeps_zones_2_and_4():
    """Запрет округления: импортированные 2/4 проходят clamp как есть."""
    assert settings.Settings.from_dict({"zones": 2}).clamp().zones == 2
    assert settings.Settings.from_dict({"zones": 4}).clamp().zones == 4


def test_front_light_defaults_and_roundtrip():
    s = settings.Settings()
    assert (s.front_bright, s.front_ct) == (60, 4000)
    assert s.to_dict()["front_bright"] == paths.DEFAULT_CONFIG["front_bright"]
    assert s.to_dict()["front_ct"] == paths.DEFAULT_CONFIG["front_ct"]

    loaded = settings.Settings.from_dict({"front_bright": "35", "front_ct": 5200.0})
    assert (loaded.front_bright, loaded.front_ct) == (35, 5200)
    assert loaded.to_dict()["front_bright"] == 35


def test_front_light_clamp_bounds():
    low = settings.Settings.from_dict(
        {"front_bright": 0, "front_ct": 0}).clamp()
    assert (low.front_bright, low.front_ct) == (1, 2700)

    high = settings.Settings.from_dict(
        {"front_bright": 500, "front_ct": 9000}).clamp()
    assert (high.front_bright, high.front_ct) == (100, 6500)


def test_front_light_bad_types_fall_back_to_defaults():
    s = settings.Settings.from_dict(
        {"front_bright": "ярко", "front_ct": None})
    assert (s.front_bright, s.front_ct) == (60, 4000)


def test_clamp_validates_mode_and_shutdown():
    s = settings.Settings(mode="weird", shutdown="front").clamp()
    assert (s.mode, s.shutdown) == ("top", "rear")
    assert settings.Settings(mode="average", shutdown="all").clamp().mode == "average"
    assert settings.Settings(mode="edge", shutdown="all").clamp().shutdown == "all"


def test_clamp_returns_new_object_and_leaves_original_alone():
    s = settings.Settings(zones=9, bright=200)
    clamped = s.clamp()
    assert clamped is not s
    assert (s.zones, s.bright) == (9, 200)


def test_zones_label_returns_dial_warning_key():
    assert settings.Settings(zones=1).zones_label() == "dial_works"
    assert settings.Settings(zones=2).zones_label() == "dial_static"
    assert settings.Settings(zones=3).zones_label() == "dial_static"
    assert settings.Settings(zones=4).zones_label() == "dial_static"


def test_roundtrip_keeps_unknown_keys_out():
    d = settings.Settings.from_dict({"ip": "1.2.3.4", "junk": 1}).to_dict()
    assert d["ip"] == "1.2.3.4" and "junk" not in d

def test_front_on_default_and_roundtrip():
    assert settings.Settings().front_on is True
    assert settings.Settings.from_dict({"front_on": False}).front_on is False
    assert settings.Settings.from_dict({"front_on": 0}).front_on is False
    assert settings.Settings.from_dict({"front_on": "yes"}).front_on is True
    assert settings.Settings(front_on=False).to_dict()["front_on"] is False

def test_fps_idle_and_monitor_defaults_and_clamps():
    s = settings.Settings()
    assert (s.fps_idle, s.monitor) == (10, 1)

    low = settings.Settings(fps_idle=1, monitor=0).clamp()
    assert (low.fps_idle, low.monitor) == (2, 1)

    high = settings.Settings(fps_idle=99, monitor=99).clamp()
    assert (high.fps_idle, high.monitor) == (30, 8)

    parsed = settings.Settings.from_dict({"fps_idle": "12", "monitor": "3"})
    assert (parsed.fps_idle, parsed.monitor) == (12, 3)

def test_schedule_and_update_keys_roundtrip():
    s = settings.Settings.from_dict({
        "schedule_on": "07:00", "schedule_off": "23:30",
        "check_updates": False,
    })
    assert (s.schedule_on, s.schedule_off) == ("07:00", "23:30")
    assert s.check_updates is False
    assert s.to_dict()["schedule_off"] == "23:30"
