"""Окно настроек Ambilight, значок в трее и единая точка входа.

Один файл — два режима: ``--engine`` уходит в :func:`ambilight.main` (это
дочерний движок), без него стартует окно. В собранном ``.exe`` оба режима
живут в одном файле, поэтому супервизор запускает тот же exe с ``--engine``.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import socket
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import ttk

import autostart
import discover
import i18n
import migrate
import mss
import paths
import schedule
import single
import updates
from hotkey import Hotkey
from settings import Settings
from supervisor import Supervisor

try:
    from _version import VERSION as APP_VERSION
except ImportError:
    APP_VERSION = "dev"


def version_text() -> str:
    """``dev`` без префикса; собранная версия — ``v1.2.1``."""
    return version_display(APP_VERSION)


def version_display(value: object) -> str:
    version = str(value).strip().lstrip("vV")
    return "dev" if not version or version == "dev" else "v" + version


def monitor_choices(monitors: list[dict]) -> dict[str, int]:
    """Подписи для комбобокса мониторов; 1 — основной."""
    result: dict[str, int] = {}
    for index, monitor in enumerate(monitors, 1):
        width = monitor.get("width", "?")
        height = monitor.get("height", "?")
        label = f"{index} — {width}×{height}"
        if index == 1:
            label += f" ({i18n.tr('primary')})"
        result[label] = index
    return result


def diagnostics_text(app_version: str, config_path, log_path,
                     status: dict | None) -> str:
    """Текст модального окна диагностики — без Tk, чтобы тестировать."""
    lines = [
        f"Ambilight {version_display(app_version)}",
        f"Config: {config_path}",
        f"Log: {log_path}",
        "",
        "status.json:",
        json.dumps(status or {}, ensure_ascii=False, indent=2,
                   sort_keys=True),
    ]
    return "\n".join(lines)

STATUS_INTERVAL_MS = 2000
DISCOVER_DELAY_MS = 1500
DISCOVER_POLL_MS = 200
ACTION_POLL_MS = 200
RESTART_DELAY_MS = 400
SAVE_DELAY_MS = 300
FRONT_WRITE_DELAY_MS = 80
FRONT_RETRY_DELAY_MS = 30
REDISCOVER_AFTER = 30.0
WINDOW_WIDTH = 460
WINDOW_HEIGHT = 540
ADVANCED_HEIGHT = 64
WORKAREA_FRACTION = 0.9
ZONE_WRAP = WINDOW_WIDTH - 96
ICON_PATH = Path(__file__).resolve().parent.parent / "assets" / "icon.ico"

FONT_FAMILY = "Segoe UI"

# Вся палитра окна — в одном месте: карточки, текст, акцент.
PALETTE = {
    "bg": "#101216",
    "card": "#1b1f26",
    "border": "#2a303b",
    "text": "#e8ecf3",
    "muted": "#98a2b3",
    "accent": "#ffb020",
    "accent_dim": "#3b3120",
    "control": "#232833",
    "track": "#3c4554",
    "soft": "#c6ced9",
}


def _font(size: int = 9, bold: bool = False):
    return (FONT_FAMILY, size, "bold" if bold else "normal")


def _rounded_points(x1, y1, x2, y2, radius):
    """Точки скруглённого прямоугольника для ``create_polygon(smooth=True)``."""
    r = max(0, min(radius, (x2 - x1) // 2, (y2 - y1) // 2))
    return [
        x1 + r, y1, x2 - r, y1, x2, y1,
        x2, y1 + r, x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2, x1, y2,
        x1, y2 - r, x1, y1 + r, x1, y1,
    ]


class Card(tk.Canvas):
    """Карточка со скруглением: фон рисуется на Canvas, виджеты — в Frame.

    Содержимое живёт в обычном ``tk.Frame`` (``body``), вложенном в Canvas:
    так карточка выглядит скруглённой, а раскладка остаётся обычной сеткой.
    """

    def __init__(self, parent, palette=PALETTE, radius=14, pad=8):
        super().__init__(parent, bg=palette["bg"], highlightthickness=0, bd=0,
                         width=1, height=1)
        self._palette = palette
        self._radius = radius
        self._pad = pad
        self.body = tk.Frame(self, bg=palette["card"])
        self._window = self.create_window(pad, pad, anchor="nw",
                                          window=self.body)
        self.body.bind("<Configure>", self._body_changed)
        self.bind("<Configure>", self._canvas_changed)
        self.bind("<Map>", lambda _event: self.sync())
        self.after_idle(self.sync)

    def sync(self) -> None:
        """Подогнать Canvas под содержимое (первый расчёт — после раскладки)."""
        try:
            self.body.update_idletasks()
            width = self.body.winfo_reqwidth() + 2 * self._pad
            height = self.body.winfo_reqheight() + 2 * self._pad
            if int(self.cget("width")) != width:
                self.configure(width=width)
            if int(self.cget("height")) != height:
                self.configure(height=height)
            self.itemconfigure(self._window,
                               width=max(1, self.winfo_width() - 2 * self._pad))
            self._draw()
        except tk.TclError:
            pass

    def _body_changed(self, _event=None) -> None:
        width = self.body.winfo_reqwidth() + 2 * self._pad
        height = self.body.winfo_reqheight() + 2 * self._pad
        try:
            if int(self.cget("width")) != width:
                self.configure(width=width)
            if int(self.cget("height")) != height:
                self.configure(height=height)
        except tk.TclError:
            pass

    def _canvas_changed(self, event) -> None:
        try:
            self.itemconfigure(self._window,
                               width=max(1, event.width - 2 * self._pad))
            self.coords(self._window, self._pad, self._pad)
        except tk.TclError:
            pass
        self._draw()

    def _draw(self) -> None:
        try:
            width = self.winfo_width()
            height = self.winfo_height()
        except tk.TclError:
            return
        if width <= 1 or height <= 1:
            return
        self.delete("card")
        self.create_polygon(
            _rounded_points(1, 1, width - 1, height - 1, self._radius),
            smooth=True, splinesteps=24,
            fill=self._palette["card"], outline=self._palette["border"],
            width=1, tags="card")
        self.tag_lower("card")

# Состояния, после которых сохранённый IP может быть протухшим: через
# REDISCOVER_AFTER секунд окно предлагает найти лампу заново.
BAD_IP_STATES = {"lamp_silent", "silent", "crashed"}

# Сырой get_prop без фильтра модели — для ручного ввода IP.
_QUERY = b'{"id":1,"method":"get_prop","params":["power","model"]}\r\n'


# Состояния движка из status.json. Неизвестное состояние показывается как
# есть: новая прошивка не должна ронять окно.
STATUS_KEYS = {
    "connected": "status_connected",
    "tcp": "status_tcp",
    "tcp_fallback": "status_tcp",
    "silent": "status_silent",
    "lamp_silent": "status_silent",
    "paused": "status_paused",
    "stopped": "status_stopped",
    "crashed": "status_crashed",
    "starting": "status_starting",
    "already_running": "status_already_running",
}


def _engine_command() -> list[str]:
    """Как запустить движок из этого же файла.

    В собранном exe — сам exe, в исходниках — ``python src/app.py``; в обоих
    случаях ``app.main`` увидит ``--engine`` и передаст управление движку.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, os.path.abspath(__file__)]


