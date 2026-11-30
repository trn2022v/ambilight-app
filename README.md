# Ambilight

Подсветка Yeelight Screen Light Bar Pro цветами того, что происходит на экране.
Один `.exe`, без установки, без Python, без аккаунта и облака.

> **Не связано с Yeelight и Philips.** Это независимый проект. Yeelight,
> Philips и Ambilight — торговые марки их владельцев.

---

## По-русски

### Что это

Программа снимает цвета с верхней полосы экрана (или со всего экрана, или по
краям) и отправляет их на лампу Yeelight по локальной сети, 30 кадров в
секунду. Лампа находится сама: сканирование подсети по TCP 55443 и проверка
модели (`lamp*`). Вводить IP руками нужно только если автопоиск не сработал.

Возможности:

- окно настроек на 380×420: лампа, статус, зоны, яркость, насыщенность, полоса;
- автопоиск лампы и ручной ввод IP;
- пауза (лампа в тёплом белом, крутилка свободна) и мгновенное продолжение;
- значок в трее: открыть, пауза, выход;
- автозапуск при входе в Windows (без прав администратора);
- интерфейс RU/EN по языку системы;
- при первом запуске подхватывает настройки старой скриптовой установки.

<!-- Скриншот окна: положить файл docs/screenshot.png и раскомментировать строку ниже. -->
<!-- ![Окно Ambilight](docs/screenshot.png) -->

### Быстрый старт

1. Скачайте `Ambilight.exe` со страницы [Releases](../../releases).
2. Запустите. Windows покажет предупреждение SmartScreen — см. ниже.
3. Нажмите **Найти лампу**. Если лампа в той же сети и LAN Control включён,
   она найдётся за пару секунд, и подсветка заработает.
4. Если ламп несколько — выберите нужную из списка. Если ни одной — введите
   IP вручную (IP виден в приложении Yeelight или в списке клиентов роутера).

Крестик сворачивает окно в трей, подсветка продолжает работать. Выход —
только через меню значка в трее: при выходе программа возвращает лампе тёплый
свет.

### SmartScreen: «Windows защитила ваш компьютер»

Файл не подписан цифровой подписью. Сертификат подписи кода стоит от 100 до
300 долларов в год — для бесплатного открытого проекта это неоправданно.
Поэтому SmartScreen показывает «Неизвестный издатель»:

**Подробнее → Выполнить всё равно**.

Это не значит, что в файле вирус: весь исходный код лежит в этом
репозитории, а `.exe` собирается из него автоматически на GitHub Actions при
каждом теге. Хэш файла публикуется рядом с релизом в `SHA256SUMS.txt` —
можете сравнить.

Если Windows ругается сильнее обычного (например, антивирус удаляет файл),
скачайте исходники и соберите сами — см. «Сборка из исходников». Ложные
срабатывания на PyInstaller-сборки случаются; UPX в сборке отключён именно
чтобы их было меньше.

### Крутилка на лампе

- **1 зона** — один цвет на всю планку, `bg_set_scene`. Крутилка и пульт
  работают всегда.
- **3 зоны** — три цвета по длине планки, `set_segment_rgb`. Лампа блокирует
  крутилку и пульт примерно на секунду после каждого пакета, поэтому при
  видеоуправление с пульта/крутилки замирает. Для статичной картинки это
  незаметно.

Окно честно пишет это под переключателем зон. Если крутилка важна — оставьте
1 зону.

### Требования

- Windows 10 или 11, x64;
- компьютер и лампа в одной локальной сети (один роутер, без гостевого
  изолированного Wi-Fi);
- в приложении Yeelight включён **LAN Control** (в некоторых прошивках —
  «Управление по локальной сети»);
- модель из семейства Yeelight Screen Light Bar (проверено на `lamp15`,
  YLTD003). Другие модели Yeelight могут работать, но не проверялись;
  предупреждение об этом программа покажет, но запуск не запретит.

