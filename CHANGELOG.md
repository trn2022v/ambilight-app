# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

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