def _load_settings(path: Path) -> Settings:
    """Настройки из ``path``; битый или отсутствующий файл — умолчания."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = None
    return Settings.from_dict(data)


def _lamp_line(ip: str, model: str) -> str:
    """Строка «Лампа: …» без висячего разделителя при неизвестной модели.

    Мигрированный конфиг не содержит ``device_model``; писать ``Лампа: IP ·
    —`` нельзя. Без IP — отдельный понятный текст, а не «· —».
    """
    ip = (ip or "").strip()
    model = (model or "").strip()
    if not ip:
        return i18n.tr("lamp_unknown")
    if model:
        return i18n.tr("lamp_line", ip=ip, model=model)
    return i18n.tr("lamp_line_no_model", ip=ip)


def probe_any(ip: str, timeout: float = 0.35) -> discover.Lamp | None:
    """Спросить у ``ip`` power/model без фильтра модели.

    :func:`discover.probe` оставляет только ``lamp*`` — для ручного ввода IP
    это слишком строго: устройство с другой прошивкой надо принять, а окно
    только предупредит, что модель не проверялась. ``None`` — никто не ответил
    или ответ не похож на ``get_prop``.
    """
    sock = None
    raw = b""
    try:
        sock = socket.create_connection((ip, discover.TCP_PORT), timeout=timeout)
        sock.sendall(_QUERY)
        buf = b""
        while b"\r\n" not in buf and len(buf) < 4096:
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
    info = discover.parse_reply(raw)
    if not info:
        return None
    model = info.get("model")
    power = info.get("power")
    return discover.Lamp(
        ip,
        model if isinstance(model, str) else "",
        power if isinstance(power, str) else "",
    )


def _enable_dpi_awareness() -> None:
    """Не давать Windows растягивать окно: при 125 % текст уезжает за край.

    ``SetProcessDpiAwareness(1)`` — системно-DPI-aware. Вызов мог уже
    случиться (повторный ``main`` в тестах) или shcore отсутствовать —
    это не ошибка запуска.
    """
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def focus_existing(title: str) -> None:
    """Показать окно уже запущенного экземпляра — насколько разрешит Windows."""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        hwnd = user32.FindWindowW(None, title)
        if hwnd:
            user32.ShowWindow(hwnd, 9)          # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


class AmbilightApp:
    """Окно настроек, трей и супервизор движка.

    ``build`` создаёт виджеты и заполняет их значениями из конфига, ``run``
    запускает движок, трей и главный цикл. Тесты обходятся без ``run``:
    виджеты и статус проверяются напрямую.
    """

    def __init__(self, config_path: Path | None = None,
                 status_path: Path | None = None, *,
                 log_path: Path | None = None,
                 pause_path: Path | None = None,
                 front_path: Path | None = None,
                 engine_cmd: list[str] | None = None,
                 minimized: bool = False) -> None:
        self.config_path = (Path(config_path) if config_path is not None
                            else paths.app_config_path())
        self.status_path = (Path(status_path) if status_path is not None
                            else paths.local_dir() / "status.json")
        local_dir = self.status_path.parent
        self.log_path = (Path(log_path) if log_path is not None
                         else local_dir / "ambilight.log")
        self.pause_path = (Path(pause_path) if pause_path is not None
                           else local_dir / "pause.flag")
        # Движок по умолчанию берёт front.json рядом со своим --status;
        # окно выводит путь так же, чтобы не расходиться.
        self.front_path = (Path(front_path) if front_path is not None
                           else paths.front_file_path(self.status_path))
        self.minimized = minimized
        self.settings = _load_settings(self.config_path)
        if self.settings.language:
            i18n.set_language(self.settings.language)
        self.supervisor = Supervisor(
            engine_cmd or _engine_command(), self.config_path, self.log_path,
            self.status_path, self.pause_path, front_path=self.front_path)

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(i18n.tr("app_title"))
        self.root.configure(bg=PALETTE["bg"])
        self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self._set_window_icon()

        self._built = False
        self._building = False
        self._quitting = False
        self._advanced_visible = False
        self._first_run = not self.settings.ip.strip()
        self._jobs: set[str] = set()
        self._restart_job: str | None = None
        self._discover_job: str | None = None
        self._status_job: str | None = None
        self._actions_job: str | None = None
        self._save_job: str | None = None
        self._schedule_job: str | None = None
        self._fit_job: str | None = None
        self._last_fit: tuple[int, int] | None = None
        self._front_job: str | None = None
        self._front_retry_job: str | None = None
        self._error: str | None = None
        self._error_key: str | None = None
        self._error_text: str | None = None
        self._hint_key: str | None = None
        self._last_status: dict | None = None
        self._zone_labels: dict[int, ttk.Label] = {}
        self._discovering = False
        self.discovery_done = True
        self._discovery_result: tuple[list[discover.Lamp], str | None] = ([], None)
        self._actions: queue.Queue[object] = queue.Queue()
        self._tray_icon = None
        self._hotkey = None
        self._diagnostics_window = None
        self._restart_running = False
        self._restart_pending = False
        self._clock = time.monotonic
        self._bad_since: float | None = None
        self._rediscovery_offered = False

    # --- виджеты ---------------------------------------------------------

    def _make_vars(self) -> None:
        self.lamp_var = tk.StringVar()
        self.status_var = tk.StringVar()
        self.zones_var = tk.IntVar(value=self.settings.zones)
        self.zone_note_var = tk.StringVar()
        self.bright_var = tk.IntVar(value=self.settings.bright)
        self.bright_value_var = tk.StringVar()
        self.sat_var = tk.DoubleVar(value=self.settings.saturation)
        self.sat_value_var = tk.StringVar()
        self.top_var = tk.DoubleVar(value=self.settings.top)
        self.top_value_var = tk.StringVar()
        self.front_bright_var = tk.IntVar(value=self.settings.front_bright)
        self.front_bright_value_var = tk.StringVar()
        self.front_ct_var = tk.IntVar(value=self.settings.front_ct)
        self.front_ct_value_var = tk.StringVar()
        self.front_on_var = tk.BooleanVar(value=self.settings.front_on)
        self.monitor_var = tk.StringVar()
        self.schedule_var = tk.BooleanVar(
            value=bool(self.settings.schedule_on or self.settings.schedule_off))
        self.schedule_on_var = tk.StringVar(value=self.settings.schedule_on)
        self.schedule_off_var = tk.StringVar(value=self.settings.schedule_off)
        self.check_updates_var = tk.BooleanVar(
            value=self.settings.check_updates)
        self.update_var = tk.StringVar()
        self._monitor_labels: dict[str, int] = {}
        self.mode_var = tk.StringVar(value=self.settings.mode)
        self.fps_var = tk.IntVar(value=self.settings.fps)
        self.min_bright_var = tk.IntVar(value=self.settings.min_bright)
        self.shutdown_var = tk.StringVar()
        self.autostart_var = tk.BooleanVar(value=self.settings.autostart)
        self.language_var = tk.StringVar(value=i18n.current_language())
        self.manual_var = tk.StringVar()
        self.hint_var = tk.StringVar()

    def _setup_styles(self) -> None:
        """Тёмные ttk-стили: кнопки, поля, спинбоксы — в палитре окна."""
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Card.TButton", background=PALETTE["control"],
            foreground=PALETTE["text"], bordercolor=PALETTE["border"],
            lightcolor=PALETTE["control"], darkcolor=PALETTE["control"],
            focuscolor=PALETTE["border"], padding=(10, 4))
        style.map("Card.TButton",
                  background=[("active", PALETTE["border"])],
                  foreground=[("disabled", PALETTE["muted"])])
        style.configure(
            "Accent.TButton", background=PALETTE["accent"],
            foreground="#101216", bordercolor=PALETTE["accent"],
            lightcolor=PALETTE["accent"], darkcolor=PALETTE["accent"],
            padding=(14, 5), font=_font(9, True))
        style.map("Accent.TButton",
                  background=[("active", "#ffc247")])
        style.configure(
            "Accent.Horizontal.TScale", background=PALETTE["accent"],
            troughcolor=PALETTE["track"],
            bordercolor=PALETTE["card"],
            lightcolor=PALETTE["accent"],
            darkcolor=PALETTE["accent"])
        for name, base in (("Dark.TCombobox", "TCombobox"),
                           ("Dark.TSpinbox", "TSpinbox"),
                           ("Dark.TEntry", "TEntry")):
            try:
                style.configure(
                    name, fieldbackground=PALETTE["control"],
                    background=PALETTE["control"],
                    foreground=PALETTE["text"],
                    arrowcolor=PALETTE["text"],
                    bordercolor=PALETTE["border"],
                    lightcolor=PALETTE["control"],
                    darkcolor=PALETTE["control"],
                    insertcolor=PALETTE["text"])
            except tk.TclError:
                style.configure(base, fieldbackground=PALETTE["control"],
                                foreground=PALETTE["text"])
        style.map("Dark.TCombobox",
                  fieldbackground=[("readonly", PALETTE["control"])],
                  foreground=[("readonly", PALETTE["text"])])

    def _label(self, parent, text=None, variable=None, *, size=9, bold=False,
               fg=None, wraplength=0, **kw):
        """Подпись в палитре карточки; фон наследуется от родителя."""
        return tk.Label(
            parent, text=text, textvariable=variable,
            bg=parent.cget("bg"), fg=fg or PALETTE["text"],
            font=_font(size, bold), anchor="w", justify="left",
            wraplength=wraplength, **kw)

    def _card_title(self, body, text: str):
        title = self._label(body, text, size=10, bold=True)
        title.grid(row=0, column=0, columnspan=3, sticky="w",
                   pady=(0, 4))
        return title

    def _monitor_choices(self) -> list[str]:
        raw: list[dict] = []
        try:
            with mss.MSS() as sct:
                raw = sct.monitors[1:]
        except Exception:
            raw = []
        choices = monitor_choices(raw) if raw else {}
        if not choices:
            fallback = f"{self.settings.monitor} — ?×?"
            choices = {fallback: self.settings.monitor}
        self._monitor_labels = choices
        return list(choices)

    def _monitor_label_for(self, index: int) -> str:
        for label, value in self._monitor_labels.items():
            if value == index:
                return label
        return next(iter(self._monitor_labels), "")

    def _build_widgets(self) -> None:
        self._shutdown_to_text = {
            "all": i18n.tr("shutdown_all"),
            "rear": i18n.tr("shutdown_rear"),
        }
        self._text_to_shutdown = {
            text: value for value, text in self._shutdown_to_text.items()}

        self.outer = tk.Frame(self.root, bg=PALETTE["bg"])
        self.outer.grid(row=0, column=0, sticky="nsew", padx=14, pady=4)
        self.outer.columnconfigure(0, weight=1)
        self.root.columnconfigure(0, weight=1)

        header = tk.Frame(self.outer, bg=PALETTE["bg"])
        header.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        header.columnconfigure(0, weight=1)
        self._label(header, i18n.tr("app_title"), size=15, bold=True).grid(
            row=0, column=0, sticky="w")
        languages = tk.Frame(header, bg=PALETTE["bg"])
        languages.grid(row=0, column=1, sticky="e")
        self.language_buttons = {}
        for code in ("ru", "en"):
            button = tk.Radiobutton(
                languages, text=i18n.tr("language_" + code),
                variable=self.language_var, value=code, indicatoron=False,
                bd=0, relief="flat", highlightthickness=1, cursor="hand2",
                font=_font(9, True), padx=9, pady=2)
            button.pack(side="left", padx=(4, 0))
            self.language_buttons[code] = button
        self._paint_language_buttons()

        # --- карточка «Лампа» ---
        self.lamp_card = Card(self.outer)
        self.lamp_card.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        lamp = self.lamp_card.body
        lamp.columnconfigure(0, weight=1)
        self._card_title(lamp, i18n.tr("lamp_card"))
        lamp_row = tk.Frame(lamp, bg=PALETTE["card"])
        lamp_row.grid(row=1, column=0, sticky="ew")
        lamp_row.columnconfigure(0, weight=1)
        self._label(lamp_row, variable=self.lamp_var, size=10, bold=True).grid(
            row=0, column=0, sticky="w")
        self.find_button = ttk.Button(
            lamp_row, text=i18n.tr("find"), style="Card.TButton",
            command=self.start_discovery)
        self.find_button.grid(row=0, column=1, padx=(8, 0))
        status_row = tk.Frame(lamp, bg=PALETTE["card"])
        status_row.grid(row=2, column=0, sticky="ew", pady=(2, 0))
        status_row.columnconfigure(0, weight=1)
        self._label(status_row, variable=self.status_var, fg=PALETTE["muted"]
                    ).grid(row=0, column=0, sticky="w")
        self.restart_button = ttk.Button(
            status_row, text=i18n.tr("restart"), style="Card.TButton",
            command=self._restart_engine_now)
        self.restart_button.grid(row=0, column=1)
        self.restart_button.grid_remove()

        self.manual_frame = tk.Frame(lamp, bg=PALETTE["card"])
        self._label(self.manual_frame, i18n.tr("manual_ip")).grid(
            row=0, column=0, sticky="w")
        self.manual_entry = tk.Entry(
            self.manual_frame, textvariable=self.manual_var, width=16,
            bg=PALETTE["control"], fg=PALETTE["text"],
            insertbackground=PALETTE["text"], relief="flat",
            highlightthickness=1, highlightbackground=PALETTE["border"],
            highlightcolor=PALETTE["accent"], font=_font(9))
        self.manual_entry.grid(row=0, column=1, sticky="ew", padx=(6, 6))
        self.manual_frame.columnconfigure(1, weight=1)
        self.manual_entry.bind("<Return>", lambda _event: self._submit_manual_ip())
        ttk.Button(self.manual_frame, text="OK", style="Card.TButton",
                   command=self._submit_manual_ip).grid(row=0, column=2)

        # --- карточка «Подсветка» ---
        self.backlight_card = Card(self.outer)
        self.backlight_card.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        backlight = self.backlight_card.body
        backlight.columnconfigure(1, weight=1)
        self._card_title(backlight, i18n.tr("backlight"))
        self.bright_scale = self._scale_row(
            backlight, 1, i18n.tr("brightness"), self.bright_var, 0, 100,
            self.bright_value_var)
        self.sat_scale = self._scale_row(
            backlight, 2, i18n.tr("saturation"), self.sat_var, 1.0, 2.5,
            self.sat_value_var)
        self.top_scale = self._scale_row(
            backlight, 3, i18n.tr("strip_screen"), self.top_var, 0.05, 1.0,
            self.top_value_var)

        zones = tk.Frame(backlight, bg=PALETTE["card"])
        zones.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(2, 0))
        zones.columnconfigure(0, weight=1)
        self._label(zones, i18n.tr("zones"), fg=PALETTE["muted"]).grid(
            row=0, column=0, sticky="w", padx=(0, 8))
        self.zone_radio_1 = self._zone_radio(
            zones, 0, i18n.tr("zones_1"), 1, column=1)
        self.zone_radio_2 = self._zone_radio(
            zones, 0, i18n.tr("zones_2"), 2, column=2)
        self.zone_radio_3 = self._zone_radio(
            zones, 0, i18n.tr("zones_3"), 3, column=3)
        self._label(zones, variable=self.zone_note_var,
                    fg=PALETTE["soft"], size=9,
                    wraplength=ZONE_WRAP).grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(2, 0))

        self.advanced_button = ttk.Button(
            backlight, style="Card.TButton",
            text=("▾ " if self._advanced_visible else "▸ ") + i18n.tr("advanced"),
            command=self.toggle_advanced)
        self.advanced_button.grid(row=5, column=0, columnspan=3, sticky="w",
                                  pady=(2, 0))

        self.advanced_canvas = tk.Canvas(
            backlight, bg=PALETTE["card"], height=ADVANCED_HEIGHT,
            highlightthickness=0, bd=0)
        self.advanced_canvas.grid(row=6, column=0, columnspan=3,
                                  sticky="ew", pady=(2, 0))
        self.advanced_scroll = tk.Scrollbar(
            backlight, orient="vertical", width=10, bd=0,
            highlightthickness=0, bg=PALETTE["control"],
            troughcolor=PALETTE["card"], activebackground=PALETTE["border"],
            command=self.advanced_canvas.yview)
        self.advanced_scroll.grid(row=6, column=3, sticky="ns")
        self.advanced_canvas.configure(yscrollcommand=self.advanced_scroll.set)
        self.advanced_frame = tk.Frame(self.advanced_canvas,
                                       bg=PALETTE["card"])
        self._advanced_window = self.advanced_canvas.create_window(
            0, 0, anchor="nw", window=self.advanced_frame)
        self.advanced_canvas.bind("<Configure>", self._resize_advanced)
        self.advanced_frame.bind(
            "<Configure>", lambda _event: self._sync_advanced())
        self.advanced_canvas.bind("<MouseWheel>", self._scroll_advanced)
        self.mode_combo = self._combo(
            self.advanced_frame, 0, 0, i18n.tr("mode"), self.mode_var,
            ("top", "average", "edge"), 8)
        self._label(self.advanced_frame, i18n.tr("zones")).grid(
            row=0, column=2, sticky="w", padx=(10, 4))
        self.zones_spin = ttk.Spinbox(
            self.advanced_frame, from_=2, to=4, width=4,
            textvariable=self.zones_var, style="Dark.TSpinbox")
        self.zones_spin.grid(row=0, column=3, sticky="w")
        self._label(self.advanced_frame, i18n.tr("fps")).grid(
            row=0, column=4, sticky="w", padx=(10, 4))
        self.fps_spin = ttk.Spinbox(
            self.advanced_frame, from_=5, to=60, width=4,
            textvariable=self.fps_var, style="Dark.TSpinbox")
        self.fps_spin.grid(row=0, column=5, sticky="w")

        self._label(self.advanced_frame, i18n.tr("min_bright")).grid(
            row=1, column=0, sticky="w", pady=(2, 0))
        self.min_bright_spin = ttk.Spinbox(
            self.advanced_frame, from_=0, to=50, width=4,
            textvariable=self.min_bright_var, style="Dark.TSpinbox")
        self.min_bright_spin.grid(row=1, column=1, sticky="w", pady=(2, 0))
        self._label(self.advanced_frame, i18n.tr("shutdown")).grid(
            row=1, column=2, columnspan=2, sticky="w", pady=(6, 0),
            padx=(10, 0))
        self.shutdown_combo = ttk.Combobox(
            self.advanced_frame, textvariable=self.shutdown_var,
            values=(self._shutdown_to_text["all"],
                    self._shutdown_to_text["rear"]),
            state="readonly", width=14, style="Dark.TCombobox")
        self.shutdown_combo.grid(row=1, column=4, columnspan=2, sticky="w",
                                 pady=(2, 0))
        self.shutdown_var.set(self._shutdown_to_text.get(
            self.settings.shutdown, self._shutdown_to_text["rear"]))

        self._label(self.advanced_frame, i18n.tr("monitor")).grid(
            row=2, column=0, sticky="w", pady=(2, 0))
        self.monitor_combo = ttk.Combobox(
            self.advanced_frame, textvariable=self.monitor_var,
            values=self._monitor_choices(), state="readonly", width=24,
            style="Dark.TCombobox")
        self.monitor_combo.grid(row=2, column=1, columnspan=3, sticky="w",
                                pady=(2, 0))
        self.monitor_combo.bind("<<ComboboxSelected>>", self._on_change)
        self.monitor_var.set(self._monitor_label_for(self.settings.monitor))

        self.schedule_check = tk.Checkbutton(
            self.advanced_frame, text=i18n.tr("schedule"),
            variable=self.schedule_var, command=self._on_schedule_toggle,
            bg=PALETTE["card"], fg=PALETTE["text"],
            activebackground=PALETTE["card"],
            activeforeground=PALETTE["text"],
            selectcolor=PALETTE["control"], highlightthickness=0, bd=0,
            font=_font(9))
        self.schedule_check.grid(row=3, column=0, sticky="w", pady=(2, 0))
        self._label(self.advanced_frame, i18n.tr("schedule_off")).grid(
            row=3, column=1, sticky="w", padx=(4, 4), pady=(2, 0))
        self.schedule_off_entry = ttk.Entry(
            self.advanced_frame, textvariable=self.schedule_off_var,
            width=6, style="Dark.TEntry")
        self.schedule_off_entry.grid(row=3, column=2, sticky="w",
                                     pady=(2, 0))
        self._label(self.advanced_frame, i18n.tr("schedule_on")).grid(
            row=3, column=3, sticky="w", padx=(8, 4), pady=(2, 0))
        self.schedule_on_entry = ttk.Entry(
            self.advanced_frame, textvariable=self.schedule_on_var,
            width=6, style="Dark.TEntry")
        self.schedule_on_entry.grid(row=3, column=4, sticky="w",
                                    pady=(2, 0))
        for entry in (self.schedule_off_entry, self.schedule_on_entry):
            entry.bind("<FocusOut>", self._on_change)
            entry.bind("<Return>", self._on_change)

        self.check_updates_check = tk.Checkbutton(
            self.advanced_frame, text=i18n.tr("check_updates"),
            variable=self.check_updates_var, command=self._on_change,
            bg=PALETTE["card"], fg=PALETTE["text"],
            activebackground=PALETTE["card"],
            activeforeground=PALETTE["text"],
            selectcolor=PALETTE["control"], highlightthickness=0, bd=0,
            font=_font(9))
        self.check_updates_check.grid(row=4, column=0, columnspan=4,
                                      sticky="w", pady=(2, 0))
        self._sync_schedule_entries()
        for child in self.advanced_frame.winfo_children():
            child.bind("<MouseWheel>", self._scroll_advanced)
        self._sync_advanced()
        if not self._advanced_visible:
            self.advanced_canvas.grid_remove()
            self.advanced_scroll.grid_remove()
        self._bind_advanced()

        # --- карточка «Свет» ---
        self.light_card = Card(self.outer)
        self.light_card.grid(row=3, column=0, sticky="ew", pady=(0, 4))
        light = self.light_card.body
        light.columnconfigure(1, weight=1)
        self.light_title_label = self._label(light, i18n.tr("light"),
                                             size=10, bold=True)
        self.light_title_label.grid(row=0, column=0, columnspan=2,
                                    sticky="w", pady=(0, 4))
        self.front_on_button = ttk.Button(
            light, style="Card.TButton", command=self._toggle_front_on)
        self.front_on_button.grid(row=0, column=2, sticky="e", pady=(0, 4))
        self._update_front_on_button()
        self.front_bright_scale = self._scale_row(
            light, 1, i18n.tr("front_brightness"), self.front_bright_var,
            1, 100, self.front_bright_value_var)
        self.front_ct_scale = self._scale_row(
            light, 2, i18n.tr("front_temperature"), self.front_ct_var,
            2700, 6500, self.front_ct_value_var)

        self.hint_label = self._label(
            self.outer, variable=self.hint_var, fg=PALETTE["muted"],
            size=8, wraplength=WINDOW_WIDTH - 64)
        self.hint_label.grid(row=4, column=0, sticky="ew", pady=(0, 4))
        self.hint_label.grid_remove()

        bottom = tk.Frame(self.outer, bg=PALETTE["bg"])
        bottom.grid(row=5, column=0, sticky="ew", pady=(1, 0))
        bottom.columnconfigure(2, weight=1)
        self.pause_button = ttk.Button(bottom, style="Accent.TButton",
                                       command=self.toggle_pause)
        self.pause_button.grid(row=0, column=0)
        self.diagnostics_button = ttk.Button(
            bottom, text=i18n.tr("diagnostics"), style="Card.TButton",
            command=self.show_diagnostics)
        self.diagnostics_button.grid(row=0, column=1, padx=(8, 0))
        self.autostart_check = tk.Checkbutton(
            bottom, text=i18n.tr("autostart"), variable=self.autostart_var,
            command=self._on_autostart, bg=PALETTE["bg"],
            fg=PALETTE["text"], activebackground=PALETTE["bg"],
            activeforeground=PALETTE["text"], selectcolor=PALETTE["control"],
            highlightthickness=0, bd=0, font=_font(9))
        self.autostart_check.grid(row=0, column=3, sticky="e")

        version_row = tk.Frame(self.outer, bg=PALETTE["bg"])
        version_row.grid(row=6, column=0, sticky="ew")
        version_row.columnconfigure(1, weight=1)
        self.update_label = self._label(
            version_row, variable=self.update_var, size=7,
            fg=PALETTE["muted"])
        self.update_label.grid(row=0, column=0, sticky="w")
        self.update_label.configure(cursor="hand2")
        self.update_label.bind("<Button-1>", lambda _event: self._open_update())
        self.version_label = self._label(
            version_row, version_text(), size=7, fg=PALETTE["muted"])
        self.version_label.grid(row=0, column=1, sticky="e")

    def _paint_choice(self, widget, selected: bool) -> None:
        """Пилюля-переключатель: выбранная — акцентная с тёмным текстом."""
        if selected:
            widget.configure(bg=PALETTE["accent"], fg="#101216",
                             activebackground="#ffc247",
                             activeforeground="#101216",
                             selectcolor=PALETTE["accent"])
        else:
            widget.configure(bg=PALETTE["control"], fg=PALETTE["text"],
                             activebackground=PALETTE["border"],
                             activeforeground=PALETTE["text"],
                             selectcolor=PALETTE["control"])

    def _paint_language_buttons(self) -> None:
        """Оба варианта языка — пилюли: активная заливка, вторая с контуром."""
        current = self.language_var.get()
        for code, button in self.language_buttons.items():
            selected = code == current
            button.configure(
                bg=PALETTE["accent"] if selected else PALETTE["bg"],
                fg="#101216" if selected else PALETTE["text"],
                activebackground="#ffc247" if selected else PALETTE["control"],
                activeforeground="#101216" if selected else PALETTE["text"],
                highlightbackground=(PALETTE["accent"] if selected
                                     else PALETTE["border"]),
                highlightcolor=(PALETTE["accent"] if selected
                                else PALETTE["border"]),
                selectcolor=(PALETTE["accent"] if selected
                             else PALETTE["bg"]))

    def _paint_zone_radios(self) -> None:
        selected = self._int_value(self.zones_var, self.settings.zones)
        for value, radio in self._zone_labels.items():
            self._paint_choice(radio, value == selected)

    def _zone_radio(self, parent, row: int, text: str, value: int,
                    column: int = 0):
        """Радиокнопка зон: подпись с переносом, акцент на выбранной.

        ``indicatoron=False`` даёт целую пилюлю: на тёмном фоне кружок
        сливался бы с остальными, а заливка акцентом видна сразу.
        """
        radio = tk.Radiobutton(
            parent, text=text, value=value, variable=self.zones_var,
            indicatoron=False, wraplength=ZONE_WRAP, justify="left",
            anchor="w", bd=0, relief="flat", highlightthickness=0,
            font=_font(9), cursor="hand2", padx=8, pady=2)
        radio.grid(row=row, column=column, sticky="w", pady=(1, 0),
                   padx=(0, 10))
        self._zone_labels[value] = radio
        self._paint_choice(radio, value == self._int_value(
            self.zones_var, self.settings.zones))
        return radio

    def _scale_row(self, parent, row: int, label: str, variable,
                   low: float, high: float,
                   value_var: tk.StringVar):
        """Ползунок с подписью и значением.

        ``ttk.Scale`` непрерывный: шаг настройки не задаётся, а значения
        округляются при сборе настроек (1 знак у насыщенности, 2 у полосы).
        Обработчик события один — trace на переменной; ``-command`` не нужен,
        иначе каждое движение слайдера шло бы по двум путям.
        """
        label_widget = self._label(parent, label, width=17)
        label_widget.grid(row=row, column=0, sticky="w", pady=(0, 0))
        scale = ttk.Scale(parent, orient=tk.HORIZONTAL, from_=low, to=high,
                          length=150, variable=variable,
                          style="Accent.Horizontal.TScale")
        scale.grid(row=row, column=1, sticky="ew", padx=(4, 8), pady=(0, 0))
        value_widget = self._label(parent, variable=value_var, width=7,
                                  fg=PALETTE["muted"])
        value_widget.grid(row=row, column=2, sticky="e", pady=(0, 0))
        # тестам и перерисовке нужна сама подпись, а не только ползунок
        scale.label_widget = label_widget
        scale.value_widget = value_widget
        return scale

    def _combo(self, parent, row: int, column: int, label: str, variable,
               values, width: int):
        self._label(parent, label).grid(row=row, column=column, sticky="w")
        combo = ttk.Combobox(parent, textvariable=variable, values=values,
                             state="readonly", width=width,
                             style="Dark.TCombobox")
        combo.grid(row=row, column=column + 1, sticky="w", padx=(4, 0))
        return combo

    def _bind_advanced(self) -> None:
        for widget in (self.mode_combo, self.shutdown_combo):
            widget.bind("<<ComboboxSelected>>", self._on_change)
        for widget in (self.zones_spin, self.fps_spin, self.min_bright_spin):
            widget.bind("<FocusOut>", self._on_change)
            widget.bind("<Return>", self._on_change)

    def build(self) -> None:
        """Создать виджеты и заполнить их настройками из конфига."""
        if self._built:
            return
        self._sync_autostart()
        self._make_vars()
        self._setup_styles()
        self._build_widgets()
        self.apply(self.settings)
        for variable in (self.zones_var, self.bright_var, self.sat_var,
                         self.top_var, self.mode_var, self.fps_var,
                         self.min_bright_var, self.shutdown_var):
            variable.trace_add("write", self._on_change)
        for variable in (self.front_bright_var, self.front_ct_var):
            variable.trace_add("write", self._on_front_change)
        self.hint_var.trace_add("write", self._hint_changed)
        self.language_var.trace_add("write", self._on_language_change)
        if not self._write_front_file() and not self._quitting:
            self._schedule_front_retry()
        self._built = True

    # --- настройки -------------------------------------------------------

    def apply(self, settings: Settings) -> None:
        """Показать ``settings`` в виджетах, ничего не записывая на диск."""
        self._building = True
        try:
            self.settings = settings
            ip = settings.ip.strip()
            self.lamp_var.set(_lamp_line(ip, settings.device_model))
            self.manual_var.set(ip)
            self.zones_var.set(settings.zones)
            self.bright_var.set(settings.bright)
            self.sat_var.set(settings.saturation)
            self.top_var.set(settings.top)
            self.mode_var.set(settings.mode)
            self.fps_var.set(settings.fps)
            self.min_bright_var.set(settings.min_bright)
            self.front_bright_var.set(settings.front_bright)
            self.front_ct_var.set(settings.front_ct)
            self.front_on_var.set(settings.front_on)
            self.monitor_var.set(self._monitor_label_for(settings.monitor))
            self.schedule_var.set(bool(settings.schedule_on
                                       or settings.schedule_off))
            self.schedule_on_var.set(settings.schedule_on)
            self.schedule_off_var.set(settings.schedule_off)
            self.check_updates_var.set(settings.check_updates)
            self._sync_schedule_entries()
            self.shutdown_var.set(self._shutdown_to_text.get(
                settings.shutdown, self._shutdown_to_text["rear"]))
            self.autostart_var.set(settings.autostart)
            self._refresh_zone_note()
            self._refresh_value_labels()
            self._update_pause_ui()
        finally:
            self._building = False

    @staticmethod
    def _int_value(variable, default: int) -> int:
        try:
            return int(float(variable.get()))
        except (tk.TclError, TypeError, ValueError, OverflowError):
            return default

    @staticmethod
    def _float_value(variable, default: float) -> float:
        try:
            return float(variable.get())
        except (tk.TclError, TypeError, ValueError, OverflowError):
            return default

    def _collect_settings(self) -> Settings:
        data = self.settings.to_dict()
        data.update(
            zones=self._int_value(self.zones_var, self.settings.zones),
            bright=self._int_value(self.bright_var, self.settings.bright),
            saturation=round(self._float_value(
                self.sat_var, self.settings.saturation), 1),
            top=round(self._float_value(self.top_var, self.settings.top), 2),
            mode=self.mode_var.get() or self.settings.mode,
            fps=self._int_value(self.fps_var, self.settings.fps),
            min_bright=self._int_value(self.min_bright_var,
                                       self.settings.min_bright),
            shutdown=self._text_to_shutdown.get(self.shutdown_var.get(),
                                                self.settings.shutdown),
            autostart=bool(self.autostart_var.get()),
            front_bright=self._int_value(self.front_bright_var,
                                         self.settings.front_bright),
            front_ct=self._int_value(self.front_ct_var, self.settings.front_ct),
            front_on=bool(self.front_on_var.get()),
            monitor=self._monitor_labels.get(
                self.monitor_var.get(), self.settings.monitor),
            schedule_on=(self.schedule_on_var.get().strip()
                         if self.schedule_var.get() else ""),
            schedule_off=(self.schedule_off_var.get().strip()
                          if self.schedule_var.get() else ""),
            check_updates=bool(self.check_updates_var.get()),
            language=self.language_var.get() or self.settings.language,
        )
        return Settings.from_dict(data)

    def _save(self) -> None:
        try:
            paths.save_config(self.settings.clamp().to_dict(), self.config_path)
        except OSError as exc:
            self._set_error(str(exc))

    def _schedule_save(self) -> None:
        """Записать настройки через :data:`SAVE_DELAY_MS`, не на каждый пиксель.

        Слайдер шлёт событие на каждое движение; ``fsync`` на каждое из них
        заметно грел диск. Пачка изменений даёт одну запись.
        """
        if self._save_job is not None:
            self._cancel(self._save_job)
        self._save_job = self._after(SAVE_DELAY_MS, self._flush_save)

    def _flush_save(self) -> None:
        """Записать отложенные настройки сейчас (таймер ещё мог не сработать)."""
        if self._save_job is not None:
            self._cancel(self._save_job)
            self._save_job = None
        if self._front_job is not None or self._front_retry_job is not None:
            self._flush_front_write()
        self._save()

    def _on_change(self, *_args) -> None:
        if self._building or self._quitting or not self._built:
            return
        self._clear_error()
        previous = self.settings
        self.settings = self._collect_settings().clamp()
        self._refresh_zone_note()
        self._refresh_value_labels()
        self._schedule_save()
        # saturation/zones/top/mode/fps/min_bright/smooth_ms/fps_idle/monitor
        # движок читает из конфига на ходу; рестарт нужен только этим ключам.
        if self.supervisor.is_running() and (
                previous.bright != self.settings.bright
                or previous.shutdown != self.settings.shutdown
                or previous.ip != self.settings.ip):
            self._schedule_restart()

    def _write_front_file(self) -> bool:
        """Записать яркость/температуру для движка; ошибку не показывать.

        Возвращает ``True`` при успехе. ``False`` — файл занят другим
        процессом или диск моргнул: предыдущий ``front.json`` остаётся
        целым, а вызывающий решает, делать ли одну повторную попытку.
        """
        settings = self.settings.clamp()
        try:
            paths.save_front(self.front_path, settings.front_bright,
                             settings.front_ct, settings.front_on)
        except OSError:
            return False
        return True

    def _schedule_front_write(self) -> None:
        """Писать ``front.json`` не чаще раза в :data:`FRONT_WRITE_DELAY_MS`.

        Слайдер шлёт события десятки раз в секунду; запись на каждое грела
        бы диск и подвешивала Tk. Таймер не перезапускается на каждом
        событии: первое же движение планирует запись через 80 мс, а к этому
        моменту в переменных уже последнее значение — оно и уйдёт.
        """
        if self._front_job is not None:
            return
        if self._front_retry_job is not None:
            self._cancel(self._front_retry_job)
            self._front_retry_job = None
        self._front_job = self._after(FRONT_WRITE_DELAY_MS,
                                      self._flush_front_write)

    def _schedule_front_retry(self) -> None:
        """Один отложенный повтор записи после временного сбоя."""
        if self._front_retry_job is not None:
            self._cancel(self._front_retry_job)
        self._front_retry_job = self._after(FRONT_RETRY_DELAY_MS,
                                            self._retry_front_write)

    def _flush_front_write(self) -> None:
        """Записать текущие значения сейчас; при сбое — одна тихая попытка."""
        for attr in ("_front_job", "_front_retry_job"):
            job = getattr(self, attr)
            if job is not None:
                self._cancel(job)
                setattr(self, attr, None)
        if not self._write_front_file() and not self._quitting:
            self._schedule_front_retry()

    def _retry_front_write(self) -> None:
        """Единственный повтор; второй сбой оставляет прошлый хороший файл."""
        self._front_retry_job = None
        if self._quitting:
            return
        self._write_front_file()

    def _on_front_change(self, *_args) -> None:
        """Слайдеры карточки «Свет»: файл движку + конфиг без перезапуска."""
        if self._building or self._quitting or not self._built:
            return
        self._clear_error()
        self.settings = self._collect_settings().clamp()
        self._refresh_value_labels()
        self._schedule_front_write()
        self._schedule_save()

    def _update_front_on_button(self) -> None:
        if not hasattr(self, "front_on_button"):
            return
        on = bool(self.front_on_var.get())
        self.front_on_button.configure(
            text=i18n.tr("light_on" if on else "light_off"),
            style="Accent.TButton" if on else "Card.TButton")

    def _sync_schedule_entries(self) -> None:
        state = "normal" if self.schedule_var.get() else "disabled"
        for entry in (getattr(self, "schedule_off_entry", None),
                      getattr(self, "schedule_on_entry", None)):
            if entry is not None:
                entry.configure(state=state)

    def _on_schedule_toggle(self) -> None:
        if self._building or self._quitting:
            return
        if not self.schedule_var.get():
            self.schedule_off_var.set("")
            self.schedule_on_var.set("")
        self._sync_schedule_entries()
        self._on_change()

    def _toggle_front_on(self) -> None:
        """Основной свет: config + рестарт — лампа принимает toggle на старте."""
        if self._building or self._quitting or not self._built:
            return
        self._clear_error()
        value = not bool(self.front_on_var.get())
        self.front_on_var.set(value)
        self.settings = Settings.from_dict(
            {**self.settings.to_dict(), "front_on": value})
        self._update_front_on_button()
        self._flush_front_write()
        self._save()

    def _on_language_change(self, *_args) -> None:
        if self._building or self._quitting or not self._built:
            return
        self._apply_language(self.language_var.get())

    def _apply_language(self, code: str) -> None:
        """Сменить язык: строки, заголовок, трей и ``language`` в конфиге.

        Значения слайдеров не перезаписываются — меняется только текст,
        поэтому несохранённое положение остаётся на месте. Конфиг пишется
        сразу: язык не должен зависеть от того, дожил ли таймер сохранения.
        """
        code = code if code in ("ru", "en") else "en"
        if code == i18n.current_language():
            return
        i18n.set_language(code)
        self.settings = Settings.from_dict(
            {**self.settings.to_dict(), "language": code})
        self._rebuild_widgets()
        try:
            self.root.title(i18n.tr("app_title"))
        except tk.TclError:
            pass
        self._save()

    def _rebuild_widgets(self) -> None:
        """Перерисовать окно на новом языке, не трогая значения и фокус."""
        manual = self.manual_frame.winfo_manager() == "grid"
        advanced = self._advanced_visible
        hint = self.hint_var.get()
        finding = "disabled" in self.find_button.state()
        rediscover = str(self.find_button.cget("default")) == "active"
        restart = bool(self.restart_button.winfo_manager())
        self._building = True
        try:
            self.outer.destroy()
            self._zone_labels = {}
            self._build_widgets()
            self.lamp_var.set(_lamp_line(self.settings.ip.strip(),
                                         self.settings.device_model))
            if self._discovering:
                self.status_var.set("● " + i18n.tr("searching"))
            elif self._error is not None:
                self.status_var.set(self._error_message())
            elif self._last_status is not None:
                self.set_status(self._last_status)
            self._refresh_zone_note()
            self._refresh_value_labels()
            self._update_pause_ui()
            if manual:
                self._show_manual_entry()
            if self._hint_key:
                self._set_hint(self._hint_key)
            else:
                self.hint_var.set(hint)      # trace вернёт подсказку на место
            if finding:
                self.find_button.state(["disabled"])
            if rediscover:
                self.find_button.configure(default="active")
            if restart:
                self.restart_button.grid()
            if advanced:
                self.advanced_canvas.grid()
                self.advanced_scroll.grid()
                self._sync_advanced()
                self.advanced_button.configure(
                    text="▾ " + i18n.tr("advanced"))
        finally:
            self._building = False
        self._fit_size()

    def _refresh_zone_note(self) -> None:
        zones = self._int_value(self.zones_var, self.settings.zones)
        note_settings = Settings.from_dict(
            {**self.settings.to_dict(), "zones": zones})
        # Подпись следует за выбором: с 1 зоной крутилка свободна, с 2+
        # (включая своё число 2–4) она работает только на статичном экране.
        self.zone_note_var.set(i18n.tr(note_settings.zones_label()))
        if self._zone_labels:
            self._paint_zone_radios()

    def _refresh_value_labels(self) -> None:
        bright = self._int_value(self.bright_var, self.settings.bright)
        saturation = self._float_value(self.sat_var, self.settings.saturation)
        top = self._float_value(self.top_var, self.settings.top)
        front_bright = self._int_value(self.front_bright_var,
                                       self.settings.front_bright)
        front_ct = self._int_value(self.front_ct_var, self.settings.front_ct)
        self.bright_value_var.set(f"{bright}%")
        self.sat_value_var.set(f"{saturation:.1f}")
        self.top_value_var.set(f"{round(top * 100)}%")
        self.front_bright_value_var.set(f"{front_bright}%")
        self.front_ct_value_var.set(f"{front_ct} K")

    def _hint_changed(self, *_args) -> None:
        if self._quitting:
            return
        if self.hint_var.get():
            self.hint_label.grid()
        else:
            self.hint_label.grid_remove()
        self._fit_size()

    def _set_hint(self, key: str | None = None, text: str = "") -> None:
        """Подсказка с запоминанием ключа: при смене языка она переводится."""
        self._hint_key = key
        self.hint_var.set(i18n.tr(key) if key else text)

    def _set_error(self, text: str = "") -> None:
        """Показать текст ошибки, переживающий следующий опрос статуса.

        Сырые сообщения ОС (``WinError``) показываются как есть. Пустой
        текст означает штатную «не найдено» — она хранится как ключ i18n и
        перерисуется на новом языке вместе с окном.
        """
        self._error_key = None if text else "not_found"
        self._error_text = text or None
        self._error = self._error_message()
        if hasattr(self, "status_var"):
            self.status_var.set(self._error)

    def _error_message(self) -> str:
        if self._error_key:
            return i18n.tr(self._error_key)
        return self._error_text or i18n.tr("not_found")

    def _clear_error(self) -> None:
        """Ошибка снимается только явным действием пользователя."""
        self._error = None
        self._error_key = None
        self._error_text = None

    def _autostart_target(self) -> tuple[Path, tuple[str, ...]]:
        """Что именно прописать в Run: exe или pythonw + скрипт.

        В собранном виде — сам ``.exe``. В исходниках ``sys.executable`` —
        это ``python.exe``, и запуск голого ``.py`` в Run не работает:
        нужен ``pythonw.exe`` и путь к ``app.py`` отдельным аргументом.
        """
        if getattr(sys, "frozen", False):
            return Path(sys.executable), ()
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")
        if not pythonw.is_file():
            pythonw = exe
        return pythonw, (str(Path(os.path.abspath(__file__))),)

    def _sync_autostart(self) -> None:
        """Сверить галочку с реестром и переписать запись после переезда.

        Галочка показывает правду реестра, а не то, что когда-то записали
        в конфиг. Если наше значение есть, но ведёт на другой путь (exe
        перенесли), оно переписывается на текущий — иначе автозапуск
        молча запускал бы старую копию.
        """
        target = self._autostart_target()
        try:
            enabled = autostart.is_enabled(*target)
            if not enabled and autostart.is_registered():
                autostart.enable(*target)
                enabled = True
        except OSError:
            return
        if self.settings.autostart == enabled:
            return
        self.settings = Settings.from_dict(
            {**self.settings.to_dict(), "autostart": enabled})
        try:
            paths.save_config(self.settings.clamp().to_dict(), self.config_path)
        except OSError:
            pass

    def _on_autostart(self) -> None:
        if self._building or self._quitting:
            return
        self._clear_error()
        want = bool(self.autostart_var.get())
        try:
            if want:
                autostart.enable(*self._autostart_target())
            else:
                autostart.disable()
        except OSError as exc:
            self.autostart_var.set(self.settings.autostart)
            self._set_error(str(exc) or "autostart failed")
            return
        self.settings = Settings.from_dict(
            {**self.settings.to_dict(), "autostart": want})
        self._save()

    # --- пауза, движок, статус -------------------------------------------

    def _write_pause_flag(self, paused: bool) -> bool:
        try:
            if paused:
                self.pause_path.parent.mkdir(parents=True, exist_ok=True)
                self.pause_path.write_text("1", encoding="utf-8")
            else:
                self.pause_path.unlink(missing_ok=True)
        except OSError as exc:
            self._set_error(str(exc))
            return False
        return True

    def toggle_pause(self) -> None:
        """Пауза/продолжение: файл-флаг движку и ``paused`` в конфиге."""
        self._clear_error()
        paused = not self.settings.paused
        if not self._write_pause_flag(paused):
            return
        self.settings = Settings.from_dict(
            {**self.settings.to_dict(), "paused": paused})
        self._save()
        self._update_pause_ui()

    def _pause_text(self) -> str:
        return i18n.tr("resume" if self.settings.paused else "pause")

    def _poll_schedule(self) -> None:
        """Раз в 30 с применить расписание через существующую паузу."""
        self._schedule_job = None
        if self._quitting:
            return
        state = schedule.schedule_state(
            self.settings.schedule_on, self.settings.schedule_off,
            datetime.now())
        if state == "off" and not self.settings.paused:
            self.toggle_pause()
        elif state == "on" and self.settings.paused:
            self.toggle_pause()
        self._schedule_job = self._after(30000, self._poll_schedule)

    def _update_pause_ui(self) -> None:
        if hasattr(self, "pause_button"):
            self.pause_button.configure(text=self._pause_text())
        if self._tray_icon is not None:
            try:
                self._tray_icon.title = i18n.tr("app_title")
                self._tray_icon.update_menu()
            except Exception:
                pass

    def _start_engine(self) -> None:
        if not self.settings.ip.strip():
            return
        self.set_status({"state": "starting"})
        try:
            self.supervisor.start()
        except OSError as exc:
            self._set_error(str(exc))
            return
        if self.settings.paused:
            self._write_pause_flag(True)

    def _schedule_restart(self) -> None:
        if self._restart_job is not None:
            self._cancel(self._restart_job)
        self._restart_job = self._after(RESTART_DELAY_MS, self._apply_live)

    def _apply_live(self) -> None:
        """Перезапустить движок в фоне, не блокируя главный поток.

        ``Supervisor.stop`` держит окно до 6 секунд (тёплый кадр + ожидание
        процесса), поэтому сам перезапуск идёт в отдельном потоке. Пока он
        работает, новые изменения только ставят флаг ``pending``: пачка
        событий слайдера даёт максимум один дополнительный перезапуск.
        """
        if self._restart_job is not None:
            self._cancel(self._restart_job)
            self._restart_job = None
        if self._quitting or not self.supervisor.is_running():
            return
        if self._restart_running:
            self._restart_pending = True
            return
        self._restart_running = True
        self._restart_pending = False
        self.set_status({"state": "starting"})
        threading.Thread(target=self._restart_worker, daemon=True,
                         name="ambilight-restart").start()

    def _restart_worker(self) -> None:
        error = None
        try:
            if not self._quitting:
                self.supervisor.restart()
                if self.settings.paused:
                    self.pause_path.parent.mkdir(parents=True, exist_ok=True)
                    self.pause_path.write_text("1", encoding="utf-8")
                if self._quitting:      # вышли, пока шёл перезапуск
                    self.supervisor.shutdown()
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
        self._actions.put(("restart_done", error))

    def _restart_engine_now(self) -> None:
        self._clear_error()
        if not self.settings.ip.strip():
            return
        if self._restart_running:
            self._restart_pending = True
            return
        self._restart_running = True
        self._restart_pending = False
        self.set_status({"state": "starting"})
        threading.Thread(target=self._restart_worker, daemon=True,
                         name="ambilight-restart").start()

    def set_status(self, data: dict | None) -> None:
        """Строка статуса по словарю супервизора; чужие состояния — как есть."""
        if isinstance(data, dict):
            self._last_status = dict(data)
        state = data.get("state") if isinstance(data, dict) else None
        if isinstance(state, str) and state:
            key = STATUS_KEYS.get(state)
            text = i18n.tr(key) if key else state
        else:
            text = i18n.tr("status_stopped")
        self.status_var.set("● " + text)
        if hasattr(self, "restart_button"):
            if state == "crashed":
                self.restart_button.grid()
            else:
                self.restart_button.grid_remove()
        self._track_engine_health(state)

    def _track_engine_health(self, state: object) -> None:
        """Через 30 с молчания/падения предложить найти лампу заново.

        Поиск сам не запускается: окно только показывает подсказку и делает
        кнопку «Найти» заметной, чтобы человек решил сам.
        """
        if not self.settings.ip.strip() or state not in BAD_IP_STATES:
            self._bad_since = None
            if self._rediscovery_offered:
                self._rediscovery_offered = False
                self._set_hint(None)
                try:
                    self.find_button.configure(default="normal")
                except tk.TclError:
                    pass
            return
        now = self._clock()
        if self._bad_since is None:
            self._bad_since = now
        elif (now - self._bad_since >= REDISCOVER_AFTER
              and not self._rediscovery_offered):
            self._offer_rediscovery()

    def _offer_rediscovery(self) -> None:
        self._rediscovery_offered = True
        self._set_hint("lan_hint")
        self._fit_size()
        try:
            # без focus_set(): он выдёргивал курсор из поля ручного IP
            self.find_button.configure(default="active")
        except tk.TclError:
            pass

    def _poll_status(self) -> None:
        self._status_job = None
        if self._quitting:
            return
        if self._error is not None:
            self.status_var.set(self._error_message())  # ошибка ждёт действия
        elif self._discovering:
            pass                          # «Ищу лампы…» важнее статуса движка
        elif not self.settings.ip.strip():
            self.set_status({"state": "stopped"})
        else:
            try:
                data = self.supervisor.status()
            except Exception as exc:      # окно важнее статуса
                data = {"state": str(exc)}
            self.set_status(data)
        self._status_job = self._after(STATUS_INTERVAL_MS, self._poll_status)

    # --- поиск лампы -----------------------------------------------------

    def start_discovery(self) -> None:
        """Начать поиск ламп в фоне; окно при этом не блокируется."""
        if self._discovering or self._quitting:
            return
        self._clear_error()
        self._discovering = True
        self.discovery_done = False
        self._discovery_result = ([], None)
        self._bad_since = None
        self._rediscovery_offered = False
        self.find_button.configure(default="normal")
        self.find_button.state(["disabled"])
        self._set_hint(None)
        self.status_var.set("● " + i18n.tr("searching"))
        threading.Thread(target=self._discover_worker, daemon=True,
                         name="ambilight-discovery").start()
        self._discover_job = self._after(DISCOVER_POLL_MS, self._poll_discovery)

    def _discover_worker(self) -> None:
        try:
            lamps = discover.find_lamps(discover.local_prefix())
            self._discovery_result = (list(lamps), None)
        except Exception as exc:
            self._discovery_result = ([], str(exc) or "discovery failed")
        self.discovery_done = True

    def _poll_discovery(self) -> None:
        self._discover_job = None
        if not self._discovering:
            return
        if not self.discovery_done:
            self._discover_job = self._after(DISCOVER_POLL_MS, self._poll_discovery)
            return
        self._discovering = False
        self.find_button.state(["!disabled"])
        lamps, error = self._discovery_result
        self._finish_discovery(lamps, error)

    def _finish_discovery(self, lamps: list[discover.Lamp],
                          error: str | None) -> None:
        try:
            if error:
                self._set_error(error)
                self._show_manual_entry()
                return
            if not lamps:
                self.status_var.set("● " + i18n.tr("not_found"))
                self._set_hint("lan_hint")
                self._show_manual_entry()
            elif len(lamps) == 1:
                self._use_lamp(lamps[0])
            else:
                self._set_hint("found_many")
                self._show_lamp_list(lamps)
        finally:
            self._fit_size()

    def _show_manual_entry(self) -> None:
        self.manual_frame.grid(row=3, column=0, sticky="ew", pady=(2, 0))
        self._fit_size()

    def _use_lamp(self, lamp: discover.Lamp) -> None:
        self._clear_error()
        self.settings = Settings.from_dict({
            **self.settings.to_dict(),
            "ip": lamp.ip,
            "device_model": lamp.model,
        })
        self._bad_since = None
        self._rediscovery_offered = False
        self.find_button.configure(default="normal")
        self.lamp_var.set(_lamp_line(lamp.ip, lamp.model))
        self.manual_var.set(lamp.ip)
        self._set_hint(None)
        self.manual_frame.grid_remove()
        self._save()
        if self.supervisor.is_running():
            self._apply_live()
        else:
            self._start_engine()

    def _submit_manual_ip(self) -> None:
        """Ручной IP: любой ответивший на 55443, без фильтра ``lamp*``."""
        ip = self.manual_var.get().strip()
        if not ip:
            return
        lamp = probe_any(ip)
        if lamp is None:
            # Лампа может быть ещё не включена: сохраняем введённое, модель
            # неизвестна, предупреждения нет — пусть движок попробует позже.
            self._use_lamp(discover.Lamp(ip, "", ""))
            return
        self._use_lamp(lamp)
        if not lamp.model.startswith("lamp"):
            self._set_hint("non_lamp_warning")

    def _show_lamp_list(self, lamps: list[discover.Lamp]) -> None:
        top = tk.Toplevel(self.root)
        top.title(i18n.tr("found_many"))
        top.transient(self.root)
        top.geometry("320x240")
        ttk.Label(top, text=i18n.tr("found_many"), padding=6).pack()
        listbox = tk.Listbox(top, height=6)
        for lamp in lamps:
            listbox.insert(tk.END, f"{lamp.ip} · {lamp.model}")
        listbox.pack(fill="both", expand=True, padx=8)

        def choose(_event=None) -> None:
            selected = listbox.curselection()
            if not selected:
                return
            top.destroy()
            self._use_lamp(lamps[selected[0]])

        listbox.bind("<Double-Button-1>", choose)
        ttk.Button(top, text="OK", command=choose).pack(pady=8)

    # --- трей и окно -----------------------------------------------------

    @staticmethod
    def _icon_path() -> Path | None:
        """Путь к ``assets/icon.ico``: рядом с исходниками или в onefile."""
        candidates = [ICON_PATH]
        bundle = getattr(sys, "_MEIPASS", None)   # onefile: assets рядом с exe
        if bundle:
            candidates.append(Path(bundle) / "assets" / "icon.ico")
        for path in candidates:
            try:
                if path.is_file():
                    return path
            except OSError:
                continue
        return None

    def _set_window_icon(self) -> None:
        """Значок окна и панели задач — лампа, а не перо Tk."""
        path = self._icon_path()
        if path is None:
            return
        try:
            self.root.iconbitmap(default=str(path))
        except tk.TclError:
            pass

    def _tray_image(self):
        try:
            from PIL import Image
        except Exception:
            return None
        path = self._icon_path()
        if path is not None:
            try:
                with Image.open(path) as image:
                    return image.copy()
            except Exception:
                pass
        try:
            from PIL import ImageDraw

            image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            draw = ImageDraw.Draw(image)
            draw.ellipse((10, 10, 54, 54), fill=(255, 176, 64, 255))
            draw.ellipse((22, 18, 42, 38), fill=(255, 246, 214, 255))
            return image
        except Exception:
            return None

    def _start_tray(self) -> bool:
        """Поднять значок. ``False`` — трея нет, окно должно закрываться штатно."""
        try:
            import pystray
        except Exception:
            self._tray_icon = None
            return False
        image = self._tray_image()
        if image is None:
            self._tray_icon = None
            return False
        try:
            menu = pystray.Menu(
                pystray.MenuItem(lambda _item: i18n.tr("open"),
                                 lambda *_args: self._actions.put("open"),
                                 default=True),
                # callable — иначе pystray запоминает текст навсегда
                pystray.MenuItem(lambda _item: self._pause_text(),
                                 lambda *_args: self._actions.put("pause")),
                pystray.MenuItem(lambda _item: i18n.tr("exit"),
                                 lambda *_args: self._actions.put("exit")),
            )
            self._tray_icon = pystray.Icon(
                "Ambilight", image, i18n.tr("app_title"), menu)
            self._tray_icon.run_detached()
        except Exception:
            self._tray_icon = None
            return False
        return True

    def _stop_tray(self) -> None:
        icon = self._tray_icon
        self._tray_icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    def _start_hotkey(self) -> None:
        """Ctrl+Alt+P: очередь трея — потокобезопасный путь в Tk."""
        self._hotkey = Hotkey(lambda: self._actions.put("pause"),
                              log=lambda text: print(text))
        self._hotkey.start()

    def _stop_hotkey(self) -> None:
        hotkey = self._hotkey
        self._hotkey = None
        if hotkey is not None:
            try:
                hotkey.stop()
            except Exception:
                pass

    def _open_update(self) -> None:
        try:
            import webbrowser
            webbrowser.open(
                "https://github.com/trn2022v/ambilight-app/releases/latest")
        except Exception:
            pass

    def _maybe_check_updates(self) -> None:
        """Один запрос в сутки, в фоне; dev и выключенная галочка — молчим."""
        if not self.settings.check_updates:
            return
        if str(APP_VERSION).strip().lower() == "dev":
            return
        marker = self.log_path.parent / "update-checked.txt"
        try:
            if time.time() - marker.stat().st_mtime < 86400:
                return
        except OSError:
            pass
        threading.Thread(target=self._check_updates_worker, daemon=True,
                         name="ambilight-update").start()

    def _check_updates_worker(self) -> None:
        tag = None
        try:
            tag = updates.fetch_latest()
        except Exception:
            tag = None
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            (self.log_path.parent / "update-checked.txt").write_text(
                str(int(time.time())), encoding="utf-8")
        except OSError:
            pass
        if tag and updates.is_newer(tag, APP_VERSION):
            self._actions.put(("update",
                               str(tag).strip().lstrip("vV")))

    def _show_update(self, version: str) -> None:
        self.update_var.set(i18n.tr("update_available", version=version))
        self._fit_size()

    def diagnostics_payload(self) -> str:
        try:
            status = self.supervisor.status()
        except Exception as exc:
            status = {"state": "status unavailable", "error": str(exc)}
        return diagnostics_text(APP_VERSION, self.config_path, self.log_path,
                                status)

    def show_diagnostics(self) -> None:
        """Модальное окно диагностики; не должно ронять окно."""
        text = self.diagnostics_payload()
        top = tk.Toplevel(self.root)
        self._diagnostics_window = top
        top.title(i18n.tr("diagnostics"))
        top.configure(bg=PALETTE["bg"])
        top.transient(self.root)
        try:
            top.grab_set()
        except tk.TclError:
            pass
        body = tk.Text(top, wrap="word", width=72, height=18,
                       bg=PALETTE["control"], fg=PALETTE["text"],
                       insertbackground=PALETTE["text"], relief="flat",
                       highlightthickness=1,
                       highlightbackground=PALETTE["border"],
                       font=_font(9), padx=8, pady=8)
        body.insert("1.0", text)
        body.configure(state="disabled")
        body.pack(fill="both", expand=True, padx=10, pady=(10, 6))

        buttons = tk.Frame(top, bg=PALETTE["bg"])
        buttons.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(buttons, text=i18n.tr("open_folder"),
                   style="Card.TButton",
                   command=self._open_log_folder).pack(side="left")
        ttk.Button(buttons, text=i18n.tr("copy"), style="Card.TButton",
                   command=lambda: self._copy_diagnostics(text)).pack(
                       side="left", padx=(8, 0))
        ttk.Button(buttons, text="OK",
                   style="Accent.TButton",
                   command=top.destroy).pack(side="right")

    def _open_log_folder(self) -> None:
        try:
            import os
            os.startfile(str(self.log_path.parent))
        except Exception:
            pass

    def _copy_diagnostics(self, text: str) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
        except tk.TclError:
            pass

    def _drain_actions(self) -> None:
        self._actions_job = None
        while True:
            try:
                item = self._actions.get_nowait()
            except queue.Empty:
                break
            action, payload = item if isinstance(item, tuple) else (item, None)
            if action == "open":
                self.show()
            elif action == "pause":
                self.toggle_pause()
            elif action == "exit":
                self._quit()
                return
            elif action == "restart_done":
                self._restart_running = False
                if payload:
                    self._set_error(str(payload))
                if self._restart_pending and not self._quitting:
                    self._restart_pending = False
                    self._apply_live()
            elif action == "update":
                self._show_update(str(payload))
        self._actions_job = self._after(ACTION_POLL_MS, self._drain_actions)

    def show(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass
        self._fit_size()

    def hide(self) -> None:
        """Крестик сворачивает окно в трей, движок продолжает работать."""
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    def toggle_advanced(self) -> None:
        self._advanced_visible = not self._advanced_visible
        if self._advanced_visible:
            self.advanced_canvas.grid()
            self.advanced_scroll.grid()
            self._sync_advanced()
            self.advanced_button.configure(text="▾ " + i18n.tr("advanced"))
        else:
            self.advanced_canvas.grid_remove()
            self.advanced_scroll.grid_remove()
            self.advanced_button.configure(text="▸ " + i18n.tr("advanced"))
        self._fit_size()

    def _resize_advanced(self, event) -> None:
        try:
            self.advanced_canvas.itemconfigure(
                self._advanced_window, width=max(1, event.width))
        except tk.TclError:
            pass
        self._sync_advanced()

    def _sync_advanced(self) -> None:
        if not hasattr(self, "advanced_canvas"):
            return
        try:
            self.advanced_frame.update_idletasks()
            width = max(1, self.advanced_canvas.winfo_width())
            height = max(1, self.advanced_frame.winfo_reqheight())
            self.advanced_canvas.configure(
                scrollregion=(0, 0, width, height),
                height=ADVANCED_HEIGHT)
        except tk.TclError:
            pass

    def _scroll_advanced(self, event) -> None:
        try:
            self.advanced_canvas.yview_scroll(
                int(-event.delta / 120) or -1, "units")
        except (tk.TclError, AttributeError):
            pass

    def _fit_size(self) -> None:
        """Подогнать окно под реальный запрос содержимого.

        Сначала даём Tk разложить всё (включая footer и строку версии), затем
        синхронизируем карточки и меряем ``reqheight`` ещё раз. Высота
        ограничена 90 % экрана; «Дополнительно» уже скроллится, поэтому
        нижние кнопки не должны уезжать за край.
        """
        if self._quitting or self.root.state() == "withdrawn":
            return
        try:
            self.root.update_idletasks()
            for name in ("lamp_card", "backlight_card", "light_card"):
                card = getattr(self, name, None)
                if card is not None:
                    card.sync()
            self.root.update_idletasks()
            width = max(WINDOW_WIDTH, self.root.winfo_reqwidth())
            height = max(WINDOW_HEIGHT, self.root.winfo_reqheight())
            limit = max(200, int(self.root.winfo_screenheight()
                                 * WORKAREA_FRACTION))
            height = min(height, limit)
            size = (width, height)
            if size == self._last_fit:
                return
            self._last_fit = size
            self.root.geometry(f"{width}x{height}")
            # Ещё один проход после того, как оконный менеджер применил
            # геометрию: поздние <Configure> могут немного изменить запрос.
            if self._fit_job is not None:
                self._cancel(self._fit_job)
            self._fit_job = self._after(0, self._fit_size)
        except tk.TclError:
            pass

    # --- время жизни -----------------------------------------------------

    def _after(self, delay_ms: int, callback) -> str:
        holder: dict[str, str] = {}

        def run() -> None:
            self._jobs.discard(holder.get("id", ""))
            if not self._quitting:
                callback()

        job = self.root.after(delay_ms, run)
        holder["id"] = job
        self._jobs.add(job)
        return job

    def _cancel(self, job: str | None) -> None:
        if job is None:
            return
        self._jobs.discard(job)
        try:
            self.root.after_cancel(job)
        except tk.TclError:
            pass

    def _cancel_jobs(self) -> None:
        for job in list(self._jobs):
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        self._jobs.clear()
        self._restart_job = None
        self._discover_job = None
        self._status_job = None
        self._actions_job = None
        self._save_job = None
        self._schedule_job = None
        self._fit_job = None
        self._front_job = None
        self._front_retry_job = None

    def _fallback_without_tray(self) -> None:
        """Трея нет — крестик должен выходить, а ``--minimized`` не прятать окно."""
        self.minimized = False
        try:
            self.root.protocol("WM_DELETE_WINDOW", self._quit)
        except tk.TclError:
            pass

    def run(self) -> None:
        """Запустить движок/поиск, трей и главный цикл окна."""
        if not self._built:
            self.build()
        if not self._start_tray():
            self._fallback_without_tray()
        self._start_hotkey()
        self._actions_job = self._after(ACTION_POLL_MS, self._drain_actions)
        if self.settings.ip.strip():
            self._start_engine()
        elif self._first_run:
            self._discover_job = self._after(DISCOVER_DELAY_MS,
                                             self.start_discovery)
        self._status_job = self._after(STATUS_INTERVAL_MS, self._poll_status)
        self._poll_schedule()
        self._maybe_check_updates()
        if not self.minimized:
            self.show()
        self.root.mainloop()

    def _quit(self) -> None:
        """Выход: движок гасится (лампа в тёплый), затем окно и трей."""
        if self._quitting:
            return
        self._quitting = True
        self._flush_save()
        self._cancel_jobs()
        try:
            self.supervisor.shutdown()
        except Exception:
            pass
        self._stop_tray()
        self._stop_hotkey()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def destroy(self) -> None:
        """Закрыть окно без остановки движка (для тестов и повторного входа)."""
        self._quitting = True
        self._flush_save()
        self._cancel_jobs()
        self._stop_tray()
        self._stop_hotkey()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main(argv: list[str] | None = None) -> int:
    """Точка входа: ``--engine`` — движок, иначе окно."""
    _enable_dpi_awareness()
    arguments = list(sys.argv[1:] if argv is None else argv)
    if "--engine" in arguments:
        import ambilight

        return ambilight.main()

    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--minimized", action="store_true",
                        help="стартовать скрытым в трее")
    args, _unknown = parser.parse_known_args(arguments)

    i18n.set_language(i18n.detect_language())
    handle = single.acquire(single.MUTEX_NAME)
    if handle is None:
        focus_existing(i18n.tr("app_title"))
        return 0
    try:
        # До первого запуска движка: старый скрипт держит UDP-сессию лампы.
        # Повторный запуск сюда не доходит (мьютекс выше), а после первого
        # прохода миграция видит свой маркер и ничего не делает.
        migrate.run(migrate.app_dir(), migrate.startup_dir())
        instance = AmbilightApp(minimized=args.minimized)
        try:
            instance.build()
            instance.run()
        finally:
            instance.destroy()
    finally:
        single.release(handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
