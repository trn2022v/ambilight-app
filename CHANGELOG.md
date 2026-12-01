# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [1.3.2] - 2026-12-01

### Fixed

- The «Дополнительно» section no longer has its own scrollbar: every row is
  visible at once and the window grows only in height.
- The advanced rows are laid out in two columns, so expanding the section no
  longer doubles the window width.
## [1.3.1] - 2026-12-01

### Fixed

- The window could be shorter than its own content, hiding the footer row —
  «Пауза», «Диагностика» and the autostart checkbox were cut off at the bottom
  edge (most visible at 125 % scaling). The window now measures its content
  after layout and clamps itself to 90 % of the screen.
## [1.3.0] - 2026-12-01

### Added

- **Monitor selection** — the app can follow a specific screen instead of
  always the primary one.
- **Schedule** — turn the backlight off and on at chosen times, including
  windows that cross midnight.
- **Global hotkey** `Ctrl+Alt+P` toggles pause from anywhere.
- **Update check** — once a day the app compares itself with the latest GitHub
  release and shows a muted link when a newer version exists.
- **Diagnostics** — one button with the version, config and log paths, the live
  engine status, and a copy-to-clipboard.

### Changed

- **Adaptive frame rate**: the engine captures at `fps_idle` (default 10)
  while the picture is still and returns to `fps` on the first real change.
  Measured on an idle desktop: 6.8 % → **1.9 %** of one core.
- **Live settings**: saturation, zones, strip, mode, brightness limits,
  smoothing, frame rates and monitor apply without restarting the engine.
- **Front light without a restart**: brightness, temperature and on/off now
  re-open the UDP session in place instead of restarting the whole engine.
## [1.2.1] - 2026-12-01

### Added

- A small muted version string at the bottom of the window. The number is
  written by the build from the release tag (`build.ps1 -Version`), so it can
  never drift from the release; a run from source shows `dev`.
## [1.2.0] - 2026-12-01

### Added

- On/off for the main (white) light — a button in the «Свет» card. This model
  exposes the front light as `main_power` and only accepts the relative
  `toggle` command, early in a session, so the app reads the current state,
  toggles only if it differs, confirms the result and remembers the choice in
  `front_on`.
## [1.1.2] - 2026-12-01

### Fixed

- The backlight brightness slider now actually changes the light. The lamp
  honours `bg_set_bright` only **before the first** `set_segment_rgb` of a
  UDP session and silently drops it afterwards; the engine sent it the other
  way round, so the level never landed (and the dark-scene dimming never
  worked either). The level is now applied once per session, before the first
  frame, and re-applied after every session reopen.
## [1.1.1] - 2026-12-01

### Fixed

- The engine no longer crashes when the screen cannot be captured — a locked
  session, a switched-off display, or starting at logon before the desktop
  exists used to raise BitBlt: file not found and pop a modal error box. The
  frame is now skipped, the status line says "screen unavailable" after ten
  seconds, and everything resumes on the first successful capture.
- Front light: brightness and colour temperature are applied reliably. The lamp
  drops a command that arrives mid-frame, and it rate-limits new TCP
  connections, so the engine now keeps one persistent connection and confirms
  each command by reading the value back, retrying once.
## [1.1.0] - 2026-12-01

The window is now dark and card-based, and the lamp's front light finally has
controls of its own.

### Added

- **Front light card.** Brightness (1–100 %) and colour temperature
  (2700–6500 K) sliders for the lamp's main light. Values apply as you drag,
  are remembered in `config.json`, and are re-applied when the engine starts.
  The engine reads them from `front.json` over its live UDP session (new
  `--front-file` flag; no TCP, which the lamp ignores while UDP is open).
- **Language switch.** A `РУ | EN` control in the header re-renders every
  visible string immediately and remembers the choice in `config.json`.
- **Two-zone option.** Zones are now `1 / 2 / 3` plus the existing custom
  spinbox (2–4); `zones: 2` is kept exactly and no longer folded into 1 or 3.

### Changed

- **Dark, modern window.** Palette in one place, Segoe UI, rounded cards drawn
  on a canvas (Lamp, Backlight, Light), generous spacing and an accent colour
  on sliders and selected radios. The window stays non-resizable and fits a
  1280×720 screen at 125 % scaling.
- The strip slider is labelled **"Screen strip, %"** / **«Полоса экрана, %»**
  instead of the ambiguous "Strip".

## [1.0.1] - 2026-11-30

The product is now called **Ambilight for Yeelight** in the window title, in the
tray tooltip, in Task Manager and in the release name. The file is still
`Ambilight.exe` so existing download links, the autostart entry and the
migration path keep working.

### Changed

- Display name is "Ambilight for Yeelight" (version resource, window, releases).
- The release build takes its version from the git tag, so `v1.0.1` ships an
  exe that reports 1.0.1 instead of a hard-coded number.

## [1.0.0] - 2026-11-30

First public release.

### Added

- Portable one-file `Ambilight.exe` for Windows 10/11 x64 (GUI and hidden
  engine in the same binary), with a proper version resource so Task Manager
  shows `Ambilight` instead of `Python`.
- Settings window (380×420): lamp line, engine status, zone choice, brightness,
  saturation, top-strip height, and a collapsed "Advanced" section (mode,
  zones, fps, minimum brightness, behavior on PC shutdown).
- Automatic lamp discovery by scanning the local subnet on TCP 55443 and
  checking the `lamp*` model, with manual IP entry and a multi-lamp picker.
- Engine supervisor as a child process: live restart on setting changes,
  crash detection, and a truthful status line ("Connected over UDP",
  "TCP fallback", "Lamp not responding", "Stopped", "Engine crashed").
- Pause: the lamp goes warm white, the physical dial stays free, and the
  paused state survives a restart.
- Tray icon: open, pause, exit; the window's close button hides it to the tray.
- Autostart at login via `HKCU\...\Run` (no administrator rights), re-pointed
  to the exe's new location on every launch.
- Single-instance guard for the window; a second launch focuses the first one.
- RU/EN interface chosen by the system language.
- One-time migration from the old script install: stops the old engine
  cleanly, removes its Startup shortcut, imports its `config.json` and
  enables autostart for the new exe.
- GitHub Actions release workflow: on a `v*` tag it runs the test suite,
  builds the exe, smoke-tests engine mode, writes `SHA256SUMS.txt` and
  publishes the release.
- Documentation in Russian and English: SmartScreen warning, the physical-dial
  limitation with 3 zones, requirements and build-from-source instructions.

### Known limitations

- Windows only; macOS and Linux are out of scope.
- Yeelight only (BYO protocol); other vendors are out of scope.
- With 3 zones the lamp blocks its dial and remote for about a second after
  each packet, so physical controls only feel right on a static picture.
- The exe is unsigned, so SmartScreen shows "Unknown publisher".
- No auto-update: a new version means downloading a new exe.
