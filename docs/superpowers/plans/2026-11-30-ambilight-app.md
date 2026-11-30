# Ambilight App Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Превратить рабочий скрипт `ambilight.py` в портативный `Ambilight.exe` для Windows, который незнакомый владелец Yeelight Screen Light Bar Pro запускает двойным кликом и получает работающую подсветку без Python и правки конфига.

**Architecture:** Один `.exe` с двумя режимами. GUI (tkinter + pystray) читает настройки из `%APPDATA%\Ambilight\config.json`, сам находит лампу сканом подсети и запускает дочерний процесс `Ambilight.exe --engine --config … --log … --status … --pause-file …`. Движок — существующий `ambilight.py` с механическими правками (пути, флаги, запись статуса, пауза); вся логика цвета и UDP/TCP-протокола не меняется.

**Tech Stack:** Python 3.11, mss, numpy, tkinter, pystray, Pillow, pytest, PyInstaller (onefile, windowed), GitHub Actions.

**Spec:** `docs/specs/2026-11-30-ambilight-app-design.md`

## Global Constraints

- Windows 10/11 x64; Python 3.11; без прав администратора.
- Порты: TCP 55443 (команды, ~60/мин), UDP 55444 (поток цвета).
- Обнаружение: скан `<prefix>.1–254` по TCP 55443, таймаут 0.35 с, 96 потоков; подходят модели, начинающиеся с `lamp`.
- Пути: конфиг `%APPDATA%\Ambilight\config.json`; `%LOCALAPPDATA%\Ambilight\ambilight.log`, `ambilight-error.log`, `status.json`.
- Ключи конфига (ровно эти): `ip, fps, mode, top, zones, bright, saturation, min_bright, shutdown, smooth_ms, device_model, autostart, language, paused`.
- Статус (`status.json`, перезапись раз в 2 с): `ts, state, ip, udp, last_frame_ts, error`.
- `state` ∈ `connected | tcp_fallback | lamp_silent | paused | stopped | crashed`.
- `zones` — целое 1–4, без округления импортированных значений; для новых установок `shutdown = "rear"`.
- Движок: флаги `--engine`, `--config`, `--log`, `--status`, `--pause-file`; запуск без аргументов сохраняет прежнее поведение (файлы рядом со скриптом).
- Пауза: поток цветов стоит, лампа в тёплом белом (`WARM`), процесс жив, флаг `paused` переживает перезапуск.
- Выключение ПК — только watcher движка (`WM_QUERYENDSESSION`); GUI не вмешивается.
- Интерфейс RU/EN по `GetUserDefaultUILanguage`; первая версия `1.0.0`; лицензия MIT.

## Review Focus

1. **Лампа в другой подсети или на другом адаптере.** Скан идёт только по одной /24; человек видит «лампа не найдена», хотя она доступна. Ожидание: при неудаче — понятная подсказка и поле ручного ввода IP.
2. **Старый движок держит UDP-сессию.** Пока жива сессия, лампа игнорирует TCP: поиск и `--restore` молча не работают. Ожидание: миграция сначала штатно останавливает старый движок.
3. **Выключение ПК при паузе или с открытым окном.** Лампу должен гасить watcher движка, а не GUI. Ожидание: после shutdown оба канала выключены.
4. **Импортированные `zones: 2` или `4`.** Окно не должно молча приводить их к 1 или 3 — иначе подпись про крутилку врёт. Ожидание: значение сохраняется и показывается.
5. **IP лампы сменился (DHCP после ребута роутера).** Ожидание: статус «лампа не отвечает» и предложение найти заново, а не вечное «Готово».

## File Structure

