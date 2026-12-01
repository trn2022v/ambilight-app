"""Глобальная горячая клавиша Ctrl+Alt+P (Windows)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading

WM_HOTKEY = 0x0312
WM_CLOSE = 0x0010
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_P = ord("P")
HOTKEY_ID = 0xA11B


class Hotkey:
    """RegisterHotKey в отдельном потоке с собственным message loop.

    Ошибка регистрации (клавишу занял кто-то другой, нет рабочего стола)
    не бросает исключение: :meth:`start` возвращает ``False``, приложение
    продолжает работать без горячей клавиши.
    """

    def __init__(self, callback, log=None):
        self.callback = callback
        self.log = log or (lambda _text: None)
        self._thread = None
        self._ready = threading.Event()
        self._hwnd = None
        self._thread_id = 0
        self.registered = False

    def start(self) -> bool:
        if self._thread is not None:
            return self.registered
        self._thread = threading.Thread(target=self._worker, daemon=True,
                                        name="ambilight-hotkey")
        self._thread.start()
        self._ready.wait(2.0)
        return self.registered

    def stop(self) -> None:
        hwnd = self._hwnd
        if hwnd:
            try:
                ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._thread = None
        self._hwnd = None
        self.registered = False

    def _worker(self) -> None:
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
        except Exception as exc:
            self.log("hotkey: no Win32: %s" % exc)
            self._ready.set()
            return

        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT,
                                     wt.WPARAM, wt.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                        ("hCursor", wt.HANDLE),
                        ("hbrBackground", wt.HBRUSH),
                        ("lpszMenuName", wt.LPCWSTR),
                        ("lpszClassName", wt.LPCWSTR)]

        class MSG(ctypes.Structure):
            _fields_ = [("hwnd", wt.HWND), ("message", wt.UINT),
                        ("wParam", wt.WPARAM), ("lParam", wt.LPARAM),
                        ("time", wt.DWORD), ("pt", wt.POINT)]

        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM,
                                          wt.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        kernel32.GetModuleHandleW.restype = wt.HMODULE
        user32.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        user32.CreateWindowExW.restype = wt.HWND
        user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wt.HWND, wt.UINT,
                                       wt.UINT]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]

        def wndproc(hwnd, msg, wparam, _lparam):
            if msg == WM_HOTKEY and wparam == HOTKEY_ID:
                try:
                    self.callback()
                except Exception:
                    pass
                return 0
            if msg == WM_CLOSE:
                try:
                    user32.UnregisterHotKey(hwnd, HOTKEY_ID)
                except Exception:
                    pass
                user32.DestroyWindow(hwnd)
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, _lparam)

        proc = WNDPROC(wndproc)          # держим ссылку на время цикла
        wc = WNDCLASSW()
        wc.lpfnWndProc = proc
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.lpszClassName = "AmbilightHotkey"
        try:
            user32.RegisterClassW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(
                0, wc.lpszClassName, "hotkey", 0, 0, 0, 0, 0,
                None, None, wc.hInstance, None)
        except Exception as exc:
            self.log("hotkey: window failed: %s" % exc)
            self._ready.set()
            return
        self._hwnd = hwnd
        try:
            registered = bool(user32.RegisterHotKey(
                hwnd, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_P))
        except Exception:
            registered = False
        self.registered = registered
        if not registered:
            self.log("hotkey: Ctrl+Alt+P уже занята — продолжаю без неё")
        self._ready.set()
        if not registered:
            user32.DestroyWindow(hwnd)
            self._hwnd = None
            return

        m = MSG()
        while user32.GetMessageW(ctypes.byref(m), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(m))
            user32.DispatchMessageW(ctypes.byref(m))
        try:
            user32.UnregisterHotKey(hwnd, HOTKEY_ID)
            user32.DestroyWindow(hwnd)
        except Exception:
            pass
        self._hwnd = None
        self.registered = False
