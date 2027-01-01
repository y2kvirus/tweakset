# Tweakset: contributor notes

Read this before changing anything. `docs/ARCHITECTURE.md` explains how the app fits together; this file holds the rules that every change keeps.

## What this is

Tweakset is a Windows tray app (Python 3.14, customtkinter, pystray, psutil, PyInstaller) that applies and reverts pre-session performance tweaks with per-item switches, profiles and an activity log. It runs elevated and everything stays on the PC.

- Tests: `py -m pytest tests`. The test setup blocks every call that could change or probe the real system; a test that needs one supplies a fake.
- Build: `powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1` → `dist\Tweakset\`.
- Data: `%LOCALAPPDATA%\Tweakset\`. Set `GAMEMODE_DATA_DIR` to point the app or a script at a scratch folder.

## Working contract

- Every module implements dry run: log the intended action, report Preview rows with `ctx.preview`, change nothing.
- Every module journals the prior value before applying (`ctx.record`) and reverts to exactly that.
- Develop and test under dry run. Try live changes on a machine you can afford to reset.
- A new optimization is one new file in `gamemode/modules/` with a `Module` subclass.
- Values that belong to one PC (names, addresses, thresholds) go in a machine-pack key that `core/machine.py` validates, with a generic default. Nothing PC-specific goes in `gamemode/` or `tests/`.
- Docs (README, docs/) follow the Microsoft Writing Style Guide, with Google's developer documentation style for formatting: sentence-case headings, "you", active voice, contractions, condition before instruction, numbered steps, UI names in **bold**, commands and file names in `code`, descriptive link text, no claims the app can't back up.
- UI and log wording: short and plain, lead with the verb or the fact, no internal names, no "(s)". Keep warnings that change a decision (needs a reboot, drops the network, closes apps).

## Safety rules (never weaken)

1. Never open a handle to a running game's process beyond name and PID enumeration: no priority changes, working-set trims, memory or CPU queries, or suspend. Every module skips the PIDs of protected games.
2. The exempt pattern in `core/safety.py` only ever grows. It covers anti-cheat, the EA launcher, Windows security, core Windows processes and Tweakset itself.
3. No target list may contain anti-cheat or security software, Xbox input services, VPN clients or password managers. `safety.blocked_reason` is the gate for every way of adding a target. The only exception, added at the owner's request for games without anti-cheat: a profile the user marks **Aggressive** (`"aggressive": true`) may close password managers the user adds to it (`safety.OVERRIDABLE`). Never together with `"anticheat"`, never while kernel anti-cheat runs or the service list can't be read, closing only (never trimming, never as another app's child process). An app closed this way may open again when the session ends, like any other app the session closed (owner's request). Nothing else is overridable, and this exception doesn't widen. Separately, and also at the owner's request, one module (`close_shell`) may close the Windows shell processes in `safety.SHELL_PROCESSES` while an **Aggressive** profile's game runs, under the same conditions, and opens Explorer again without administrator rights. The game is an app on the profile's list or, also at the owner's request, an unlisted app that fills the screen while the profile is on and none of its listed apps run. `safety.blocked_reason` still refuses them everywhere else, and that list doesn't grow.
4. No kernel drivers in this app (no WinRing0, RyzenAdj or LibreHardwareMonitor). Use NVML, WMI, performance counters, or Core Temp's shared memory when Core Temp runs.
5. Global hotkeys use `RegisterHotKey` only, never a low-level keyboard hook.
6. Never change Defender settings or scan schedules. Reading status is fine.
7. No audio modules. The only exception, added at the owner's request: while `close_shell` keeps Explorer closed, `core/volumekeys.py` does Explorer's job for the volume and mute keys (default playback device, one step per press). It never touches audio software, services or other audio settings.
8. Never connect, disconnect or reconfigure a VPN, and never create or change firewall rules.
9. Never read API keys or tokens belonging to other programs. Restart local AI servers only through their own scheduled tasks.
10. Never trim the working set of a local AI server.
11. Anything the app relaunches runs de-elevated. The app itself runs as admin.
12. No priority changes of any kind, for any process or thread: no CPU, I/O or memory priority, EcoQoS or power throttling, affinity, IFEO PerfOptions or MMCSS. Module ids containing "priority" are refused and `tests/test_phase4.py` fails if the code calls those APIs.

## Out of scope, always

No accounts, telemetry, internet calls, online optimization database, auto-updater, registry cleaner, driver updater, overlay, DLL injection, FPS-boost percentage claims, game launcher or tray notifications. Local diagnostics are fine: localhost APIs, `nvidia-smi` / NVML, and DNS test lookups.
