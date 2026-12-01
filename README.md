# Ambilight for Yeelight

Подсветка Yeelight Screen Light Bar Pro цветами того, что происходит на экране.
Один `.exe`, без установки, без Python, без аккаунта и облака.

> **Не связано с Yeelight и Philips.** Это независимый проект. Yeelight,
> Philips и Ambilight — торговые марки их владельцев.

---

## По-русски

### Что это

Программа снимает цвета с верхней полосы экрана (или со всего экрана, или по
краям) и отправляет их на лампу Yeelight по локальной сети, 30 кадров в
секунду. Если UDP-поток открыть не удаётся, приложение честно переходит на
TCP-резерв — 1 кадр в 1,5 секунды: цвет остаётся, плавность падает. Лампа
находится сама: сканирование подсети по TCP 55443 и проверка
модели (`lamp*`). Вводить IP руками нужно только если автопоиск не сработал.

Возможности:

- компактное окно настроек (около 380×420 при масштабе 100 %, растёт под
  длинные подписи): лампа, статус, зоны, яркость, насыщенность, полоса;
- автопоиск лампы и ручной ввод IP;
- пауза (лампа в тёплом белом, крутилка свободна) и мгновенное продолжение;
- значок в трее: открыть, пауза, выход;
- автозапуск при входе в Windows (без прав администратора);
- интерфейс RU/EN по языку системы;
- при первом запуске подхватывает настройки старой скриптовой установки.

<!-- Скриншот окна -->
![Окно Ambilight](docs/screenshot.png)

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
каждом релизном теге `v*`. Хэш файла публикуется рядом с релизом в
`SHA256SUMS.txt`. Проверить скачанное можно так:

```powershell
certutil -hashfile .\Ambilight.exe SHA256
Get-FileHash .\Ambilight.exe -Algorithm SHA256
```

Строка в `SHA256SUMS.txt` выглядит как `<hash>  Ambilight.exe` (два пробела
между хэшем и именем файла). Хэш из `certutil` или `Get-FileHash` должен
совпасть с ней; регистр букв не важен.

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

### Особенности железа

Всё ниже измерено на живой YLTD003 (прошивка 38). Пригодится, если пишете
свой контроллер: половина этого не описана нигде.

