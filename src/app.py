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
from pathlib import Path
from tkinter import ttk

import autostart
import discover
import i18n
import migrate
import paths
import single
from settings import Settings
from supervisor import Supervisor

STATUS_INTERVAL_MS = 2000
DISCOVER_DELAY_MS = 1500
DISCOVER_POLL_MS = 200
ACTION_POLL_MS = 200
RESTART_DELAY_MS = 400
SAVE_DELAY_MS = 300
REDISCOVER_AFTER = 30.0
WINDOW_WIDTH = 380
WINDOW_HEIGHT = 420
ZONE_WRAP = WINDOW_WIDTH - 40
ICON_PATH = Path(__file__).resolve().parent.parent / "assets" / "icon.ico"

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
        self.minimized = minimized
        self.settings = _load_settings(self.config_path)
        if self.settings.language:
            i18n.set_language(self.settings.language)
        self.supervisor = Supervisor(
            engine_cmd or _engine_command(), self.config_path, self.log_path,
            self.status_path, self.pause_path)

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(i18n.tr("app_title"))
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
        self._error: str | None = None
        self._zone_labels: dict[int, ttk.Label] = {}
        self._discovering = False
        self.discovery_done = True
        self._discovery_result: tuple[list[discover.Lamp], str | None] = ([], None)
        self._actions: queue.Queue[object] = queue.Queue()
        self._tray_icon = None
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
        self.mode_var = tk.StringVar(value=self.settings.mode)
        self.fps_var = tk.IntVar(value=self.settings.fps)
        self.min_bright_var = tk.IntVar(value=self.settings.min_bright)
        self.shutdown_var = tk.StringVar()
        self.autostart_var = tk.BooleanVar(value=self.settings.autostart)
        self.manual_var = tk.StringVar()
        self.hint_var = tk.StringVar()
        self._shutdown_to_text = {
            "all": i18n.tr("shutdown_all"),
            "rear": i18n.tr("shutdown_rear"),
        }
        self._text_to_shutdown = {text: value
                                  for value, text in self._shutdown_to_text.items()}

    def _build_widgets(self) -> None:
        outer = ttk.Frame(self.root, padding=10)
        outer.grid(row=0, column=0, sticky="nsew")
        self.root.columnconfigure(0, weight=1)

        lamp = ttk.Frame(outer)
        lamp.grid(row=0, column=0, sticky="ew")
        lamp.columnconfigure(0, weight=1)
        ttk.Label(lamp, textvariable=self.lamp_var, anchor="w").grid(
            row=0, column=0, sticky="ew")
        self.find_button = ttk.Button(lamp, text=i18n.tr("find"),
                                      command=self.start_discovery)
        self.find_button.grid(row=0, column=1, padx=(6, 0))

        self.manual_frame = ttk.Frame(outer)
        ttk.Label(self.manual_frame, text=i18n.tr("manual_ip")).grid(
            row=0, column=0, sticky="w")
        self.manual_entry = ttk.Entry(self.manual_frame, textvariable=self.manual_var,
                                      width=16)
        self.manual_entry.grid(row=0, column=1, sticky="ew", padx=(4, 4))
        self.manual_frame.columnconfigure(1, weight=1)
        self.manual_entry.bind("<Return>", lambda _event: self._submit_manual_ip())
        ttk.Button(self.manual_frame, text="OK",
                   command=self._submit_manual_ip).grid(row=0, column=2)

        self.hint_label = ttk.Label(outer, textvariable=self.hint_var,
                                    wraplength=WINDOW_WIDTH - 30)
        self.hint_label.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        self.hint_var.trace_add("write", self._hint_changed)

        status = ttk.Frame(outer)
        status.grid(row=3, column=0, sticky="ew", pady=(4, 4))
        status.columnconfigure(0, weight=1)
        ttk.Label(status, textvariable=self.status_var, anchor="w").grid(
            row=0, column=0, sticky="ew")
        self.restart_button = ttk.Button(status, text=i18n.tr("restart"),
                                         command=self._restart_engine_now)
        self.restart_button.grid(row=0, column=1)
        self.restart_button.grid_remove()

        zones = ttk.Frame(outer)
        zones.grid(row=4, column=0, sticky="ew", pady=(0, 6))
        zones.columnconfigure(0, weight=1)
        ttk.Label(zones, text=i18n.tr("zones")).grid(row=0, column=0, sticky="w")
        self.zone_radio_1 = self._zone_radio(
            zones, 1, i18n.tr("zones_1"), 1)
        self.zone_radio_3 = self._zone_radio(
            zones, 2, i18n.tr("zones_3"), 3)
        ttk.Label(zones, textvariable=self.zone_note_var,
                  wraplength=WINDOW_WIDTH - 30).grid(
            row=3, column=0, sticky="w", pady=(2, 0))

        scales = ttk.Frame(outer)
        scales.grid(row=5, column=0, sticky="ew")
        self.bright_scale = self._scale_row(
            scales, 0, i18n.tr("brightness"), self.bright_var, 0, 100, 1,
            self.bright_value_var)
        self.sat_scale = self._scale_row(
            scales, 1, i18n.tr("saturation"), self.sat_var, 1.0, 2.5, 0.1,
            self.sat_value_var)
        self.top_scale = self._scale_row(
            scales, 2, i18n.tr("strip"), self.top_var, 0.05, 1.0, 0.01,
            self.top_value_var)

        self.advanced_button = ttk.Button(
            outer, text="▸ " + i18n.tr("advanced"), command=self.toggle_advanced)
        self.advanced_button.grid(row=6, column=0, sticky="w", pady=(6, 2))

        self.advanced_frame = ttk.Frame(outer)
        self.advanced_frame.grid(row=7, column=0, sticky="ew")
        self.mode_combo = self._combo(
            self.advanced_frame, 0, 0, i18n.tr("mode"), self.mode_var,
            ("top", "average", "edge"), 8)
        ttk.Label(self.advanced_frame, text=i18n.tr("zones")).grid(
            row=0, column=2, sticky="w", padx=(8, 2))
        self.zones_spin = ttk.Spinbox(
            self.advanced_frame, from_=1, to=4, width=4,
            textvariable=self.zones_var)
        self.zones_spin.grid(row=0, column=3, sticky="w")
        ttk.Label(self.advanced_frame, text=i18n.tr("fps")).grid(
            row=0, column=4, sticky="w", padx=(8, 2))
        self.fps_spin = ttk.Spinbox(
            self.advanced_frame, from_=5, to=60, width=4,
            textvariable=self.fps_var)
        self.fps_spin.grid(row=0, column=5, sticky="w")

        ttk.Label(self.advanced_frame, text=i18n.tr("min_bright")).grid(
            row=1, column=0, sticky="w", pady=(4, 0))
        self.min_bright_spin = ttk.Spinbox(
            self.advanced_frame, from_=0, to=50, width=4,
            textvariable=self.min_bright_var)
        self.min_bright_spin.grid(row=1, column=1, sticky="w", pady=(4, 0))
        ttk.Label(self.advanced_frame, text=i18n.tr("shutdown")).grid(
            row=1, column=2, columnspan=2, sticky="w", pady=(4, 0))
        self.shutdown_combo = ttk.Combobox(
            self.advanced_frame, textvariable=self.shutdown_var,
            values=(self._shutdown_to_text["all"],
                    self._shutdown_to_text["rear"]),
            state="readonly", width=15)
        self.shutdown_combo.grid(row=1, column=4, columnspan=2, sticky="w",
                                 pady=(4, 0))
        self.advanced_frame.grid_remove()
        self._bind_advanced()

        bottom = ttk.Frame(outer)
        bottom.grid(row=8, column=0, sticky="ew", pady=(8, 0))
        self.pause_button = ttk.Button(bottom, command=self.toggle_pause)
        self.pause_button.grid(row=0, column=0)
        self.autostart_check = ttk.Checkbutton(
            bottom, text=i18n.tr("autostart"), variable=self.autostart_var,
            command=self._on_autostart)
        self.autostart_check.grid(row=0, column=1, padx=(10, 0), sticky="w")

    def _zone_radio(self, parent, row: int, text: str, value: int):
        """Радиокнопка зон: текст в обёртке, чтобы не уезжал за край.

        У ``ttk.Radiobutton`` в Tk 8.6 нет ``wraplength``, поэтому сама
        кнопка — только кружок, а подпись — отдельный ``ttk.Label`` с
        переносом; клик по подписи выбирает значение.
        """
        radio = ttk.Radiobutton(parent, value=value, variable=self.zones_var)
        radio.grid(row=row, column=0, sticky="nw", pady=(2, 0))
        label = ttk.Label(parent, text=text, wraplength=ZONE_WRAP,
                          justify="left")
        label.grid(row=row, column=0, sticky="w", padx=(22, 0), pady=(2, 0))
        label.bind("<Button-1>", lambda _event, v=value: self.zones_var.set(v))
        self._zone_labels[value] = label
        return radio

    def _scale_row(self, parent, row: int, label: str, variable,
                   low: float, high: float, step: float,
                   value_var: tk.StringVar):
        ttk.Label(parent, text=label, width=13, anchor="w").grid(
            row=row, column=0, sticky="w")
        scale = tk.Scale(parent, orient=tk.HORIZONTAL, from_=low, to=high,
                         resolution=step, showvalue=False, length=150,
                         highlightthickness=0, borderwidth=0,
                         variable=variable, command=self._on_change)
        scale.grid(row=row, column=1, sticky="ew", padx=(4, 6))
        ttk.Label(parent, textvariable=value_var, width=6, anchor="e").grid(
            row=row, column=2, sticky="e")
        parent.columnconfigure(1, weight=1)
        return scale

    def _combo(self, parent, row: int, column: int, label: str, variable,
               values, width: int):
        ttk.Label(parent, text=label).grid(row=row, column=column, sticky="w")
        combo = ttk.Combobox(parent, textvariable=variable, values=values,
                             state="readonly", width=width)
        combo.grid(row=row, column=column + 1, sticky="w", padx=(2, 0))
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
        self._build_widgets()
        self.apply(self.settings)
        for variable in (self.zones_var, self.bright_var, self.sat_var,
                         self.top_var, self.mode_var, self.fps_var,
                         self.min_bright_var, self.shutdown_var):
            variable.trace_add("write", self._on_change)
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
            saturation=self._float_value(self.sat_var, self.settings.saturation),
            top=self._float_value(self.top_var, self.settings.top),
            mode=self.mode_var.get() or self.settings.mode,
            fps=self._int_value(self.fps_var, self.settings.fps),
            min_bright=self._int_value(self.min_bright_var,
                                       self.settings.min_bright),
            shutdown=self._text_to_shutdown.get(self.shutdown_var.get(),
                                                self.settings.shutdown),
            autostart=bool(self.autostart_var.get()),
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
        self._save()

    def _on_change(self, *_args) -> None:
        if self._building or self._quitting or not self._built:
            return
        self._clear_error()
        self.settings = self._collect_settings().clamp()
        self._refresh_zone_note()
        self._refresh_value_labels()
        self._schedule_save()
        if self.supervisor.is_running():
            self._schedule_restart()

    def _refresh_zone_note(self) -> None:
        zones = self._int_value(self.zones_var, self.settings.zones)
        note_settings = Settings.from_dict(
            {**self.settings.to_dict(), "zones": zones})
        key = note_settings.zones_label()
        # Для 1 и 3 текст уже стоит в самой радиокнопке — второй раз не пишем;
        # заметка нужна только для импортированного «своего» числа зон.
        self.zone_note_var.set(i18n.tr(key) if key == "zones_custom" else "")

    def _refresh_value_labels(self) -> None:
        bright = self._int_value(self.bright_var, self.settings.bright)
        saturation = self._float_value(self.sat_var, self.settings.saturation)
        top = self._float_value(self.top_var, self.settings.top)
        self.bright_value_var.set(f"{bright}%")
        self.sat_value_var.set(f"{saturation:.1f}")
        self.top_value_var.set(f"{round(top * 100)}%")

    def _hint_changed(self, *_args) -> None:
        if self._quitting:
            return
        if self.hint_var.get():
            self.hint_label.grid()
        else:
            self.hint_label.grid_remove()
        self._fit_size()

    def _set_error(self, text: str) -> None:
        """Показать текст ошибки, переживающий следующий опрос статуса."""
        self._error = text or i18n.tr("not_found")
        if hasattr(self, "status_var"):
            self.status_var.set(self._error)

    def _clear_error(self) -> None:
        """Ошибка снимается только явным действием пользователя."""
        self._error = None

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

    def _update_pause_ui(self) -> None:
        if hasattr(self, "pause_button"):
            self.pause_button.configure(text=self._pause_text())
        if self._tray_icon is not None:
            try:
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
                self.hint_var.set("")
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
        self.hint_var.set(i18n.tr("lan_hint"))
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
            self.status_var.set(self._error)   # ошибка ждёт действия человека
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
        self.hint_var.set("")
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
                self.hint_var.set(i18n.tr("lan_hint"))
                self._show_manual_entry()
            elif len(lamps) == 1:
                self._use_lamp(lamps[0])
            else:
                self.hint_var.set(i18n.tr("found_many"))
                self._show_lamp_list(lamps)
        finally:
            self._fit_size()

    def _show_manual_entry(self) -> None:
        self.manual_frame.grid(row=1, column=0, sticky="ew", pady=(4, 0))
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
        self.hint_var.set("")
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
            self.hint_var.set(i18n.tr("non_lamp_warning"))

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
                pystray.MenuItem(i18n.tr("open"),
                                 lambda *_args: self._actions.put("open"),
                                 default=True),
                # callable — иначе pystray запоминает текст навсегда
                pystray.MenuItem(lambda _item: self._pause_text(),
                                 lambda *_args: self._actions.put("pause")),
                pystray.MenuItem(i18n.tr("exit"),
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
            self.advanced_frame.grid()
            self.advanced_button.configure(text="▾ " + i18n.tr("advanced"))
        else:
            self.advanced_frame.grid_remove()
            self.advanced_button.configure(text="▸ " + i18n.tr("advanced"))
        self._fit_size()

    def _fit_size(self) -> None:
        """Подогнать окно под содержимое — и по ширине, и по высоте.

        При 125 % подписи зон и кнопка «Найти» не влезают в 380 px, поэтому
        ширина тоже берётся не меньше запрошенной виджетами, а не жёстко 380.
        """
        if self._quitting or self.root.state() == "withdrawn":
            return
        try:
            self.root.update_idletasks()
            width = max(WINDOW_WIDTH, self.root.winfo_reqwidth())
            height = max(WINDOW_HEIGHT, self.root.winfo_reqheight())
            self.root.geometry(f"{width}x{height}")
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
        self._actions_job = self._after(ACTION_POLL_MS, self._drain_actions)
        if self.settings.ip.strip():
            self._start_engine()
        elif self._first_run:
            self._discover_job = self._after(DISCOVER_DELAY_MS,
                                             self.start_discovery)
        self._status_job = self._after(STATUS_INTERVAL_MS, self._poll_status)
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