```
ambilight-app/
├─ src/
│  ├─ ambilight.py      движок (копия рабочей версии + механические правки)
│  ├─ app.py            окно, трей, меню, связка частей
│  ├─ supervisor.py     запуск/остановка движка, чтение status.json
│  ├─ settings.py       модель настроек: defaults, from/to dict, валидация
│  ├─ discover.py       скан подсети, get_prop, фильтр моделей
│  ├─ autostart.py      ключ HKCU Run
│  ├─ paths.py          каталоги, конфиг, импорт старого config.json
│  ├─ i18n.py           строки RU/EN
│  └─ single.py         мьютекс второго экземпляра
├─ assets/icon.ico
├─ tests/
├─ build.ps1
├─ version.txt
├─ .github/workflows/build.yml
├─ LICENSE, README.md, CHANGELOG.md
```

---

### Task 1: Каркас репозитория, пути и конфиг

**Files:**
- Create: `src/paths.py`, `tests/test_paths.py`, `requirements.txt`, `requirements-dev.txt`, `pytest.ini`
- Create: `src/ambilight.py` (копия `C:\Users\qweq_\Documents\ambilight\ambilight.py`)

**Interfaces:**
- Consumes: ничего.
- Produces: `paths.app_config_path() -> Path`, `paths.local_dir() -> Path`, `paths.load_config() -> dict`, `paths.save_config(cfg: dict) -> None`, `paths.import_legacy(paths_: list[Path]) -> dict | None`, константа `paths.DEFAULT_CONFIG: dict`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_paths.py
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
    a = tmp_path / "a.json"; b = tmp_path / "b.json"
    b.write_text('{"fps": 15, "zones": 4}', encoding="utf-8")
    assert paths.import_legacy([a, b])["zones"] == 4
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_paths.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'paths'`

- [ ] **Step 3: Implement `src/paths.py`**

`DEFAULT_CONFIG` со всеми ключами из Global Constraints (`shutdown="rear"`, `zones=3`, `fps=30`, `bright=100`, `saturation=1.5`, `min_bright=0`, `smooth_ms=200`, `mode="top"`, `top=0.15`, `ip=""`, `device_model=""`, `autostart=False`, `language=""`, `paused=False`). `load_config` — defaults + файл поверх, битый JSON игнорируется. `import_legacy` — первый существующий файл, `json.load`, без исключений.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_paths.py -v`
Expected: PASS, 4 passed

- [ ] **Step 5: Commit**

```bash
git add src/paths.py src/ambilight.py tests/test_paths.py requirements*.txt pytest.ini
git commit -m "feat: repo scaffold, config paths and legacy import"
```

---

### Task 2: Поиск лампы в сети

**Files:**
- Create: `src/discover.py`, `tests/test_discover.py`

**Interfaces:**
- Consumes: ничего.
- Produces: `discover.Lamp` (dataclass: `ip: str, model: str, power: str`), `discover.parse_reply(raw: bytes) -> dict`, `discover.probe(ip: str, timeout: float = 0.35) -> Lamp | None`, `discover.find_lamps(prefix: str, *, timeout: float = 0.35, workers: int = 96, probe=probe) -> list[Lamp]`, `discover.local_prefix() -> str`.

- [ ] **Step 1: Write the failing test**

```python
def test_parse_reply_reads_positional_result():
    raw = b'{"id":1,"result":["on","lamp15"]}\r\n'
    assert discover.parse_reply(raw) == {"power": "on", "model": "lamp15"}

def test_parse_reply_returns_empty_on_garbage():
    assert discover.parse_reply(b"HTTP/1.1 200 OK") == {}

def test_find_lamps_filters_non_lamp_models(monkeypatch):
    fake = {"192.168.1.10": discover.Lamp("192.168.1.10", "lamp15", "on"),
            "192.168.1.11": discover.Lamp("192.168.1.11", "desk-lamp", "on")}
    monkeypatch.setattr(discover, "probe", lambda ip, timeout=0.35: fake.get(ip))
    assert [l.ip for l in discover.find_lamps("192.168.1")] == ["192.168.1.10"]

def test_find_lamps_scans_254_addresses(monkeypatch):
    seen = []
    monkeypatch.setattr(discover, "probe", lambda ip, timeout=0.35: seen.append(ip))
    discover.find_lamps("10.0.0")
    assert len(seen) == 254 and seen[0] == "10.0.0.1" and seen[-1] == "10.0.0.254"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_discover.py -v`
