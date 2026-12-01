"""Строки интерфейса на русском и английском.

Каждая видимая надпись окна берётся отсюда через :func:`tr`. Язык выбирается
один раз при старте (:func:`detect_language` → :func:`set_language`) и дальше
меняется только явно. Неизвестный ключ возвращается как есть, а неудачное
форматирование не роняет отрисовку — окно важнее текста.
"""

from __future__ import annotations

_LANGUAGE_NAMES = ("ru", "en")

# Низкие 10 бит языка интерфейса Windows: 0x19 — русский (0x0419 ru-RU).
_LANG_RUSSIAN = 0x19
_LANG_MASK = 0x3FF

STRINGS: dict[str, dict[str, str]] = {
    "ru": {
        "app_title": "Ambilight for Yeelight",
        "lamp_line": "Лампа: {ip} · {model}",
        "lamp_line_no_model": "Лампа: {ip}",
        "lamp_unknown": "Лампа: не выбрана",
        "status_connected": "Подключено по UDP",
        "status_tcp": "TCP-резерв, 1 кадр в 1.5 с",
        "status_silent": "Лампа не отвечает",
        "status_paused": "Пауза",
        "status_stopped": "Остановлено",
        "status_crashed": "Движок упал",
        "status_starting": "Запускается…",
        "status_already_running": "Движок уже работает в другом окне",
        "find": "Найти лампу",
        "open": "Открыть",
        "lamp_card": "Лампа",
        "backlight": "Подсветка",
        "zones": "Зоны:",
        "zones_1": "1 зона",
        "zones_2": "2 зоны",
        "zones_3": "3 зоны",
        "dial_works": "Крутилка работает",
        "dial_static": "Крутилка работает только на статичном экране",
        "brightness": "Яркость",
        "saturation": "Насыщенность",
        "strip_screen": "Полоса экрана, %",
        "light": "Свет",
        "light_on": "Свет включён",
        "light_off": "Свет выключен",
        "front_brightness": "Яркость",
        "front_temperature": "Температура",
        "language_ru": "РУ",
        "language_en": "EN",
        "monitor": "Монитор",
        "primary": "основной",
        "schedule": "Расписание",
        "schedule_off": "Выключать",
        "schedule_on": "Включать",
        "check_updates": "Проверять обновления",
        "diagnostics": "Диагностика",
        "open_folder": "Открыть папку",
        "copy": "Скопировать",
        "update_available": "Доступна версия {version} →",
        "advanced": "Дополнительно",
        "mode": "режим:",
        "fps": "fps:",
        "min_bright": "мин. яркость:",
        "shutdown": "при выключении:",
        "shutdown_all": "вся подсветка",
        "shutdown_rear": "только задняя",
        "pause": "Пауза",
        "resume": "Продолжить",
        "autostart": "Автозапуск при входе",
        "restart": "Перезапустить",
        "exit": "Выход",
        "searching": "Ищу лампы в сети…",
        "not_found": "Лампа не найдена.",
        "found_one": "Найдена одна лампа",
        "found_many": "Найдено несколько ламп",
        "manual_ip": "IP вручную:",
        "lan_hint": (
            "Лампа и компьютер должны быть в одной сети, "
            "а в приложении Yeelight включён LAN Control."
        ),
        "non_lamp_warning": (
            "Прошивка этой модели не проверялась — работать может не всё."
        ),
    },
    "en": {
        "app_title": "Ambilight for Yeelight",
        "lamp_line": "Lamp: {ip} · {model}",
        "lamp_line_no_model": "Lamp: {ip}",
        "lamp_unknown": "Lamp: not selected",
        "status_connected": "Connected over UDP",
        "status_tcp": "TCP fallback, 1 frame per 1.5 s",
        "status_silent": "Lamp not responding",
        "status_paused": "Paused",
        "status_stopped": "Stopped",
        "status_crashed": "Engine crashed",
        "status_starting": "Starting…",
        "status_already_running": "The engine is already running in another window",
        "find": "Find lamp",
        "open": "Open",
        "lamp_card": "Lamp",
        "backlight": "Backlight",
        "zones": "Zones:",
        "zones_1": "1 zone",
        "zones_2": "2 zones",
        "zones_3": "3 zones",
        "dial_works": "The dial works",
        "dial_static": "The dial works on static screens only",
        "brightness": "Brightness",
        "saturation": "Saturation",
        "strip_screen": "Screen strip, %",
        "light": "Light",
        "light_on": "Light on",
        "light_off": "Light off",
        "front_brightness": "Brightness",
        "front_temperature": "Temperature",
        "language_ru": "РУ",
        "language_en": "EN",
        "monitor": "Monitor",
        "primary": "primary",
        "schedule": "Schedule",
        "schedule_off": "Turn off",
        "schedule_on": "Turn on",
        "check_updates": "Check for updates",
        "diagnostics": "Diagnostics",
        "open_folder": "Open folder",
        "copy": "Copy",
        "update_available": "Version {version} is available →",
        "advanced": "Advanced",
        "mode": "mode:",
        "fps": "fps:",
        "min_bright": "min brightness:",
        "shutdown": "on shutdown:",
        "shutdown_all": "all lights",
        "shutdown_rear": "rear only",
        "pause": "Pause",
        "resume": "Resume",
        "autostart": "Start with Windows",
        "restart": "Restart",
        "exit": "Exit",
        "searching": "Searching for lamps…",
        "not_found": "No lamp found.",
        "found_one": "One lamp found",
        "found_many": "Several lamps found",
        "manual_ip": "IP address:",
        "lan_hint": (
            "The lamp and this PC must be on the same network, "
            "with LAN Control enabled in the Yeelight app."
        ),
        "non_lamp_warning": (
            "This model's firmware is untested — some things may not work."
        ),
    },
}

_language = "en"


def _ui_language() -> int:
    """Идентификатор языка интерфейса Windows; ``0``, если спросить не вышло.

    ``ctypes.windll`` есть только на Windows, поэтому вне её (CI, тесты)
    отдаём ``0`` — :func:`detect_language` превратит это в ``"en"``.
    """
    try:
        import ctypes

        return int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
    except Exception:
        return 0


def detect_language() -> str:
    """Язык системы: ``"ru"`` для русской Windows, иначе ``"en"``."""
    return "ru" if (_ui_language() & _LANG_MASK) == _LANG_RUSSIAN else "en"


def set_language(code: str) -> None:
    """Задать язык интерфейса; всё, кроме ``"ru"``, — английский."""
    global _language
    _language = code if code in _LANGUAGE_NAMES else "en"


def current_language() -> str:
    """Текущий код языка — для переключателя РУ | EN в окне."""
    return _language


def tr(key: str, **kw) -> str:
    """Строка ``key`` на текущем языке, с подстановкой ``kw``.

    Неизвестный ключ возвращается сам собой; если для шаблона не хватает
    аргументов, возвращается шаблон без подстановки. Исключений нет.
    """
    text = STRINGS.get(_language, {}).get(key)
    if text is None:
        return key
    try:
        return text.format(**kw)
    except (KeyError, IndexError, ValueError):
        return text