Права администратора не нужны. Настройки хранятся в
`%APPDATA%\Ambilight\config.json`, лог и состояние — в
`%LOCALAPPDATA%\Ambilight\`.

### Сборка из исходников

Нужны Windows и Python 3.11 (x64).

```powershell
git clone <этот-репозиторий> ambilight-app
cd ambilight-app
powershell -ExecutionPolicy Bypass -File build.ps1
```

`build.ps1` создаст окружение `build-venv`, поставит зафиксированные версии из
`requirements.txt` и PyInstaller, соберёт `dist\Ambilight.exe` (около 30 МБ) и
напечатает путь и размер. Сборка без установки Python не получится — для
запуска скачанного `.exe` Python не нужен.

Запуск из исходников без сборки:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python src\app.py
```

Тесты:

```powershell
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
```

### Лицензия

MIT, см. [LICENSE](LICENSE). Делайте что хотите, только сохраните текст
лицензии. Гарантий нет: программа управляет светом в вашей комнате на ваш
страх и риск.

---

## In English

### What it is

Ambilight mirrors the colors of your screen onto a Yeelight Screen Light Bar
Pro over the local network — no account, no cloud, no Python, one portable
`.exe` for Windows 10/11 x64.

It samples the top strip of the screen (or the whole screen, or the edges) and
streams the color to the lamp at up to 30 fps. The lamp is discovered
automatically by scanning the local /24 subnet on TCP 55443 and checking the
model (`lamp*`); manual IP entry is only a fallback.

Features: a single 380×420 settings window, auto-discovery, pause (lamp goes
warm white, the physical dial stays responsive), tray icon (open / pause /
exit), autostart at login without administrator rights, RU/EN UI chosen by the
system language, and import of settings from the old script-based install on
first run.

<!-- Screenshot: drop docs/screenshot.png and uncomment the line below. -->
<!-- ![Ambilight window](docs/screenshot.png) -->

### Quick start

1. Download `Ambilight.exe` from [Releases](../../releases).
2. Run it. Windows SmartScreen will warn you — see below.
3. Click **Find lamp** (Найти лампу). If the lamp is on the same network and
   LAN Control is enabled it shows up within a couple of seconds and the
   backlight starts.
4. Several lamps? Pick one from the list. None? Type the IP manually — it is
   visible in the Yeelight app or in your router's client list.

The close button hides the window to the tray; the backlight keeps running.
Exit only from the tray menu, which also returns the lamp to warm white.

### SmartScreen and code signing

The exe is not code-signed: a certificate costs $100–300 per year, which a
free open-source project cannot justify. SmartScreen therefore says "Unknown
publisher" — click **More info → Run anyway**.

The full source is in this repository and the exe is built from it by GitHub
Actions on every `v*` tag. `SHA256SUMS.txt` is published with each release so
you can verify the download. UPX is disabled in the build to reduce false
antivirus positives; if your AV still flags it, build from source.

### The physical dial

- **1 zone** — one color for the whole bar (`bg_set_scene`); the dial and
  remote keep working at all times.
- **3 zones** — three colors along the bar (`set_segment_rgb`); the lamp
  ignores the dial and remote for about a second after every packet, so with
  video playing the physical controls feel stuck. Fine for a static picture.

Pick 1 zone if you use the dial.

### Requirements

- Windows 10 or 11, x64;
- PC and lamp on the same local network;
- **LAN Control** enabled in the Yeelight app;
- a Yeelight Screen Light Bar model (verified on `lamp15`, YLTD003). Other
  Yeelight models may work but are untested — the app warns, but does not
  block them.

No administrator rights. Settings live in `%APPDATA%\Ambilight\config.json`;
logs and status in `%LOCALAPPDATA%\Ambilight\`.

### Building from source

Windows and Python 3.11 (x64):

```powershell
git clone <this-repository> ambilight-app
cd ambilight-app
powershell -ExecutionPolicy Bypass -File build.ps1
```

`build.ps1` creates `build-venv`, installs the pinned `requirements.txt` plus
PyInstaller, and produces `dist\Ambilight.exe` (~30 MB). Running from source:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python src\app.py
```

Tests: `.venv\Scripts\python -m pytest -q` after
`pip install -r requirements-dev.txt`.

### License

MIT — see [LICENSE](LICENSE). No warranty.

### Disclaimer

This project is not affiliated with, endorsed by or supported by Yeelight or
Philips. Yeelight, Philips and Ambilight are trademarks of their respective
owners.