Expected: FAIL — `No module named 'discover'`

- [ ] **Step 3: Implement `src/discover.py`**

`probe` — TCP 55443, `get_prop ["power","model"]`, `parse_reply`, отбрасывает всё, где модель не `lamp*`. `find_lamps` — `ThreadPoolExecutor(max_workers=workers)`, `ex.map`, только успешные. `local_prefix` — через `socket.socket(...).connect(("192.168.1.10", 55443))` и `getsockname()`; при ошибке — `""`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_discover.py -v`
Expected: PASS, 4 passed

- [ ] **Step 5: Живая проверка**

Run: `python -c "import sys; sys.path.insert(0,'src'); import discover; print(discover.find_lamps(discover.local_prefix()))"`
Expected: список с `192.168.1.10 lamp15` (на машине автора)

- [ ] **Step 6: Commit**

```bash
git add src/discover.py tests/test_discover.py
git commit -m "feat: find yeelight lamps by scanning tcp 55443"
```

---

### Task 3: Строки RU/EN

**Files:**
- Create: `src/i18n.py`, `tests/test_i18n.py`

**Interfaces:**
- Consumes: ничего.
- Produces: `i18n.STRINGS: dict[str, dict[str, str]]`, `i18n.detect_language() -> str` (`"ru"|"en"`), `i18n.set_language(code: str) -> None`, `i18n.tr(key: str, **kw) -> str`.

- [ ] **Step 1: Write the failing test**

```python
def test_every_key_exists_in_both_languages():
    assert set(i18n.STRINGS["ru"]) == set(i18n.STRINGS["en"])

def test_tr_formats_placeholders(monkeypatch):
    i18n.set_language("en")
    assert "192.168.1.10" in i18n.tr("lamp_line", ip="192.168.1.10", model="lamp15")

def test_tr_falls_back_to_key_on_unknown(monkeypatch):
    i18n.set_language("en")
    assert i18n.tr("no_such_key") == "no_such_key"

def test_detect_language_reads_locale(monkeypatch):
    monkeypatch.setattr(i18n, "_ui_language", lambda: 0x419)   # ru-RU
    assert i18n.detect_language() == "ru"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_i18n.py -v`
Expected: FAIL — `No module named 'i18n'`

- [ ] **Step 3: Implement `src/i18n.py`**

Ключи минимум: `app_title, lamp_line, status_connected, status_tcp, status_silent, status_paused, status_stopped, status_crashed, find, zones, zones_1, zones_3, zones_note, brightness, saturation, strip, advanced, mode, fps, min_bright, shutdown, shutdown_all, shutdown_rear, pause, resume, autostart, restart, exit, searching, not_found, found_one, found_many, manual_ip, lan_hint, non_lamp_warning`. `_ui_language` — `ctypes.windll.kernel32.GetUserDefaultUILanguage()`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_i18n.py -v`
Expected: PASS, 4 passed

- [ ] **Step 5: Commit**

```bash
git add src/i18n.py tests/test_i18n.py
git commit -m "feat: ru/en strings"
```

---

### Task 4: Правки движка — флаги, статус, пауза

**Files:**
- Modify: `src/ambilight.py` (`main`, `argparse`-блок, путь лога и pid, цикл)
- Create: `tests/test_engine_cli.py`

**Interfaces:**
- Consumes: `paths` не нужен — пути приходят аргументами.
- Produces: флаги `--engine`, `--config PATH`, `--log PATH`, `--status PATH`, `--pause-file PATH`; функции `write_status(path: str, payload: dict) -> None`, `pause_requested(path: str) -> bool`.

- [ ] **Step 1: Write the failing test**

