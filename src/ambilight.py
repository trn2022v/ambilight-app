# -*- coding: utf-8 -*-
"""
Ambilight для Yeelight Screen Light Bar Pro (lamp15 / YLTD003).

Цвета идут по UDP-сессии (порт 55444) — так же, как в Razer Chroma:
без квоты, 15 кадров в секунду. Основной белый свет не трогается.
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import socket
import sys
import threading
import time
import traceback

import mss
import numpy as np
from mss.exception import ScreenShotError

import paths

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
PIDFILE = os.path.join(HERE, "ambilight.pid")
ERROR_LOG = os.path.join(HERE, "ambilight-error.log")
LOG = None                      # --log: сюда же дублируются сообщения
LOG_MAX = 1024 * 1024           # ротация: 1 МБ, как в спеке
TCP_PORT = 55443
UDP_PORT = 55444
WARM = 0xFFD6AA

# Передний свет: файл читается раз в 200 мс, команды — не чаще раза в секунду.
FRONT_POLL = 0.2
# TCP-квота лампы ~60 команд/мин: передний свет идёт по TCP, поэтому между
# его командами держим ~1 с. Цветовой поток при живой UDP-сессии TCP не
# трогает, так что бюджет почти весь принадлежит переднему свету.
FRONT_GAP = 1.0
FRONT_BRIGHT_RANGE = (1, 100)
FRONT_CT_RANGE = (2700, 6500)
# Проверка после команды: свойство и допустимое расхождение.
FRONT_READBACK = {"set_bright": ("bright", 0), "set_ct_abx": ("ct", 100)}

# Заблокированный/выключенный рабочий стол: ждём до 10 с, но движок живёт.
SCREEN_ERROR_AFTER = 10.0
SCREEN_UNAVAILABLE = "экран недоступен"

# Насколько крупным должен быть визуальный скачок, чтобы разбудить fps_idle.
PACING_WAKE_DELTA = 128


try:  # when started in background stdout may be cp1251 or absent
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def jline(obj):
    return (json.dumps(obj, separators=(",", ":")) + "\r\n").encode()


def _rotate(path):
    """Дешёвая ротация: большой файл уезжает в <имя>.1, старая .1 пропадает."""
    if not path:
        return
    try:
        if os.path.getsize(path) > LOG_MAX:
            os.replace(path, path + ".1")
    except OSError:
        pass


def error_log_for(log_path):
    """Лог падений — рядом с --log: под onefile HERE указывает во temp."""
    if not log_path:
        return ERROR_LOG
    return os.path.join(os.path.dirname(os.path.abspath(log_path)), "ambilight-error.log")


def _say(text):
    """Печать, которая не падает без stdout.

    В собранном `--windowed` exe `sys.stdout is None`, и обычный print
    бросает AttributeError — движок умирал бы на первом же сообщении.
    Если передан `--log`, тот же текст пишется в файл.
    """
    if sys.stdout is not None:
        try:
            print(text)
        except Exception:
            pass
    if LOG:
        _rotate(LOG)
        try:
            with open(LOG, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
        except OSError:
            pass


def _log_crash(exc_type, exc, tb):
    """Падение должно оставлять след.

    При автозапуске из Startup у pythonw нет stdout, поэтому traceback
    раньше пропадал целиком — скрипт просто тихо исчезал. Но в консоли
    traceback должен остаться на экране: иначе падение выглядит как
    штатная остановка.
    """
    paths = [ERROR_LOG] + ([LOG] if LOG and LOG != ERROR_LOG else [])
    for path in paths:
        _rotate(path)
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n=== %s ===\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
                traceback.print_exception(exc_type, exc, tb, file=f)
        except OSError:
            pass
    if sys.stderr is not None:
        try:
            sys.__excepthook__(exc_type, exc, tb)
        except Exception:
            pass


sys.excepthook = _log_crash


# ---------- ловим выключение компьютера ----------
_shutdown = {"hwnd": None, "proc": None, "thread": None}


_shutting_down = False


def start_shutdown_watcher(on_shutdown):
    """Скрытое окно, которое получает WM_QUERYENDSESSION при выключении ПК.

    Окно и цикл сообщений должны жить в одном потоке — иначе сообщения
    уходят в очередь другого потока и не обрабатываются.
    """
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                    ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                    ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]

    class MSG(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("message", wt.UINT), ("wParam", wt.WPARAM),
                    ("lParam", wt.LPARAM), ("time", wt.DWORD), ("pt", wt.POINT)]

    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    kernel32.GetModuleHandleW.restype = wt.HMODULE
    user32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.CreateWindowExW.restype = wt.HWND
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]

    def wndproc(hwnd, msg, wparam, lparam):
        if msg in (0x0011, 0x0016):          # WM_QUERYENDSESSION / WM_ENDSESSION
            threading.Thread(target=on_shutdown, daemon=True).start()
            return 1 if msg == 0x0011 else 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    ready = threading.Event()

    def worker():
        proc = WNDPROC(wndproc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = proc
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.lpszClassName = "AmbilightShutdownWatcher"
        user32.RegisterClassW(ctypes.byref(wc))
        hwnd = user32.CreateWindowExW(0, wc.lpszClassName, "watcher", 0, 0, 0, 0, 0,
                                      None, None, wc.hInstance, None)
        _shutdown.update(hwnd=hwnd, proc=proc)
        ready.set()

        m = MSG()
        while user32.GetMessageW(ctypes.byref(m), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(m))
            user32.DispatchMessageW(ctypes.byref(m))

    threading.Thread(target=worker, daemon=True).start()
    ready.wait(3)
    return _shutdown.get("hwnd")


def _fire(ip, method, params, timeout=1.0):
    """Одна команда по TCP отдельным сокетом — без общего состояния."""
    try:
        s = socket.create_connection((ip, TCP_PORT), timeout=timeout)
    except OSError:
        return False
    try:
        s.settimeout(timeout)
        s.sendall(jline({"id": 1, "method": method, "params": params}))
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


def shutdown_off(ip, udp=None, tcp=None, both=True):
    """Гасим лампу: закрываем UDP-сессию, затем командуем по TCP."""
    global _shutting_down
    _shutting_down = True

    # пока жива UDP-сессия, TCP игнорируется — закрываем и даём лампе отпустить
    try:
        if udp is not None:
            udp.close()
    except Exception:
        pass
    try:
        if tcp is not None:
            tcp.close()
    except Exception:
        pass
    time.sleep(0.5)

    # мягко: одно соединение, две команды, пауза — иначе лампа уходит в блокировку
    for _ in range(3):
        try:
            s = socket.create_connection((ip, TCP_PORT), timeout=2)
        except OSError:
            time.sleep(0.7)
            continue
        try:
            s.settimeout(1.5)
            s.sendall(jline({"id": 1, "method": "bg_set_power", "params": ["off", "sudden", 0]}))
            if both:
                s.sendall(jline({"id": 2, "method": "set_power", "params": ["off", "sudden", 0]}))
        except OSError:
            pass
        finally:
            try:
                s.close()
            except OSError:
                pass
        time.sleep(0.8)


# ---------- TCP: команды и состояние ----------
class Tcp:
    def __init__(self, ip):
        self.ip = ip
        self.mid = 1
        self.sock = None
        # лампа может быть выключена на момент старта: не падаем, а
        # подключаемся по первой команде
        try:
            self._connect()
        except OSError:
            pass

    def _connect(self):
        self.sock = socket.create_connection((self.ip, TCP_PORT), timeout=3)
        self.sock.setblocking(False)
        return self.sock

    def drain(self):
        if self.sock is None:
            return
        try:
            while True:
                if not self.sock.recv(16384):
                    break
        except (BlockingIOError, OSError):
            pass

    def cmd(self, method, params):
        self.mid += 1
        data = jline({"id": self.mid, "method": method, "params": params})
        for attempt in (0, 1):
            if self.sock is None:
                try:
                    self._connect()
                except OSError:
                    return False
            try:
                self.drain()
                self.sock.setblocking(True)
                self.sock.settimeout(1.5)
                self.sock.sendall(data)
                return True
            except OSError:
                try:
                    self.sock.close()
                except OSError:
                    pass
                self.sock = None
            finally:
                if self.sock is not None:
                    try:
                        self.sock.setblocking(False)
                    except OSError:
                        pass
        return False

    def close(self):
        try:
            if self.sock is not None:
                self.sock.close()
        except OSError:
            pass


# ---------- UDP: поток без квоты ----------
class Udp:
    """Сессия как у Chroma: udp_sess_new -> token -> поток bg_set_scene."""

    def __init__(self, ip):
        self.addr = (ip, UDP_PORT)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(2.5)
        self.token = None
        self.mid = 1
        self.last_keepalive = 0.0
        self.pending = False
        self.pending_since = 0.0
        self.fail_since = 0.0
        self.open()

    def open(self, timeout=3.0):
        self.mid += 1
        try:
            self.sock.sendto(jline({"id": self.mid, "method": "udp_sess_new", "params": []}),
                             self.addr)
        except OSError:
            # сеть ещё не поднялась (например, старт раньше Wi-Fi) — не падаем
            self.token = None
            return False
        self.sock.settimeout(timeout)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, _ = self.sock.recvfrom(4096)
            except OSError:
                # socket.timeout — лампа молчит; 10054 — ICMP «порт закрыт».
                # И то и другое значит «сессии нет», а не «упасть».
                break
            try:
                obj = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                continue
            token = obj.get("params", {}).get("token")
            if token:
                self.token = token
                self.pending = False
                self.keepalive()
                return True
        self.token = None
        return False

    def request(self):
        """Попросить новую сессию, не дожидаясь ответа (цикл не встаёт)."""
        self.mid += 1
        try:
            self.sock.sendto(jline({"id": self.mid, "method": "udp_sess_new", "params": []}),
                             self.addr)
        except OSError:
            return False
        self.pending = True
        self.pending_since = time.time()
        return True

    def poll(self):
        """Неблокирующе проверить, не пришёл ли токен.

        Лампа может ответить и через несколько секунд — ждать её внутри
        кадра нельзя, поэтому ответ забираем по одному recvfrom за кадр.
        """
        if not self.pending:
            return False
        got = False
        try:
            self.sock.setblocking(False)
            while True:
                try:
                    data, _ = self.sock.recvfrom(4096)
                except (BlockingIOError, OSError):
                    break
                try:
                    obj = json.loads(data.decode("utf-8", "replace"))
                except ValueError:
                    continue
                token = obj.get("params", {}).get("token")
                if token:
                    self.token = token
                    self.pending = False
                    self.keepalive()
                    got = True
                    break
        finally:
            try:
                self.sock.setblocking(True)
                self.sock.settimeout(2.5)
            except OSError:
                self.pending = False
        if not got and time.time() - self.pending_since > 30.0:
            self.pending = False          # лампа молчит — новую попытку по таймеру
        return got

    def reopen(self):
        """Поднять сессию заново, не блокируя рабочий цикл.

        Сокет пересоздаём всегда: лампа игнорирует udp_sess_new с порта,
        за которым уже числится сессия, и отпускает старую только по таймауту.
        """
        self.token = None
        try:
            self.sock.close()
        except OSError:
            pass
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(2.5)
        return self.request()

    def _send(self, method, params):
        if _shutting_down:
            return False
        self.mid += 1
        packet = jline({"id": self.mid, "method": method,
                        "params": params, "token": self.token})
        try:
            self.sock.sendto(packet, self.addr)
            self.fail_since = 0.0
            return True
        except OSError:
            # сеть отвалилась (WinError 10051 и подобные). Сессию сразу не
            # выбрасываем: короткий сбой проходит сам, а токен на лампе ещё
            # жив. Если ошибки идут дольше 3 с, main попросит новую сессию.
            if not self.fail_since:
                self.fail_since = time.time()
            return False

    def frame(self, r, g, b, bright):
        rgb = (int(r) << 16) | (int(g) << 8) | int(b)
        ok = self._send("bg_set_scene", ["color", rgb, int(bright)])
        if time.time() - self.last_keepalive > 9:
            self.keepalive()
        return ok

    def sides(self, left, right):
        self.segments([left, right])

    def segments(self, colors):
        """Левая, средняя, правая… — столько цветов, сколько зон."""
        return self._send("set_segment_rgb",
                          [(int(c[0]) << 16) | (int(c[1]) << 8) | int(c[2]) for c in colors])

    def bright(self, value):
        return self._send("bg_set_bright", [int(value), "sudden", 0])

    def power(self, on=True):
        return self._send("bg_set_power", ["on" if on else "off", "sudden", 0])

    def keepalive(self):
        self.last_keepalive = time.time()
        return self._send("udp_sess_keep_alive", ["keeplive_interval", "10"])

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ---------- цвет ----------
def _sel(small, rows, cols, mask=None):
    """Пиксели зоны как плоский массив BGR.

    Обычные зоны — прямоугольник срезом (дешевле булевой маски), края —
    булева маска: «рамка» не описывается прямоугольником.
    """
    if mask is not None:
        sel = small[mask]
        if sel.size == 0:
            sel = small
        return sel[:, :3].astype(np.float32)          # BGR
    sel = small[rows[0]:rows[1], cols[0]:cols[1]]
    if sel.size == 0:
        sel = small
    return sel.reshape(-1, 4)[:, :3].astype(np.float32)          # BGR


def _mean_rgb(small, rows, cols, mask=None):
    """Средний цвет — только для оценки яркости."""
    bgr = _sel(small, rows, cols, mask)
    lin = np.power(bgr / 255.0, 2.2)
    rgb = np.power(lin.mean(axis=0), 1 / 2.2)[::-1] * 255.0
    return rgb


def _mean_luma(stats, rows, cols, mask=None):
    bgr = _take(stats[0], rows, cols, mask).reshape(-1, 3)
    if bgr.size == 0:
        return 0.0
    return 0.114 * bgr[:, 0].mean() + 0.587 * bgr[:, 1].mean() + 0.0722 * bgr[:, 2].mean()


def _frame_stats(small):
    """Всё, что не зависит от зон, считается один раз на кадр.

    Раньше max/min/насыщенность/оттенок пересчитывались для каждой зоны
    заново — по одним и тем же пикселям, три раза.
    """
    bgr = small[..., :3].astype(np.float32)          # BGR, (h, w, 3)
    b, g, r = bgr[..., 0], bgr[..., 1], bgr[..., 2]
    # max/min по последней оси у numpy медленные (reduce по 3 элементам);
    # два элементных максимума дают те же числа в разы дешевле
    mx = np.maximum(np.maximum(b, g), r)
    mn = np.minimum(np.minimum(b, g), r)
    diff = mx - mn
    sat = np.where(mx > 0, diff / np.maximum(mx, 1.0), 0.0)
    vivid = (mx > 30) & (sat > 0.25)

    h = np.zeros_like(mx)
    m = diff > 0
    i1 = m & (mx == r)
    h[i1] = ((g[i1] - b[i1]) / diff[i1]) % 6
    i2 = m & (mx == g) & ~i1
    h[i2] = (b[i2] - r[i2]) / diff[i2] + 2
    i3 = m & (mx == b) & ~i1 & ~i2
    h[i3] = (r[i3] - g[i3]) / diff[i3] + 4
    h *= 60.0

    return bgr, vivid, sat * mx, (h // 10).astype(np.int16) % 36


def _take(arr, rows, cols, mask):
    if mask is not None:
        sel = arr[mask]
    else:
        sel = arr[rows[0]:rows[1], cols[0]:cols[1]]
    if sel.size == 0:
        sel = arr
    return sel


def _dominant_rgb(stats, rows, cols, mask=None):
    """Самый выраженный цвет зоны, без смешивания в серо-бурое.

    Берём только насыщенные и не тёмные пиксели, строим гистограмму оттенка
    и возвращаем средний цвет самого частого оттенка. Если таких пикселей
    почти нет — зона считается тёмной.
    """
    bgr_all, vivid_all, w_all, bins_all = stats
    bgr = _take(bgr_all, rows, cols, mask).reshape(-1, 3)
    vivid = _take(vivid_all, rows, cols, mask).reshape(-1)
    if bgr.size == 0:
        return np.zeros(3)

    frac = float(vivid.mean()) if vivid.size else 0.0
    if vivid.sum() < 5 or frac < 0.004:
        return np.zeros(3)

    w = _take(w_all, rows, cols, mask).reshape(-1)
    bins = _take(bins_all, rows, cols, mask).reshape(-1)

    wv = w[vivid]
    hist = np.bincount(bins[vivid], weights=wv, minlength=36)
    peak = int(hist.argmax())
    in_peak = bins[vivid] == peak
    ww = wv[in_peak]
    col_bgr = (bgr[vivid][in_peak] * ww[:, None]).sum(axis=0) / ww.sum()
    rgb = col_bgr[::-1]
    # чем меньше «живых» пикселей, тем темнее зона
    return rgb * (frac ** 0.5)


_PLAN_CACHE = {}


def _build_plan(monitor, mode, top_frac, zones):
    """Геометрия кадра считается один раз, а не каждый кадр.

    Зона — это (строки, колонки, маска). Для обычных режимов хватает среза,
    для "edge" нужна маска: «рамка» прямоугольником не описывается.
    """
    region = monitor
    if mode == "top":
        region = {"top": monitor["top"], "left": monitor["left"],
                  "width": monitor["width"],
                  "height": max(1, int(monitor["height"] * top_frac))}

    h2 = (int(region["height"]) + 7) // 8
    w2 = (int(region["width"]) + 7) // 8
    full = ((0, h2), (0, w2))

    if mode == "edge":
        by, bx = max(1, h2 // 6), max(1, w2 // 6)
        base = np.ones((h2, w2), dtype=bool)
        base[by:h2 - by, bx:w2 - bx] = False
        if zones <= 1:
            return region, [full + (base,)]
        rects = []
        for i in range(zones):
            x0 = int(w2 * i / zones)
            x1 = int(w2 * (i + 1) / zones)
            m = base.copy()
            m[:, :x0] = False
            m[:, x1:] = False
            if m.sum() < 10:
                m = base
            rects.append(full + (m,))
        return region, rects

    if zones <= 1:
        return region, [full + (None,)]

    rects = []
    for i in range(zones):
        x0 = int(w2 * i / zones)
        x1 = int(w2 * (i + 1) / zones)
        if (x1 - x0) * h2 < 10:
            rects.append(full + (None,))
        else:
            rects.append(((0, h2), (x0, x1), None))
    return region, rects


def grab_zones(sct, monitor, mode, top_frac, zones):
    key = (monitor.get("left"), monitor.get("top"), monitor.get("width"),
           monitor.get("height"), mode, round(float(top_frac), 4), int(zones))
    plan = _PLAN_CACHE.get(key)
    if plan is None:
        plan = _build_plan(monitor, mode, top_frac, zones)
        _PLAN_CACHE[key] = plan
    region, rects = plan

    try:
        shot = sct.grab(region)
    except (ScreenShotError, OSError):
        # Нет рабочего стола: сессия заблокирована, экран выключен или
        # приложение стартовало до появления десктопа. Это штатное
        # состояние, а не падение движка — кадр пропускаем.
        return None
    arr = np.frombuffer(shot.raw, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    small = arr[::8, ::8]

    stats = _frame_stats(small)
    cols, lums = [], []
    for rows, zcols, mask in rects:
        cols.append(_dominant_rgb(stats, rows, zcols, mask))
        lums.append(_mean_luma(stats, rows, zcols, mask))
    return cols, lums


def luma(c):
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def boost(c, k):
    mx, mn = max(c), min(c)
    if mx <= 0:
        return c
    sat = (mx - mn) / mx
    if sat < 1e-3:
        return c
    mid = (mx + mn) / 2
    scale = min(1.0, sat * k) / sat
    return [mid + (x - mid) * scale for x in c]


def clamp(c):
    return [min(255, max(0, int(x))) for x in c]


def scale_ratio(cols):
    """Самая яркая зона — 255, тёмная остаётся тёмной, вплоть до нуля."""
    mx = max((max(c) for c in cols), default=0)
    if mx < 8:
        return [[0, 0, 0] for _ in cols]
    return [[max(0, min(255, int(x * 255.0 / mx))) for x in c] for c in cols]


def level(c, bright_max, min_bright):
    return max(min_bright, int(bright_max * (0.2 + 0.8 * luma(c) / 255.0)))


# ---------- передний свет ----------
def _front_int(value, low, high):
    """Целое в допустимых границах; ``None`` для мусора и bool."""
    if isinstance(value, bool):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return max(low, min(high, number))


def read_front(path):
    """Прочитать ``{"bright": int, "ct": int}``; ``None`` — файла нет/битый.

    Ошибки здесь штатные: окно могло ещё не записать файл, а запись могла
    совпасть с чтением. Ни одна из них не должна трогать цветовой цикл.
    """
    if not path:
        return None
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    bright = _front_int(data.get("bright"), *FRONT_BRIGHT_RANGE)
    ct = _front_int(data.get("ct"), *FRONT_CT_RANGE)
    if bright is None or ct is None:
        return None
    on = data.get("on")
    return bright, ct, (on if isinstance(on, bool) else None)


class FrontTcp:
    """Одно TCP-соединение для команд переднего света (у лампы один слот).

    Соединение живёт, пока идут команды; после паузы ``idle()`` отпускает
    сокет, иначе даже ручной ``get_prop`` не сможет подключиться. Каждая
    команда читает ответ до нужного ``id`` — это проверка живости: запись в
    полузакрытый сокет ошибки не даёт. При сбое/таймауте сокет закрывается,
    делается ровно один повтор с новым соединением; дальше — молча ``False``.

    Команда считается применённой только после чтения значения обратно тем же
    сокетом: лампа может ответить без ``error`` и молча не применить команду,
    если в этот момент обрабатывала цветовой кадр. При расхождении команда
    повторяется один раз через 300 мс и проверяется снова; иначе следующий
    тик попробует ещё раз через секунду.

    Класс намеренно отдельный от ``Tcp``: цветовой путь и его fallback
    остаются как были.
    """

    def __init__(self, ip, port=None, timeout=1.0, idle_close=2.0):
        self.ip = ip
        self.port = TCP_PORT if port is None else int(port)
        self.timeout = timeout
        self.idle_close = idle_close
        self.sock = None
        self.mid = 0
        self.buf = b""
        self.last_used = 0.0

    def _connect(self):
        self.sock = socket.create_connection((self.ip, self.port),
                                             timeout=self.timeout)
        self.sock.settimeout(self.timeout)
        self.buf = b""

    def _read_reply(self, mid):
        """Читать до ответа с нашим ``id``; props-уведомления пропускать."""
        while True:
            while b"\r\n" not in self.buf:
                chunk = self.sock.recv(4096)
                if not chunk:
                    return b""
                self.buf += chunk
            line, self.buf = self.buf.split(b"\r\n", 1)
            if not line.strip():
                continue
            try:
                obj = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("id") == mid:
                return line

    def _send_once(self, method, params):
        self.mid += 1
        self.sock.sendall(jline({"id": self.mid, "method": method,
                                 "params": params}))
        reply = self._read_reply(self.mid)
        if not reply:
            raise OSError("empty reply")
        return b'"error"' not in reply

    def _read_prop(self, prop):
        """Прочитать одно свойство тем же сокетом; исключение — сбой связи."""
        self.mid += 1
        self.sock.sendall(jline({"id": self.mid, "method": "get_prop",
                                 "params": [prop]}))
        reply = self._read_reply(self.mid)
        if not reply:
            raise OSError("empty reply")
        obj = json.loads(reply.decode("utf-8", "replace"))
        result = obj.get("result")
        if not isinstance(result, list) or not result:
            raise ValueError("no result")
        return result[0]

    def _confirm(self, prop, target, tolerance):
        """``True`` — совпало, ``False`` — нет, ``None`` — связь умерла."""
        try:
            value = int(float(self._read_prop(prop)))
        except (OSError, ValueError, TypeError):
            self.close()
            try:
                self._connect()          # один реконнект, без повтора команды
            except OSError:
                pass
            return None
        return abs(value - int(target)) <= tolerance

    def ensure_main_power(self, want_on):
        """Включить/выключить основной свет: только ``toggle``, без set.

        ``main_power`` читается всегда, а ``toggle`` переключает состояние —
        идемпотентной команды нет. Поэтому сначала сравниваем и шлём
        ``toggle`` только при расхождении, затем читаем и при необходимости
        повторяем один раз через 300 мс. Ошибки не выходят наружу; лампа
        остаётся в прежнем состоянии.
        """
        desired = "on" if want_on else "off"
        current = self._read_main_power()
        if current is None:
            return False
        if current == desired:
            return True

        for attempt in (0, 1):
            try:
                self._send_once("toggle", [])
            except OSError:
                self.close()
                return False
            self.last_used = time.monotonic()
            current = self._read_main_power()
            if current == desired:
                return True
            if current is None:
                return False
            if attempt == 0:
                time.sleep(0.3)
            # Ответ мог быть error; состояние не изменилось — вторая
            # попытка всё равно уместна.
        return False

    def _read_main_power(self):
        if self.sock is None:
            try:
                self._connect()
            except OSError:
                return None
        try:
            return str(self._read_prop("main_power"))
        except (OSError, ValueError, TypeError):
            self.close()
            try:
                self._connect()
            except OSError:
                pass
            return None

    def send(self, method, params):
        """Отправить команду; ``False`` — лампа не приняла/не подтвердила."""
        readback = FRONT_READBACK.get(method)
        for attempt in (0, 1):
            if self.sock is None:
                try:
                    self._connect()
                except OSError:
                    return False
            try:
                accepted = self._send_once(method, params)
            except OSError:
                self.close()
                if attempt:
                    return False
                continue
            self.last_used = time.monotonic()
            if not accepted or readback is None:
                return accepted

            prop, tolerance = readback
            confirmed = self._confirm(prop, params[0], tolerance)
            if confirmed is True:
                return True
            if confirmed is None:
                return False                # сокет умер — тика хватит для повтора

            # Лампа ответила, но значение не изменилось: один повтор + проверка.
            time.sleep(0.3)
            try:
                accepted = self._send_once(method, params)
            except OSError:
                self.close()
                return False
            self.last_used = time.monotonic()
            if not accepted:
                return False
            return self._confirm(prop, params[0], tolerance) is True
        return False

    def idle(self):
        """Отпустить TCP-слот, если команд не было пару секунд.

        У лампы ровно одно TCP-соединение: пока наш сокет открыт, ни окно,
        ни ручной ``get_prop`` не смогут подключиться. Между пачками команд
        (яркость + температура) соединение живёт, после паузы закрывается.
        Следующая команда снова откроет его — после корректного чтения
        ответа лампа принимает новое соединение.
        """
        if self.sock is not None and self.last_used:
            if time.monotonic() - self.last_used >= self.idle_close:
                self.close()

    def close(self):
        sock = self.sock
        self.sock = None
        self.buf = b""
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


class FrontLight:
    """Яркость и температура основного света — по файлу от окна.

    Значения применяются только после первого успешного чтения файла —
    окно пишет его до запуска движка, а без файла (старый `.bat`, smoke)
    команды не трогают физическую крутилку. Дальше — только по изменению
    файла: повтор той же пары не шлёт команду.

    Команды идут по TCP отдельным соединением на каждую команду
    (``_fire``): Chroma-сессия UDP пропускает ``bg_*``, ``set_segment_rgb``
    и ``set_ct_abx``, но ``set_bright`` молча теряет. Долгоживущий TCP-сокет
    лампе не годится: пока цветовой поток идёт по UDP, TCP простаивает,
    лампа его закрывает, и запись в полузакрытый сокет не поднимает ошибку —
    команда «успешна», но не доходит. Свежее соединение на команду работает.
    Квота лампы — около 60 команд в минуту, поэтому между отправками не
    меньше :data:`FRONT_GAP` секунды: перетаскивание слайдера схлопывается
    в одну команду в секунду, а последнее значение доезжает не позже
    секунды после отпускания. Неудачная отправка не меняет цветовой цикл и
    не бросает исключение наружу; она повторяется на следующем тике, чтобы
    значения доехали, когда лампа снова ответит.
    """

    def __init__(self, path, bright=60, ct=4000, gap=FRONT_GAP,
                 poll=FRONT_POLL, send=None, on=True):
        self.path = path
        bright = _front_int(bright, *FRONT_BRIGHT_RANGE)
        ct = _front_int(ct, *FRONT_CT_RANGE)
        self.target = (60 if bright is None else bright,
                       4000 if ct is None else ct,
                       bool(on))
        self.gap = gap
        self.poll_interval = poll
        # callable(method, params) -> bool; в движке это _fire(ip, ...)
        self.send = send
        self.last_read = 0.0
        self.last_send = 0.0
        self.sent_bright = None
        self.sent_ct = None
        # Команды только после того, как окно действительно что-то записало:
        # иначе каждый старт перебивал бы физическую крутилку дефолтами.
        self.seen = False
        # Файл изменился уже после первого чтения — нужна новая сессия.
        self.changed = False

    def poll(self, now):
        """Подхватить файл не чаще раза в 200 мс; битый — игнорировать."""
        if now - self.last_read < self.poll_interval:
            return
        self.last_read = now
        data = read_front(self.path)
        if data is not None:
            bright, ct, on = data
            target = (bright, ct, self.target[2] if on is None else on)
            if self.seen and target != self.target:
                self.changed = True
            self.target = target
            self.seen = True

    def take_change(self):
        changed = self.changed
        self.changed = False
        return changed

    def applied(self):
        """Оба значения уже подтверждены на текущей сессии."""
        if not self.seen:
            return True
        return (self.sent_bright == self.target[0]
                and self.sent_ct == self.target[1])

    def reset_applied(self):
        """Новая UDP-сессия: яркость и температуру нужно отправить заново."""
        self.sent_bright = None
        self.sent_ct = None
        self.last_send = 0.0

    def tick(self, now):
        """Отправить не более одной команды; вернуть её имя или ``None``."""
        if not self.seen or self.send is None:
            return None
        if now - self.last_send < self.gap:
            return None
        bright, ct, _on = self.target
        if self.sent_bright != bright:
            method, params = "set_bright", [bright, "smooth", 200]
        elif self.sent_ct != ct:
            method, params = "set_ct_abx", [ct, "smooth", 200]
        else:
            return None
        self.last_send = now
        try:
            ok = self.send(method, params)
        except Exception:
            # Файл мог исчезнуть, лампа — моргнуть: цвет и сессия важнее.
            ok = False
        if not ok:
            # Не применено — попробуем снова на следующем тике, но не чаще
            # секунды: значения должны доехать, когда сеть вернётся.
            return None
        if method == "set_bright":
            self.sent_bright = bright
        else:
            self.sent_ct = ct
        return method


# ---------- конфиг ----------
def load_config():
    default = {"ip": "192.168.1.10", "fps": 15, "mode": "top", "top": 0.25,
               "bright": 80, "saturation": 1.35, "min_bright": 8,
               "zones": 3, "shutdown": "all", "smooth_ms": 150,
               "front_bright": 60, "front_ct": 4000, "front_on": True,
               "fps_idle": 10, "monitor": 1}
    if os.path.exists(CONFIG):
        try:
            with open(CONFIG, encoding="utf-8-sig") as f:
                default.update(json.load(f))
        except (OSError, json.JSONDecodeError):
            pass
    return default


def save_config(cfg):
    """Атомарно записать настройки; сбой записи движок не валит.

    Прямой ``open(..., "w")`` на месте ``config.json`` оставлял обрезанный
    файл при падении в момент записи, а ``OSError`` убивал движок сразу
    после рукопожатия. :func:`paths.save_config` пишет временный файл и
    подменяет целевой через ``os.replace``.
    """
    try:
        paths.save_config(cfg, CONFIG)
    except OSError:
        pass


# ---------- состояние для свёрнутого окна ----------
def write_status(path, payload):
    """Атомарно переписать status.json.

    Окно читает файл раз в 2 с: частично записанный JSON означал бы
    «движок упал». Поэтому пишем во временный файл и подменяем.
    Сбой записи (нет каталога, диск занят) движок не валит.
    """
    if not path:
        return
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass


def pause_requested(path):
    """Пауза — это существующий файл-флаг; путь может быть не задан."""
    if not path:
        return False
    try:
        return os.path.exists(path)
    except OSError:
        return False


def compute_state(paused, udp_connected, last_ok_send, last_fail, last_attempt,
                  now, silent_after=10.0, fail_after=3.0):
    """state по контракту.

    Тишина на статичном экране — не ошибка: движок намеренно перестаёт
    слать кадры, и это `connected`/`tcp_fallback`. `lamp_silent` — только
    когда попытки были и не проходят: серия отказов живёт дольше 3 с и
    была попытка за последние 3 с, или успехов нет 10 с, хотя попытки
    продолжаются. Одиночный отказ без повтора и брошенная серия отказов
    (попыток нет 10 с) — это ещё не мёртвая лампа.
    """
    if paused:
        return "paused"
    trying = last_attempt > 0 and now - last_attempt <= silent_after
    if trying:
        fail_age = (now - last_fail) if last_fail > 0 else 0.0
        stale_ok = last_ok_send > 0 and now - last_ok_send > silent_after
        recent_try = now - last_attempt <= fail_after
        if (recent_try and fail_age > fail_after) or (stale_ok and last_attempt > last_ok_send):
            return "lamp_silent"
    return "connected" if udp_connected else "tcp_fallback"


def status_payload(state, ip, udp_connected, last_frame_ts, error=""):
    return {"ts": time.time(), "state": state, "ip": ip,
            "udp": bool(udp_connected), "last_frame_ts": float(last_frame_ts),
            "error": error or ""}


# ---------- демо ----------
def demo(ip):
    tcp = Tcp(ip)
    udp = Udp(ip)
    if not udp.token:
        _say("UDP-сессия не открылась.")
        tcp.close()
        udp.close()
        return 2
    try:
        tcp.cmd("bg_set_power", ["on", "sudden", 0])
        tcp.cmd("bg_set_bright", [100, "sudden", 0])
        time.sleep(0.3)
        for name, rgb in (("КРАСНЫЙ", 16711680), ("ЗЕЛЁНЫЙ", 65280), ("СИНИЙ", 255)):
            for _ in range(6):
                udp.frame((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255, 100)
                time.sleep(0.12)
            _say(f"  {name} 1 сек")
        _say("  зоны: слева красный, справа синий (3 с)")
        for _ in range(10):
            udp.sides((255, 0, 0), (0, 0, 255))
            udp.bright(90)
            time.sleep(0.12)
        _say("  возвращаю тёплый")
        return 0
    finally:
        # после работы с зонами TCP-команды лампа игнорирует,
        # поэтому гасим в тёплый по тому же UDP-каналу
        try:
            for _ in range(20):
                udp.frame(255, 214, 170, 35)
                time.sleep(0.1)
        except Exception:
            pass
        time.sleep(0.3)
        try:
            fresh = Tcp(ip)
            fresh.cmd("bg_set_scene", ["color", WARM, 35])
            fresh.close()
        except Exception as e:
            _say("  восстановление по TCP не удалось: %s" % e)
        udp.close()
        tcp.close()


def test_black(ip):
    """Чёрная левая зона: проверить, что темнота передаётся как темнота."""
    tcp = Tcp(ip)
    udp = Udp(ip)
    try:
        tcp.cmd("bg_set_power", ["on", "sudden", 0])
        tcp.cmd("bg_set_bright", [90, "sudden", 0])
        for name, black in (("почти чёрный (1,1,1)", (1, 1, 1)),
                            ("чистый чёрный (0,0,0)", (0, 0, 0))):
            _say(f"\n>>> слева {name}, в центре красный, справа синий — 5 секунд")
            for _ in range(50):
                udp.segments([black, (255, 0, 0), (0, 0, 255)])
                time.sleep(0.1)
        return 0
    finally:
        try:
            for _ in range(10):
                udp.frame(255, 214, 170, 35)
                time.sleep(0.1)
        except Exception:
            pass
        tcp.cmd("bg_set_scene", ["color", WARM, 35])
        udp.close()
        tcp.close()


def test_zones(ip):
    """Три зоны: левая красная, средняя зелёная, правая синяя."""
    tcp = Tcp(ip)
    udp = Udp(ip)
    try:
        tcp.cmd("bg_set_power", ["on", "sudden", 0])
        tcp.cmd("bg_set_bright", [90, "sudden", 0])
        _say("левая — красная, средняя — зелёная, правая — синяя. 6 секунд.")
        for _ in range(60):
            udp.segments([(255, 0, 0), (0, 255, 0), (0, 0, 255)])
            time.sleep(0.1)
        return 0
    finally:
        try:
            for _ in range(10):
                udp.frame(255, 214, 170, 35)
                time.sleep(0.1)
        except Exception:
            pass
        tcp.cmd("bg_set_scene", ["color", WARM, 35])
        udp.close()
        tcp.close()


def segment_sweep(ip):
    """Перебираем число сегментов: 2, 3, 4, 6, 8, 12 — и смотрим, что видно."""
    tcp = Tcp(ip)
    try:
        tcp.cmd("bg_set_power", ["on", "sudden", 0])
        tcp.cmd("bg_set_bright", [100, "sudden", 0])
        time.sleep(0.5)
        for n in (2, 3, 4, 6, 8, 12):
            _say(f"\n>>> {n} сегментов: {n} цветов по всей длине, 4 секунды")
            for _ in range(3):
                tcp.cmd("set_segment_rgb", _rainbow(n))
                time.sleep(0.15)
            time.sleep(4)
        _say("\nвсё, возвращаю тёплый")
        return 0
    finally:
        time.sleep(0.3)
        for _ in range(2):
            tcp.cmd("bg_set_scene", ["color", WARM, 35])
            time.sleep(0.25)
        tcp.close()


def _rainbow(n):
    out = []
    for i in range(n):
        h = int(360 * i / n)
        # HSV -> RGB, s=1, v=1
        c = 1.0
        x = 1 - abs((h / 60.0) % 2 - 1)
        r, g, b = [(c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x)][h // 60]
        out.append((int(r * 255) << 16) | (int(g * 255) << 8) | int(b * 255))
    return out


def single_instance():
    """Не даём запустить второй экземпляр: именованный мьютекс Windows."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool,
                                      ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.CreateMutexW(None, False, "Local\\AmbilightAmbient")
    if not handle:
        return None
    if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return None
    return handle


