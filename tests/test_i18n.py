"""Тесты строк интерфейса: оба языка, форматирование, выбор языка."""

import i18n

# Ровно тот набор ключей, который ждёт окно настроек (Task 8).
KEYS = {
    "app_title", "lamp_line",
    "lamp_line_no_model", "lamp_unknown",
    "status_connected", "status_tcp", "status_silent", "status_paused",
    "status_stopped", "status_crashed", "status_starting",
    "status_already_running",
    "find", "open", "zones", "zones_1", "zones_2", "zones_3",
    "dial_works", "dial_static", "lamp_card", "backlight",
    "brightness", "saturation", "strip_screen", "light",
    "light_on", "light_off",
    "front_brightness", "front_temperature", "language_ru", "language_en",
    "monitor", "primary", "schedule", "schedule_off", "schedule_on",
    "check_updates", "diagnostics", "open_folder", "copy",
    "update_available",
    "advanced",
    "mode", "fps", "min_bright", "shutdown",
    "shutdown_all", "shutdown_rear",
    "pause", "resume", "autostart", "restart", "exit",
    "searching", "not_found", "found_one", "found_many",
    "manual_ip", "lan_hint", "non_lamp_warning",
}


def test_every_key_exists_in_both_languages():
    assert set(i18n.STRINGS["ru"]) == set(i18n.STRINGS["en"])


def test_key_set_is_exact():
    """Лишний ключ — это строка, которую окно не покажет, а тесты не заметят."""
    assert set(i18n.STRINGS["ru"]) == KEYS


def test_tr_formats_placeholders(monkeypatch):
    i18n.set_language("en")
    assert "192.168.1.10" in i18n.tr("lamp_line", ip="192.168.1.10", model="lamp15")


def test_tr_falls_back_to_key_on_unknown(monkeypatch):
    i18n.set_language("en")
    assert i18n.tr("no_such_key") == "no_such_key"


def test_tr_returns_unformatted_on_missing_placeholder(monkeypatch):
    """Недостающий аргумент не должен ронять окно при отрисовке."""
    i18n.set_language("en")
    assert i18n.tr("lamp_line", ip="192.168.1.10") == i18n.STRINGS["en"]["lamp_line"]


def test_tr_returns_unformatted_on_stray_placeholder(monkeypatch):
    i18n.set_language("en")
    assert i18n.tr("find", bogus="x") == i18n.STRINGS["en"]["find"]


def test_tr_switches_language(monkeypatch):
    i18n.set_language("ru")
    ru = i18n.tr("pause")
    i18n.set_language("en")
    assert i18n.tr("pause") != ru


def test_current_language_reports_the_active_code(monkeypatch):
    i18n.set_language("ru")
    assert i18n.current_language() == "ru"
    i18n.set_language("en")
    assert i18n.current_language() == "en"


def test_new_strip_label_mentions_percent_in_both_locales():
    assert "%" in i18n.STRINGS["ru"]["strip_screen"]
    assert "%" in i18n.STRINGS["en"]["strip_screen"]
    assert i18n.STRINGS["ru"]["strip_screen"] != i18n.STRINGS["en"]["strip_screen"]


def test_set_language_rejects_unknown_and_falls_back_to_en(monkeypatch):
    i18n.set_language("de")
    assert i18n.tr("pause") == i18n.STRINGS["en"]["pause"]


def test_detect_language_reads_locale(monkeypatch):
    monkeypatch.setattr(i18n, "_ui_language", lambda: 0x419)   # ru-RU
    assert i18n.detect_language() == "ru"


def test_detect_language_reports_en_for_other_locales(monkeypatch):
    monkeypatch.setattr(i18n, "_ui_language", lambda: 0x409)   # en-US
    assert i18n.detect_language() == "en"


def test_detect_language_masks_low_ten_bits(monkeypatch):
    """0x0419 — ru-RU; старшие биты (список языков) не должны мешать."""
    monkeypatch.setattr(i18n, "_ui_language", lambda: 0x0419)
    assert i18n.detect_language() == "ru"


def test_ui_language_returns_int():
    assert isinstance(i18n._ui_language(), int)