```python
import json, subprocess, sys
ENGINE = [sys.executable, "src/ambilight.py"]

def test_status_file_written_with_contract_keys(tmp_path):
    status = tmp_path / "status.json"
    subprocess.run(ENGINE + ["--engine", "--ip", "127.0.0.1", "--seconds", "1",
                             "--status", str(status)], timeout=60)
    data = json.loads(status.read_text(encoding="utf-8"))
    assert set(data) >= {"ts", "state", "ip", "udp", "last_frame_ts", "error"}
    assert data["ip"] == "127.0.0.1"

def test_pause_file_keeps_engine_alive(tmp_path):
    pause = tmp_path / "pause.flag"; pause.write_text("1")
    status = tmp_path / "status.json"
    subprocess.run(ENGINE + ["--engine", "--ip", "127.0.0.1", "--seconds", "2",
                             "--status", str(status), "--pause-file", str(pause)], timeout=60)
    assert json.loads(status.read_text(encoding="utf-8"))["state"] == "paused"

def test_config_flag_is_honoured(tmp_path):
    cfg = tmp_path / "c.json"; cfg.write_text('{"ip": "127.0.0.1", "fps": 15}')
    status = tmp_path / "status.json"
    subprocess.run(ENGINE + ["--engine", "--config", str(cfg), "--seconds", "1",
                             "--status", str(status)], timeout=60)
    assert json.loads(cfg.read_text(encoding="utf-8"))["fps"] == 15
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_engine_cli.py -v`
Expected: FAIL — `unrecognized arguments: --engine --status --pause-file`

- [ ] **Step 3: Implement**

- `--engine` — просто переключатель: при нём не открывается консоль-вывод (в `--windowed` `sys.stdout is None`, поэтому `print` оборачивается в no-op, если stdout отсутствует).
- `--config` → глобальная `CONFIG`; `--log` → путь лога (по умолчанию как сейчас).
- `--status` → писать JSON раз в 2 с и при смене состояния; `state` вычисляется: `paused` при существующем pause-файле, иначе `connected`/`tcp_fallback` по наличию `udp.token`, `lamp_silent` если кадров нет > 10 с, `stopped` при выходе по `--seconds`.
- `--pause-file` → в цикле: если файл есть — не отправлять цвета, один раз отправить тёплый (`bg_set_scene WARM 35`), кадры не считать.
- Логика цвета, UDP/TCP и watcher не меняются.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_engine_cli.py -v`
Expected: PASS, 3 passed

- [ ] **Step 5: Проверить, что старые запуски не сломались**

Run: `python src/ambilight.py --probe`
Expected: печатает три зоны, лампа не тронута

- [ ] **Step 6: Commit**

```bash
git add src/ambilight.py tests/test_engine_cli.py
git commit -m "feat(engine): headless flags, status file, pause flag"
```

---

### Task 5: Модель настроек

**Files:**
- Create: `src/settings.py`, `tests/test_settings.py`

**Interfaces:**
- Consumes: `paths.DEFAULT_CONFIG`.
- Produces: `settings.Settings` (dataclass), `Settings.from_dict(d) -> Settings`, `Settings.to_dict() -> dict`, `Settings.zones_label() -> str`, `Settings.clamp() -> Settings`.

- [ ] **Step 1: Write the failing test**

```python
def test_from_dict_keeps_zones_2_and_4():
    assert settings.Settings.from_dict({"zones": 2}).zones == 2
    assert settings.Settings.from_dict({"zones": 4}).zones == 4

def test_clamp_bounds_values():
    s = settings.Settings.from_dict({"zones": 9, "bright": 200, "top": 2.0}).clamp()
    assert (s.zones, s.bright, s.top) == (4, 100, 1.0)

def test_roundtrip_keeps_unknown_keys_out():
    d = settings.Settings.from_dict({"ip": "1.2.3.4", "junk": 1}).to_dict()
    assert d["ip"] == "1.2.3.4" and "junk" not in d
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_settings.py -v`
Expected: FAIL — `No module named 'settings'`

- [ ] **Step 3: Implement `src/settings.py`**

Поля = ключи конфига. `clamp`: `zones 1..4`, `bright 0..100`, `saturation 1.0..2.5`, `top 0.05..1.0`, `fps 5..60`, `min_bright 0..50`, `smooth_ms 20..1000`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_settings.py -v`
Expected: PASS, 3 passed