def _live_number(value, low, high, cast, default):
    try:
        number = cast(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number))


def live_settings(cfg):
    """Ключи, которые движок применяет из config.json без перезапуска."""
    return {
        "saturation": _live_number(cfg.get("saturation"), 1.0, 2.5,
                                   float, 1.35),
        "zones": _live_number(cfg.get("zones"), 1, 4, int, 3),
        "top": _live_number(cfg.get("top"), 0.05, 1.0, float, 0.25),
        "mode": (cfg.get("mode") if cfg.get("mode") in
                 ("top", "average", "edge") else "top"),
        "min_bright": _live_number(cfg.get("min_bright"), 0, 50, int, 8),
        "smooth_ms": _live_number(cfg.get("smooth_ms"), 20.0, 1000.0,
                                  float, 150.0),
        "fps": _live_number(cfg.get("fps"), 5.0, 60.0, float, 15.0),
        "fps_idle": _live_number(cfg.get("fps_idle"), 2.0, 30.0, float, 10.0),
        "monitor": _live_number(cfg.get("monitor"), 1, 8, int, 1),
    }


def pick_monitor(sct, index):
    """Экран по номеру (1 = основной); неизвестный номер — основной."""
    monitors = sct.monitors
    try:
        return monitors[index]
    except (IndexError, KeyError):
        return monitors[1] if len(monitors) > 1 else monitors[0]