| Что ведёт себя неожиданно | Как на самом деле | Что делает приложение |
|---|---|---|
| SSDP, порт 1982 | не отвечает вообще | ищет лампу сканом TCP 55443 за ~1 с |
| `set_bright` через UDP-сессию | молча игнорируется | яркость идёт по TCP |
| `set_ct_abx` через UDP-сессию | работает | температура идёт там же |
| Яркость и питание | принимаются только **до первого** `set_segment_rgb` в сессии; сегменты потом её не сбрасывают, но и не восстанавливают | уровень и свет ставятся один раз в начале сессии |
| Передний белый свет | отдельное свойство `main_power`: `set_power` его не трогает, `set_main_power` не поддерживается | состояние читается, меняется только `toggle` |
| Новые TCP-подключения | после серии лампа перестаёт отвечать на ~30 с | одно постоянное соединение, переподключение только при обрыве |
| Простаивающий TCP-сокет | лампа его закрывает, а запись в него ошибки не даёт | после каждой команды читается ответ — так и ловится обрыв |
| Команда в момент кадра | может потеряться, ответ при этом нормальный | значение читается обратно и при расхождении команда повторяется |
| `get_prop` | работает и во время цветового потока | так проверяется, применилась ли команда |
| UDP-сессия | не присылает `props`, физические изменения не видны | приложение не умеет «уступать» крутилке само |
| Захват экрана | `BitBlt` падает с «файл не найден», когда рабочий стол недоступен (заблокирован, монитор выключен, старт до входа) | кадр пропускается, через 10 с статус «экран недоступен», дальше всё возвращается |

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
git clone https://github.com/trn2022v/ambilight-app.git ambilight-app
cd ambilight-app
powershell -ExecutionPolicy Bypass -File build.ps1
```

Если репозиторий живёт в другом аккаунте, замените `trn2022v` на его
имя — или скачайте ZIP с исходниками со страницы Releases и распакуйте его.

`build.ps1` создаст окружение `build-venv`, поставит зафиксированные версии из
`requirements.txt` и `requirements-dev.txt` (PyInstaller тоже зафиксирован),
соберёт `dist\Ambilight.exe` (около 30 МБ) и напечатает путь и размер. Сборка
без установки Python не получится — для запуска скачанного `.exe` Python не
нужен. Для сборки на другой версии Python есть ключ `-AllowAnyPython`, но
рабочая и проверенная версия — 3.11.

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

Ambilight for Yeelight mirrors the colors of your screen onto a Yeelight Screen Light Bar
Pro over the local network — no account, no cloud, no Python, one portable
`.exe` for Windows 10/11 x64.

It samples the top strip of the screen (or the whole screen, or the edges) and
streams the color to the lamp at up to 30 fps. If UDP is unavailable the app
falls back to TCP at one frame per 1.5 s — the colors are there, the motion is
not. The lamp is discovered automatically by scanning the local /24 subnet on
TCP 55443 and checking the model (`lamp*`); manual IP entry is only a fallback.

Features: a compact settings window (about 380×420 at 100% scale, wider
when labels need it), auto-discovery, pause (lamp goes warm white, the
physical dial stays responsive), tray icon (open / pause / exit), autostart
at login without administrator rights, RU/EN UI chosen by the system
language, and import of settings from the old script-based install on first
run.

<!-- Screenshot -->
![Ambilight for Yeelight](docs/screenshot.png)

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
Actions on every release tag `v*`. `SHA256SUMS.txt` is published with each
release; verify the download like this:

```powershell
certutil -hashfile .\Ambilight.exe SHA256
Get-FileHash .\Ambilight.exe -Algorithm SHA256
```

A line in `SHA256SUMS.txt` looks like `<hash>  Ambilight.exe` (two spaces
between the hash and the file name). The hash from `certutil` or
`Get-FileHash` must match it; letter case does not matter. UPX is disabled in
the build to reduce false antivirus positives; if your AV still flags the exe,
build from source.

### The physical dial

- **1 zone** — one color for the whole bar (`bg_set_scene`); the dial and
  remote keep working at all times.
- **3 zones** — three colors along the bar (`set_segment_rgb`); the lamp
  ignores the dial and remote for about a second after every packet, so with
  video playing the physical controls feel stuck. Fine for a static picture.

Pick 1 zone if you use the dial.

### Hardware quirks

Measured on a real YLTD003 (firmware 38). Useful if you write your own
controller: most of this is undocumented.

| Surprising behaviour | What actually happens | What the app does |
|---|---|---|
| SSDP, port 1982 | no answer at all | finds the lamp by scanning TCP 55443, ~1 s |
| `set_bright` over the UDP session | silently ignored | brightness goes over TCP |
| `set_ct_abx` over the UDP session | works | temperature goes the same way |
| Brightness and power | accepted only **before the first** `set_segment_rgb` of a session; segments neither reset nor restore it | level and light are applied once, at the start of a session |
| The white front light | a separate property `main_power`: `set_power` does not touch it, `set_main_power` is unsupported | state is read, changed only with `toggle` |
| New TCP connections | after a burst the lamp stops answering for ~30 s | one persistent connection, reconnect only on a real failure |
| An idle TCP socket | the lamp closes it, and writing to it raises nothing | every command's reply is read — that is how a dead socket is detected |
| A command sent mid-frame | can be dropped while the reply still looks fine | the value is read back and the command repeated once on a mismatch |
| `get_prop` | keeps working during the colour stream | that is how a command is confirmed |
| The UDP session | sends no `props`, so physical changes are invisible | the app cannot "step aside" for the dial on its own |
| Screen capture | `BitBlt` fails with "file not found" when there is no desktop (locked, display off, before login) | the frame is skipped, the status says "screen unavailable" after 10 s, everything resumes |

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
git clone https://github.com/trn2022v/ambilight-app.git ambilight-app
cd ambilight-app
powershell -ExecutionPolicy Bypass -File build.ps1
```

If the repository lives under a different account, replace `trn2022v`
with its name, or download the source ZIP from the Releases page.

`build.ps1` creates `build-venv`, installs the pinned `requirements.txt` and
`requirements-dev.txt` (PyInstaller is pinned there too), and produces
`dist\Ambilight.exe` (~30 MB). Builds on a Python other than 3.11 are possible
with `-AllowAnyPython`, but 3.11 is the tested version. Running from source:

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
