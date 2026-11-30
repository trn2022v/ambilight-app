"""Супервизор движка Ambilight.

Запускает движок дочерним процессом без окна консоли, читает его
``status.json`` и гасит его так, чтобы лампа вернулась в тёплый белый.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

import paths

STATUS_MAX_AGE = 10.0        # старше — верить статусу нельзя
WARM_GRACE = 1.0             # сколько ждём, пока движок применит тёплый
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Supervisor:
    """Один дочерний движок и его статус.

    ``engine_cmd`` — чем запускать движок (``[sys.executable, "ambilight.py"]``
    или путь к собранному exe). Остальные пути передаются флагами
    ``--engine --config --log --status --pause-file --front-file``.
    """

    def __init__(self, engine_cmd: list[str], config_path: Path, log_path: Path,
                 status_path: Path, pause_path: Path,
                 front_path: Path | None = None) -> None:
        self.engine_cmd = [str(part) for part in engine_cmd]
        self.config_path = Path(config_path)
        self.log_path = Path(log_path)
        self.status_path = Path(status_path)
        self.pause_path = Path(pause_path)
        self.front_path = (Path(front_path) if front_path is not None
                           else paths.front_file_path(self.status_path))
        self._proc: subprocess.Popen | None = None
        self._stopped = False
        self._shutdown = False
        self._last: dict | None = None
        # Был ли у этого процесса хоть один свежий status.json: отличает
        # «ещё запускается» от «завис уже после первого отчёта».
        self._seen_status = False
        # Процесс уже видел, что мьютекс занят: это не крах, и кнопка
        # «Перезапустить» здесь только зациклила бы запуск. Держим состояние
        # до явного start/stop/restart.
        self._already_running = False
        # статус читает таймер окна, а start/stop — поток интерфейса
        self._lock = threading.RLock()

    def command(self) -> list[str]:
        """Полная командная строка движка."""
        return self.engine_cmd + [
            "--engine",
            "--config", str(self.config_path),
            "--log", str(self.log_path),
            "--status", str(self.status_path),
            "--pause-file", str(self.pause_path),
            "--front-file", str(self.front_path),
        ]

    def is_running(self) -> bool:
        """Жив ли процесс прямо сейчас (мёртвый handle — уже не живой)."""
        proc = self._proc
        return proc is not None and proc.poll() is None

    def start(self) -> None:
        """Запустить движок, если он ещё не запущен.

        Повторный вызов при живом процессе ничего не делает: два движка
        дрались бы за мьютекс и за лампу. ``status.json`` и файл паузы,
        оставшиеся от прошлого запуска, удаляются — иначе новый движок
        стартовал бы «уже упавшим» или сразу на паузе.

        Окно консоли не создаётся (``CREATE_NO_WINDOW``), стандартные
        потоки отдаются в ``DEVNULL``: движок пишет всё нужное в ``--log``,
        а унаследованный пайп мог бы забиться и остановить его.
        """
        with self._lock:
            if self._shutdown:
                return
            if self.is_running():
                return
            self._proc = None
            self._stopped = False
            self._seen_status = False
            self._already_running = False
            for path in (self.status_path, self.pause_path):
                try:
                    path.unlink()
                except OSError:
                    pass
            for parent in {self.log_path.parent, self.status_path.parent,
                           self.pause_path.parent}:
                try:
                    parent.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
            self._proc = subprocess.Popen(
                self.command(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )

    def stop(self, timeout: float = 5.0) -> None:
        """Остановить движок, вернув лампу в тёплый белый.

        Порядок важен: на Windows ``terminate()`` — это ``TerminateProcess``,
        он убивает движок сразу, не давая выполниться его ``finally``, и
        лампа осталась бы в последнем цвете кадра. Поэтому:

        1. создаём файл-флаг паузы — войдя в паузу, движок сам шлёт
           ``bg_set_scene WARM 35``;
        2. ждём до :data:`WARM_GRACE` секунды, пока он применит тёплый
           (движок пишет об этом ``state: paused`` в ``status.json``);
        3. ``terminate()`` и ждём не дольше ``timeout``;
        4. не умер — ``kill()``;
        5. убираем файл паузы за собой.

        Остановка уже не запущенного движка — не ошибка, ничего не делает.
        """
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                self._proc = None
                return
            try:
                self.pause_path.parent.mkdir(parents=True, exist_ok=True)
                self.pause_path.write_text("1", encoding="utf-8")
            except OSError:
                pass
            self._wait_paused(WARM_GRACE)
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=timeout)
            finally:
                self._proc = None
                self._stopped = True
                try:
                    self.pause_path.unlink()
                except OSError:
                    pass

    def restart(self) -> None:
        """Погасить движок (с тёплым кадром) и запустить заново."""
        with self._lock:
            if self._shutdown:
                return
            self.stop()
            self.start()

    def shutdown(self, timeout: float = 5.0) -> None:
        """Остановить движок навсегда: после этого ``start``/``restart`` — no-op.

        Нужен выходу окна: поток перезапуска мог уже пройти свою проверку
        ``_quitting``, и без этого флага он поднял бы движок после закрытия
        программы (у движка свой мьютекс, GUI его уже не остановит).
        """
        with self._lock:
            self._shutdown = True
            self._stopped = True
            self.stop(timeout=timeout)

    def status(self) -> dict:
        """Статус движка для окна; никогда не ждёт блокировку.

        Свежий (не старше :data:`STATUS_MAX_AGE`) ``status.json`` отдаётся
        как есть. Живой процесс, у которого ещё не было ни одного свежего
        файла, — ``starting`` (первый статус движок пишет только через
        несколько секунд после старта). Если свежий статус уже был, а потом
        файл протух, процесс завис: ``crashed``, чтобы окно предложило
        «Перезапустить» вместо вечного «Запускается…». Мёртвый процесс —
        ``crashed``, если его не гасили намеренно; после :meth:`stop` —
        ``stopped``. Прочие ключи из файла (``ts``, ``ip``, ``udp``,
        ``last_frame_ts``, ``error``) сохраняются.

        Дочерний процесс, наткнувшийся на чужой мьютекс, пишет
        ``already_running``: окно показывает его без кнопки перезапуска и
        держит это состояние до явного start/stop, чтобы «Перезапустить»
        не зацикливал запуск, пока жив чужой движок.

        Пока ``restart`` держит блокировку (до ~6 с), таймер окна не должен
        замирать: занятая блокировка отдаёт последний известный статус, а
        если его ещё не было — ``starting``.
        """
        if not self._lock.acquire(blocking=False):
            cached = self._last
            return dict(cached) if cached is not None else {"state": "starting"}
        try:
            payload = self._read_status()
            if (payload is not None and self._fresh(payload)
                    and payload.get("state") == "already_running"):
                self._already_running = True
            if self._stopped:
                state = "stopped"
            elif self._already_running:
                state = "already_running"
            elif self.is_running():
                if payload is not None and self._fresh(payload):
                    self._seen_status = True
                    self._last = dict(payload)
                    return dict(payload)
                state = "crashed" if self._seen_status else "starting"
            else:
                state = "crashed"
            result = {"state": state}
            if payload:
                result.update({k: v for k, v in payload.items() if k != "state"})
            self._last = dict(result)
            return dict(result)
        finally:
            self._lock.release()

    def _read_status(self) -> dict | None:
        """Содержимое status.json или None, если файла нет/он битый."""
        try:
            with open(self.status_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _fresh(payload: dict) -> bool:
        ts = payload.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            return False
        return time.time() - ts <= STATUS_MAX_AGE

    def _wait_paused(self, timeout: float) -> bool:
        """Дождаться, пока движок применит тёплый кадр (state: paused)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            payload = self._read_status()
            if (payload is not None and payload.get("state") == "paused"
                    and self._fresh(payload)):
                return True
            time.sleep(0.02)
        return False