def persists_config(args):
    """Сохранять ли CLI-переопределения в ``config.json``.

    В режиме окна (``--config``) файлом владеет GUI: движок не должен
    перезаписывать его и терять чужие изменения. ``--seconds`` — проверка,
    а не рабочий режим. Остаётся только старый запуск из ``.bat``.
    """
    return not args.seconds and not args.config


def writes_pid(seconds, status):
    """pid-файл нужен только старому .bat-запуску.

    Не smoke-прогон (`--seconds`) и не режим окна (`--status`): там процессом
    управляет GUI, и pid-файл остался бы протухшим.
    """
    return not seconds and not status


def main():
    global CONFIG, LOG, ERROR_LOG

    # Пути разбираем до load_config: --config задаёт, откуда читать настройки.
    # add_help=False — иначе --help сработает на первом проходе и покажет
    # только половину флагов; полноценный -h добавляем после второго набора.
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--engine", action="store_true",
                    help="скрытый режим, в котором движок запускает окно")
    ap.add_argument("--config", help="путь к config.json (по умолчанию рядом со скриптом)")
    ap.add_argument("--log", help="путь к файлу лога")
    ap.add_argument("--status", help="путь к status.json для окна")
    ap.add_argument("--pause-file", dest="pause_file", help="файл-флаг паузы")
    ap.add_argument("--front-file", dest="front_file",
                    help="файл переднего света (по умолчанию front.json рядом с --status)")
    pre, _ = ap.parse_known_args()
    if pre.config:
        CONFIG = pre.config
    if pre.log:
        LOG = pre.log
        ERROR_LOG = error_log_for(LOG)

    cfg = load_config()
    ap.add_argument("--ip", default=cfg["ip"])
    ap.add_argument("--fps", type=float, default=cfg["fps"])
    ap.add_argument("--mode", choices=["top", "average", "edge"], default=cfg["mode"])
    ap.add_argument("--top", type=float, default=cfg.get("top", 0.25))
    ap.add_argument("--bright", type=int, default=cfg["bright"])
    ap.add_argument("--saturation", type=float, default=cfg["saturation"])
    ap.add_argument("--smooth-ms", type=float, default=cfg.get("smooth_ms", 150))
    ap.add_argument("--zones", type=int, choices=[1, 2, 3, 4], default=cfg.get("zones", 1))
    ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--off", action="store_true")
    ap.add_argument("--test-shutdown", action="store_true")
    ap.add_argument("--segments", action="store_true")
    ap.add_argument("--test-zones", action="store_true")
    ap.add_argument("--test-black", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("-h", "--help", action="help", help="показать эту справку и выйти")
    args = ap.parse_args()

    ip = args.ip

    if args.probe:
        try:
            with mss.MSS() as sct:
                got = grab_zones(sct, sct.monitors[1], args.mode, args.top,
                                 args.zones)
        except Exception as exc:
            _say("захват экрана недоступен: %s" % (str(exc) or exc.__class__.__name__))
            return 1
        if got is None:
            _say("захват экрана недоступен: %s" % SCREEN_UNAVAILABLE)
            return 1
        cols, lums = got
        area = f"верхние {args.top*100:.0f} %" if args.mode == "top" else args.mode
        _say(f"площадь: {area}, зон: {len(cols)}")
        for i, (c, l) in enumerate(zip(cols, lums), 1):
            _say(f"  зона {i}: R={c[0]:.0f} G={c[1]:.0f} B={c[2]:.0f} · яркость {l:.0f}/255")
        _say("лампа не тронута.")
        return 0

    _say(f"лампа: {ip}")
    if args.off:
        shutdown_off(ip, both=cfg.get("shutdown", "all") == "all")
        _say("лампа выключена")
        return 0

    if args.test_black:
        return test_black(ip)

    if args.test_zones:
        return test_zones(ip)

    if args.segments:
        _say("Смотрите на заднюю подсветку и запоминайте, на каком шаге")
        _say("видно именно N разных цветов по длине планки.")
        return segment_sweep(ip)

    if args.test_shutdown:
        # воспроизводим боевые условия: активная UDP-сессия, как у рабочего экземпляра
        tcp = Tcp(ip)
        udp = Udp(ip)
        tcp.cmd("bg_set_power", ["on", "smooth", 300])
        tcp.cmd("bg_set_bright", [80, "smooth", 200])
        time.sleep(0.5)
        hwnd = start_shutdown_watcher(
            lambda: shutdown_off(ip, udp=udp, tcp=tcp, both=cfg.get("shutdown", "all") == "all"))
        time.sleep(0.3)
        _say(f"окно-наблюдатель: {hwnd}")
        _say("имитирую выключение компьютера...")
        ok = ctypes.windll.user32.PostMessageW(hwnd, 0x0011, 0, 0)
        _say(f"PostMessage: {ok}")
        time.sleep(3)
        _say("если подсветка погасла — при выключении ПК сработает так же")
        udp.close()
        tcp.close()
        return 0

    if args.demo:
        return demo(ip)

    tcp = Tcp(ip)
    pid_written = False
    # состояние для финального статуса живёт ВНЕ try: Ctrl+C в первые секунды
    # запуска (TCP/UDP-handshake, save_config) не должен упираться в NameError
    udp = None
    last_ok_send = 0.0
    error_text = ""
    front_tcp = FrontTcp(ip)
    front = FrontLight(
        args.front_file or str(paths.front_file_path(args.status or CONFIG)),
        cfg.get("front_bright", 60), cfg.get("front_ct", 4000),
        send=front_tcp.send, on=bool(cfg.get("front_on", True)))

    def finish_status():
        """Чистый выход — stopped; пауза важнее и в последней записи."""
        if not args.status:
            return
        state = "paused" if pause_requested(args.pause_file) else "stopped"
        write_status(args.status, status_payload(
            state, ip, bool(udp is not None and udp.token),
            last_ok_send, error_text))

    try:
        if args.restore:
            if tcp.cmd("bg_set_scene", ["color", WARM, 35]):
                time.sleep(0.2)
                _say("вернул тёплый белый")
                return 0
            _say("лампа не ответила — тёплый белый не вернул")
            return 1

        mutex = None
        if not args.seconds:
            # smoke-запуск (--seconds) не занимает мьютекс и не пишет pid:
            # иначе он упирается в рабочий экземпляр и затирает его pid-файл
            mutex = single_instance()
            if mutex is None:
                _say("уже запущено в другом экземпляре — выхожу")
                # Окно должно показать «уже работает», а не «движок упал»:
                # завершение дочернего процесса само по себе выглядит как крах.
                write_status(args.status, status_payload(
                    "already_running", ip, False, 0.0))
                return 0

        udp = Udp(ip)
        if udp.token:
            _say("канал: UDP-поток (как в Chroma), без квоты")
        else:
            _say("UDP не открылся — останется TCP, кадр в 1.5 секунды")

        # ip из командной строки — только на этот запуск: однажды прогнанный
        # тест с --ip иначе навсегда перепишет адрес лампы в config.json
        cfg.update(fps=args.fps, mode=args.mode, top=args.top,
                   zones=args.zones, bright=args.bright, saturation=args.saturation,
                   smooth_ms=args.smooth_ms)
        live = live_settings(cfg)
        if persists_config(args):
            # запуск с --seconds или --config — это проверка/режим окна:
            # настройки из CLI не должны оседать в config.json
            save_config(cfg)
        if writes_pid(args.seconds, args.status):
            # pid нужен только старому .bat-запуску: в режиме окна процессом
            # управляет GUI, и pid-файл остался бы протухшим
            with open(PIDFILE, "w") as f:
                f.write(str(os.getpid()))
            pid_written = True

        tcp.cmd("bg_set_power", ["on", "smooth", 300])
        # У лампы ровно один TCP-слот. Цвету он сейчас не нужен (цвет идёт
        # по UDP), поэтому отпускаем его передним светом; fallback откроет
        # соединение заново по требованию.
        tcp.close()
        def on_shutdown():
            front_tcp.close()      # освободить TCP-слот для shutdown_off
            shutdown_off(ip, udp=udp, tcp=tcp,
                         both=cfg.get("shutdown", "all") == "all")
        start_shutdown_watcher(on_shutdown)

        area = (f"верхние {args.top*100:.0f} % экрана" if args.mode == "top"
                else "весь экран" if args.mode == "average" else "края экрана")
        _say(f"зона: {area} · зон: {args.zones} · {args.fps:g} кадров/с")
        _say("Ctrl+C — стоп.")

        stop_flag = os.path.join(HERE, "stop.flag")
        started = time.time()
        smooth = None
        prev_t = None
        last_color = None
        dark = False
        # Уровень яркости UDP-сессии уже отправлен (до первого сегмента).
        level_sent = False
        # Основной свет: toggle применяется один раз на сессию, до сегментов.
        main_power_done = False
        frame_delay = 1.0 / max(1.0, live["fps"])
        last_change_at = time.time()
        front_hold_until = 0.0
        try:
            config_mtime = os.path.getmtime(CONFIG)
        except OSError:
            config_mtime = 0.0
        config_checked = 0.0
        next_tick = time.perf_counter()
        tcp_last = 0.0
        tcp_brt = 0.0
        udp_try = time.time()
        last_segments = None
        last_seg_send = 0.0
        had_token = False
        last_fail = 0.0
        last_attempt = 0.0
        paused = False
        status_state = None
        status_at = 0.0

        def note_sent(ok):
            """Итог реальной попытки отправки.

            Тишина без попыток — не ошибка (статичный экран), поэтому
            `last_attempt`/`last_fail` двигают только настоящие отправки.
            """
            nonlocal last_ok_send, last_fail, last_attempt, error_text
            moment = time.time()
            last_attempt = moment
            if ok:
                last_ok_send = moment
                last_fail = 0.0
                error_text = ""
            elif not last_fail:
                last_fail = moment

        def emit_status(force=False):
            """status.json: сразу при смене состояния и не реже раза в 2 с."""
            nonlocal status_state, status_at
            if not args.status:
                return
            state = compute_state(pause_requested(args.pause_file),
                                  udp.token is not None, last_ok_send,
                                  last_fail, last_attempt, time.time())
            now_wall = time.time()
            if force or state != status_state or now_wall - status_at >= 2.0:
                write_status(args.status, status_payload(
                    state, ip, udp.token is not None, last_ok_send, error_text))
                status_state = state
                status_at = now_wall

        emit_status(force=True)

        screen = None
        monitor = None
        screen_failed_at = None

        def screen_failed(now):
            """Первая ошибка захвата: после ~10 с показать причину в статусе."""
            nonlocal screen_failed_at, error_text
            if screen_failed_at is None:
                screen_failed_at = now
            if (now - screen_failed_at >= SCREEN_ERROR_AFTER
                    and error_text != SCREEN_UNAVAILABLE):
                error_text = SCREEN_UNAVAILABLE
                _say("захват экрана недоступен — жду рабочий стол")
                emit_status(force=True)

        def screen_ok():
            """Захват снова работает: снять ошибку экрана, не трогая чужие."""
            nonlocal screen_failed_at, error_text
            if screen_failed_at is not None:
                screen_failed_at = None
                if error_text == SCREEN_UNAVAILABLE:
                    error_text = ""
                    emit_status(force=True)

        while screen is None:
            if args.seconds and time.time() - started > args.seconds:
                finish_status()
                return 0
            if _shutting_down or os.path.exists(stop_flag):
                finish_status()
                return 0
            candidate = None
            try:
                candidate = mss.MSS()
                monitor = candidate.monitors[1]
                screen = candidate
            except Exception:
                screen_failed(time.time())
                try:
                    if candidate is not None:
                        candidate.close()
                except Exception:
                    pass
                time.sleep(0.5)
        screen_ok()

        with screen as sct:
            while True:
                if args.seconds and time.time() - started > args.seconds:
                    break
                if _shutting_down or os.path.exists(stop_flag):
                    break

                wall_now = time.time()
                if wall_now - config_checked >= 1.0:
                    config_checked = wall_now
                    try:
                        mtime = os.path.getmtime(CONFIG)
                    except OSError:
                        mtime = 0.0
                    if mtime and mtime != config_mtime:
                        config_mtime = mtime
                        live.update(live_settings(load_config()))
                monitor = pick_monitor(sct, live["monitor"])

                try:
                    got = grab_zones(sct, monitor, live["mode"], live["top"],
                                     live["zones"])
                except Exception:
                    # любая осечка захвата — пропуск кадра, не падение
                    got = None
                if got is None:
                    screen_failed(time.time())
                    time.sleep(0.5)
                    next_tick = time.perf_counter()
                    continue
                screen_ok()
                cols = [[*c] for c in got[0]]
                lums = [float(x) for x in got[1]]
                now = time.perf_counter()
                wall = time.time()

                # пауза: захват и темп остаются (дешёвые), но цвет не шлём.
                # На входе — один раз тёплый, чтобы крутилка на лампе ожила.
                paused_now = pause_requested(args.pause_file)
                if paused_now and not paused:
                    try:
                        if udp.token:
                            ok = udp.frame(255, 214, 170, 35)
                        else:
                            ok = tcp.cmd("bg_set_scene", ["color", WARM, 35])
                        note_sent(ok)
                    except OSError as e:
                        note_sent(False)
                        error_text = str(e)
                    last_color = None
                    last_segments = None
                    dark = False
                elif paused and not paused_now:
                    # вышли из паузы: лампа не знает прежнего состояния —
                    # сбрасываем кэш, чтобы первый кадр ушёл целиком
                    last_color = None
                    last_segments = None
                    dark = False
                paused = paused_now

                dt = (now - prev_t) if prev_t else frame_delay
                prev_t = now
                a = 1.0 - math.exp(-dt * 1000.0 / max(20.0, live["smooth_ms"]))
                if smooth is None or len(smooth) != len(cols):
                    smooth = [c[:] for c in cols]
                    smooth_lum = lums[:]
                else:
                    smooth = [[sp + (cp - sp) * a for sp, cp in zip(s, c)]
                              for s, c in zip(smooth, cols)]
                    smooth_lum = [sp + (cp - sp) * a for sp, cp in zip(smooth_lum, lums)]
                smooth = [boost(c, live["saturation"]) for c in smooth]

                # один кадр = один захват: раньше цикл снимал экран вдвое чаще,
                # чем отправлял цвет, и половина работы уходила в никуда
                #
                # UDP отвалился — пробуем поднять сессию заново, иначе
                # остаёмся на TCP навсегда
                # сессия молчит дольше 3 с — просим новую (токен мог умереть)
                if udp.token and udp.fail_since and wall - udp.fail_since > 3.0:
                    udp.token = None

                # новая сессия — лампа могла забыть состояние, шлём заново
                if udp.token and not had_token:
                    last_segments = None
                    last_color = None
                had_token = bool(udp.token)

                if udp.token is None:
                    # Новая сессия начнётся с нуля: уровень яркости и
                    # состояние основного света применяем заново.
                    level_sent = False
                    main_power_done = False
                    if wall - udp_try >= 4.0:
                        udp_try = wall
                        udp.reopen()
                    else:
                        udp.poll()
                elif wall - udp.last_keepalive > 9.0:
                    udp.keepalive()

                # передний свет: одно TCP-соединение на пачку команд,
                # ошибки внутри FrontLight/FrontTcp. UDP-сессия не участвует.
                front.poll(now)
                if front.take_change():
                    # Лампа принимает яркость/температуру/питание только в
                    # начале сессии: пересоздаём её и применяем заново.
                    level_sent = False
                    main_power_done = False
                    last_segments = None
                    last_color = None
                    front.reset_applied()
                    front_hold_until = wall + 3.0
                    if udp.token is not None:
                        udp_try = wall
                        udp.reopen()
                if udp.token is not None:
                    if not main_power_done:
                        # main_power читается всегда, toggle — только раннее
                        # окно сессии, до первого set_segment_rgb.
                        front_tcp.ensure_main_power(front.target[2])
                        main_power_done = True
                    front.tick(now)
                    front_tcp.idle()
                else:
                    # TCP-слот нужен цветовому fallback — отдаём его.
                    front_tcp.close()

                # по TCP квота ~60 команд в минуту, поэтому резерв — кадр в 1.5 с
                frame_changed = False
                change_delta = 0
                hold_segments = (live["zones"] > 1 and wall < front_hold_until
                                 and front.seen and not front.applied())
                can_send = (udp.token is not None or (wall - tcp_last >= 1.5))
                if can_send and not paused and not hold_segments:
                    try:
                        lvl = max(1, max(live["min_bright"],
                                          int(args.bright * (0.2 + 0.8 * max(smooth_lum) / 255.0))))

                        if live["zones"] > 1:
                            raw = [clamp(c) for c in smooth]
                            # Замер на лампе: bg_set_bright действует только до
                            # первого set_segment_rgb этой UDP-сессии. После
                            # него команда молча игнорируется. Поэтому уровень
                            # шлём ровно один раз — перед первым сегментом.
                            level_ok = True
                            if udp.token and not level_sent:
                                level_ok = udp.bright(lvl)
                                note_sent(level_ok)
                                if level_ok:
                                    level_sent = True
                                    last_color = lvl
                            if not level_ok:
                                ok = False
                            elif max(smooth_lum) < 25:
                                # тёмная сцена: гасим чёрными сегментами;
                                # bg_set_bright после сегментов всё равно ignored
                                if not dark:
                                    black = [[0, 0, 0] for _ in raw]
                                    if udp.token:
                                        ok = udp.segments(black)
                                    else:
                                        ok = (tcp.cmd("bg_set_bright",
                                                      [1, "sudden", 0])
                                              and tcp.cmd("set_segment_rgb",
                                                          [0 for _ in black]))
                                    note_sent(ok)
                                    if ok:
                                        last_color = None
                                        dark = True
                                        frame_changed = True
                                        change_delta = 255
                            else:
                                if dark:
                                    dark = False
                                    last_color = None
                                    last_segments = None
                                cols = scale_ratio(raw)
                                # шлём только когда картинка реально поменялась:
                                # на статичном экране поток замолкает и физическая
                                # крутилка на лампе снова работает (прошивка
                                # игнорирует ввод, пока в неё льётся поток)
                                delta = (max((abs(a - b)
                                              for ca, cb in zip(cols, last_segments)
                                              for a, b in zip(ca, cb)),
                                             default=0)
                                         if last_segments is not None else 0)
                                changed = (last_segments is None
                                           or wall - last_seg_send > 20.0
                                           or delta > 8)
                                frame_changed = changed
                                change_delta = (255 if last_segments is None
                                                else delta)
                                if not changed:
                                    ok = True
                                elif udp.token:
                                    ok = udp.segments(cols)
                                    note_sent(ok)
                                else:
                                    ok = tcp.cmd("set_segment_rgb",
                                                 [(c[0] << 16) | (c[1] << 8) | c[2] for c in cols])
                                    note_sent(ok)
                                if changed and ok:
                                    last_segments = [list(c) for c in cols]
                                    last_seg_send = wall
                                # На UDP яркость уже отправлена до первого
                                # сегмента и больше не принимается. Только
                                # TCP-резерв шлёт её отдельным таймером.
                                if ok and not udp.token and (
                                        last_color is None
                                        or abs(lvl - last_color) > 5):
                                    if wall - tcp_brt >= 3.0:
                                        # яркость отдельным таймером: иначе на TCP
                                        # улетает две команды на один кадр и квота кончается
                                        ok = tcp.cmd("bg_set_bright", [lvl, "sudden", 0])
                                        note_sent(ok)
                                        if ok:
                                            tcp_brt = wall
                                    else:
                                        ok = False
                                    if ok:
                                        last_color = lvl
                        else:
                            c = clamp(smooth[0])
                            delta = (max(abs(x - y) for x, y in zip(c, last_color))
                                     if last_color is not None else 0)
                            if last_color is None or delta > 2 or \
                                    abs(lvl - (last_color[3] if len(last_color) > 3 else lvl)) > 6:
                                frame_changed = True
                                if last_color is None:
                                    change_delta = 255
                                else:
                                    level_delta = abs(
                                        lvl - (last_color[3]
                                               if len(last_color) > 3 else lvl))
                                    change_delta = max(delta, level_delta * 2)
                                if udp.token:
                                    ok = udp.frame(c[0], c[1], c[2], lvl)
                                else:
                                    ok = tcp.cmd("bg_set_scene", ["color",
                                                                 (c[0] << 16) | (c[1] << 8) | c[2], lvl])
                                note_sent(ok)
                                if ok:
                                    last_color = c + [lvl]
                    except OSError as e:
                        # лампа/сеть моргнули — кадр пропускаем, но демон живёт
                        note_sent(False)
                        error_text = str(e)
                    if udp.token is None:
                        tcp_last = wall

                if frame_changed:
                    now_ts = time.time()
                    was_idle = (now_ts - last_change_at) > 1.5
                    if not was_idle or change_delta >= PACING_WAKE_DELTA:
                        last_change_at = wall
                idle_now = (time.time() - last_change_at) > 1.5
                target_fps = live["fps_idle"] if idle_now else live["fps"]
                frame_delay = 1.0 / max(1.0, float(target_fps))

                emit_status()

                next_tick += frame_delay
                delay = next_tick - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_tick = time.perf_counter()
        finish_status()
    except KeyboardInterrupt:
        _say("\nостановлено")
        finish_status()
    finally:
        if not _shutting_down:
            try:
                for _ in range(5):
                    udp.frame(255, 214, 170, 35)
                    time.sleep(0.08)
            except Exception:
                pass
            try:
                tcp.cmd("bg_set_scene", ["color", WARM, 35])
                time.sleep(0.2)
            except Exception:
                pass
        try:
            udp.close()
        except Exception:
            pass
        front_tcp.close()
        tcp.close()
        if pid_written and os.path.exists(PIDFILE):
            os.remove(PIDFILE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