- [ ] **Step 5: Commit**

```bash
git add src/settings.py tests/test_settings.py
git commit -m "feat: settings model with clamping"
```

---

### Task 6: Супервизор движка

**Files:**
- Create: `src/supervisor.py`, `tests/test_supervisor.py`, `tests/fake_engine.py`

**Interfaces:**
- Consumes: `settings.Settings`, `paths`.
- Produces: `supervisor.Supervisor(engine_cmd: list[str], config_path: Path, log_path: Path, status_path: Path, pause_path: Path)`; методы `start() -> None`, `stop(timeout: float = 5.0) -> None`, `restart() -> None`, `status() -> dict`, `is_running() -> bool`.

- [ ] **Step 1: Write the failing test**

```python
def test_start_writes_status_and_stop_terminates(tmp_path):
    cmd = [sys.executable, "tests/fake_engine.py"]
    sup = supervisor.Supervisor(cmd, tmp_path / "c.json", tmp_path / "l.log",
                                tmp_path / "s.json", tmp_path / "p.flag")
    sup.start()
    time.sleep(1.5)
    assert sup.status()["state"] == "connected"
    sup.stop()
    assert not sup.is_running()

def test_status_is_crashed_when_status_file_is_stale(tmp_path):
    sup = supervisor.Supervisor([], tmp_path / "c.json", tmp_path / "l.log",
                                tmp_path / "s.json", tmp_path / "p.flag")
    (tmp_path / "s.json").write_text('{"ts": 0, "state": "connected"}')
    assert sup.status()["state"] == "crashed"
```

`tests/fake_engine.py` — пишет `status.json` с `{"ts": time.time(), "state": "connected", ...}` раз в 0.5 с и живёт до SIGTERM.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_supervisor.py -v`
Expected: FAIL — `No module named 'supervisor'`

- [ ] **Step 3: Implement `src/supervisor.py`**

`start` — `subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW)`. `stop` — сначала `pause.flag` + `terminate()`, через `timeout` — `kill()`. `status` — читает `status.json`; если файла нет или `ts` старше 10 с → `{"state": "crashed"}`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_supervisor.py -v`
Expected: PASS, 2 passed

- [ ] **Step 5: Commit**

```bash
git add src/supervisor.py tests/test_supervisor.py tests/fake_engine.py
git commit -m "feat: engine supervisor with status and crash detection"
```

---

### Task 7: Автозапуск и второй экземпляр

**Files:**
- Create: `src/autostart.py`, `src/single.py`, `tests/test_autostart.py`, `tests/test_single.py`

**Interfaces:**
- Produces: `autostart.enable(exe_path: Path) -> None`, `autostart.disable() -> None`, `autostart.is_enabled(exe_path: Path) -> bool`; `single.acquire(name: str) -> object | None`, `single.release(handle) -> None`.

- [ ] **Step 1: Write the failing test**

```python
def test_enable_disable_roundtrip(monkeypatch):
    monkeypatch.setattr(autostart, "VALUE_NAME", "AmbilightTest")
    autostart.enable(Path(r"C:\Apps\Ambilight.exe"))
    assert autostart.is_enabled(Path(r"C:\Apps\Ambilight.exe"))
    autostart.disable()
    assert not autostart.is_enabled(Path(r"C:\Apps\Ambilight.exe"))

def test_single_instance_blocks_second():
    h1 = single.acquire("Local\\AmbilightTestX")
    assert h1 is not None
    assert single.acquire("Local\\AmbilightTestX") is None
    single.release(h1)
    assert single.acquire("Local\\AmbilightTestX") is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_autostart.py tests/test_single.py -v`
Expected: FAIL — `No module named 'autostart'`

- [ ] **Step 3: Implement**

`autostart` — `winreg` HKCU Run, значение `"<exe>" --minimized`, в тестах имя подменяется. `single` — `CreateMutexW` + `GetLastError() == 183`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_autostart.py tests/test_single.py -v`
Expected: PASS, 2 passed

- [ ] **Step 5: Commit**

```bash
git add src/autostart.py src/single.py tests/test_autostart.py tests/test_single.py
git commit -m "feat: HKCU autostart and single instance mutex"
```

---

### Task 8: Окно и трей

**Files:**
- Create: `src/app.py`, `tests/test_app_window.py`

**Interfaces:**
- Consumes: `settings`, `paths`, `supervisor`, `autostart`, `single`, `i18n`, `discover`.
- Produces: `app.AmbilightApp(config_path, status_path, ...)`, `app.AmbilightApp.build()` (создаёт виджеты), `app.AmbilightApp.run()`, `app.AmbilightApp.apply(settings) -> None`.

- [ ] **Step 1: Write the failing test**

```python
def test_window_builds_with_imported_zones_2(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text('{"ip": "192.168.1.10", "zones": 2}', encoding="utf-8")
    app = app_module.AmbilightApp(cfg, tmp_path / "status.json")
    app.build()
    assert app.zones_var.get() == 2          # значение не приведено к 1/3
    app.destroy()

def test_status_line_follows_state(tmp_path):
    app = app_module.AmbilightApp(tmp_path / "c.json", tmp_path / "s.json")
    app.build()
    app.set_status({"state": "tcp_fallback"})
    assert i18n.tr("status_tcp") in app.status_var.get()
    app.destroy()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_app_window.py -v`
Expected: FAIL — `No module named 'app'`

- [ ] **Step 3: Implement `src/app.py`**

Собирает окно по макету из спеки: строка лампы + «Найти», статус, радио 1/3, три слайдера, сворачиваемый «Дополнительно» (режим, зоны 1–4, fps, мин. яркость, при выключении), «Пауза», «Автозапуск». Крестик → скрыть в трей (`WM_DELETE_WINDOW`). Трей — `pystray` в отдельном потоке: «Открыть», «Пауза/Продолжить», «Выход» (стоп движка + тёплый свет). Первый запуск: нет `ip` → автопоиск через 1.5 с. Статус обновляется `after(2000, ...)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_app_window.py -v`
Expected: PASS, 2 passed

- [ ] **Step 5: Ручная проверка**

Run: `python -m src.app`
Expected: окно, «Найти лампу» находит `192.168.1.10`, подсветка реагирует, крестик скрывает в трей

- [ ] **Step 6: Commit**

```bash
git add src/app.py tests/test_app_window.py
git commit -m "feat: settings window and tray"
```

---

### Task 9: Переезд со старой установки

**Files:**
- Modify: `src/app.py` (вызов миграции при старте)
- Create: `src/migrate.py`, `tests/test_migrate.py`

**Interfaces:**
- Consumes: `paths.import_legacy`.
- Produces: `migrate.run(exe_dir: Path, startup_dir: Path, kill_old=<callable>) -> dict` — возвращает `{"stopped_old": bool, "removed_lnk": bool, "imported": bool}`.

- [ ] **Step 1: Write the failing test**

```python
def test_migration_stops_old_engine_removes_lnk_and_imports(tmp_path):
    exe_dir = tmp_path / "app"; exe_dir.mkdir()
    (exe_dir / "config.json").write_text('{"ip": "10.0.0.5", "zones": 3}', encoding="utf-8")
    startup = tmp_path / "Startup"; startup.mkdir()
    lnk = startup / "Ambilight.lnk"; lnk.write_text("x")
    calls = []
    res = migrate.run(exe_dir, startup, kill_old=lambda: calls.append(1) or True)
    assert res == {"stopped_old": True, "removed_lnk": True, "imported": True}
    assert not lnk.exists() and calls == [1]

def test_migration_is_noop_when_nothing_to_do(tmp_path):
    startup = tmp_path / "Startup"; startup.mkdir()
    assert migrate.run(tmp_path / "app", startup, kill_old=lambda: False) == {
        "stopped_old": False, "removed_lnk": False, "imported": False}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_migrate.py -v`
Expected: FAIL — `No module named 'migrate'`

- [ ] **Step 3: Implement `src/migrate.py`**

Порядок: остановить старый движок (переданный `kill_old` инкапсулирует поиск процесса с `ambilight.py`, запись `stop.flag` и ожидание), удалить `Startup\Ambilight.lnk`, импортировать конфиг из `exe_dir/config.json` и известной папки скрипта (`C:\Users\<user>\Documents\ambilight\config.json` — вычислять через `Path.home()`, а не хардкодом), записать результат в новый конфиг. Повторный запуск ничего не меняет.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_migrate.py -v`
Expected: PASS, 2 passed

- [ ] **Step 5: Commit**

```bash
git add src/migrate.py src/app.py tests/test_migrate.py
git commit -m "feat: migrate from the old script install"
```

---

### Task 10: Сборка, CI и документация

**Files:**
- Create: `build.ps1`, `version.txt`, `assets/icon.ico`, `.github/workflows/build.yml`, `README.md`, `LICENSE`, `CHANGELOG.md`

**Interfaces:**
- Consumes: всё приложение.
- Produces: `dist\Ambilight.exe`, GitHub Release по тегу `v*`.

- [ ] **Step 1: Собрать локально**

`build.ps1`: создать `build-venv`, поставить `requirements.txt` + `pyinstaller`, запустить
`pyinstaller --onefile --windowed --icon assets/icon.ico --name Ambilight --version-file version.txt --noupx src/app.py`.

Run: `powershell -File build.ps1`
Expected: `dist\Ambilight.exe`, размер 30–60 МБ

- [ ] **Step 2: Проверить exe**

Run: `Start-Process dist\Ambilight.exe`
Expected: окно, автопоиск лампы, подсветка работает; в Диспетчере задач процесс `Ambilight`

- [ ] **Step 3: Проверить, что старая установка не мешает**

Run: `Get-CimInstance Win32_Process -Filter "Name='ambilight.exe'"` после первого запуска `Ambilight.exe`
Expected: ни одного процесса старого скрипта, ярлык в Startup удалён

- [ ] **Step 4: CI**

`.github/workflows/build.yml`: `on: push: tags: ['v*']`, `windows-latest`, `setup-python 3.11`, `pip install -r requirements.txt pyinstaller`, шаг `build.ps1`, `softprops/action-gh-release` с `dist/Ambilight.exe` и `SHA256SUMS.txt`.

- [ ] **Step 5: Документация**

`README.md` — что это, скриншот окна, «скачать exe → запустить → найти лампу», про SmartScreen («Подробнее → Выполнить всё равно»), про крутилку (3 зоны блокируют её на видео), требования (Windows 10/11, одна сеть с лампой, LAN Control), сборка из исходников. `LICENSE` — MIT. `CHANGELOG.md` — 1.0.0.

- [ ] **Step 6: Commit**

```bash
git add build.ps1 version.txt assets/icon.ico .github README.md LICENSE CHANGELOG.md
git commit -m "build: onefile exe, release workflow and docs"
```

---

## Self-Review

**Spec coverage:** автообнаружение (Task 2), окно и «Дополнительно» (Task 8), пауза и трей (Task 8), статус (Task 6), автозапуск (Task 7), миграция (Task 9), сборка и релиз (Task 10), импорт конфига (Task 1), движок-флаги (Task 4), i18n (Task 3), второй экземпляр (Task 7), shutdown остаётся у движка (Task 4 не трогает watcher, Task 8 явно не перехватывает).

**Review Focus tests:** (1) другая подсеть — Task 2 `test_find_lamps_scans_254_addresses` + ручная проверка; (2) старая сессия — Task 9 `test_migration_stops_old_engine_removes_lnk_and_imports`; (3) shutdown при паузе — Task 4 (pause не отключает watcher) + Task 8 (GUI не перехватывает); (4) `zones: 2/4` — Task 5 и Task 8 `test_window_builds_with_imported_zones_2`; (5) смена IP — Task 6 `test_status_is_crashed_when_status_file_is_stale` + Task 8 статус «лампа не отвечает».
