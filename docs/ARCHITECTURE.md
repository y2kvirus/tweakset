# Tweakset architecture

How the app is put together, for anyone changing it. The Python package is still called `gamemode` (the app's working name); the user-facing name is Tweakset everywhere else.

## Processes and exes

`build.ps1` runs PyInstaller on `gamemode.spec` and produces one onedir folder, `dist\Tweakset\`, with three exes sharing `_internal\`:

| Exe | Entry | Manifest | Role |
|---|---|---|---|
| `Tweakset.exe` | `game_mode_app.py` | asInvoker | The windowed app and tray icon. Elevates itself at start. |
| `tweakset-cli.exe` | `gamemode_cli.py` | asInvoker | Console CLI. Talks to the running app over its command pipe, so it needs no UAC prompt. Starts the app (one prompt) only when none is running. |
| `TweaksetRestore.exe` | `gamemode_restore.py` | requireAdministrator | Reverts the journal without the GUI; `--uninstall` also removes the logon task. No GUI libraries. |

Each exe carries a version resource read from `gamemode/__init__.py` (`__version__`, the only place the version lives). UPX is off on every exe and on COLLECT: a packed admin app that creates a scheduled task and a named pipe looks like malware to antivirus heuristics.

### Elevation

`game_mode_app.py` calls `core/elevation.ensure_admin()` before importing any GUI library. Elevated: continue. Another instance running: hand the arguments over the pipe and exit, with no prompt. Otherwise: relaunch with ShellExecute "runas"; a declined prompt gets a message box explaining why and exits 3.

### Single instance and the command pipe

`core/instance.py` holds a named mutex `Local\Tweakset.SingleInstance.<user>` and a ctypes named pipe `\\.\pipe\Tweakset.Command.<user>`. The pipe has a protected DACL (SYSTEM and Administrators full, the current user read/write without `FILE_CREATE_PIPE_INSTANCE`), `FILE_FLAG_FIRST_PIPE_INSTANCE`, and rejects remote clients. Messages are JSON, never pickle, because the receiver runs elevated:

- `{"argv": [...]}` from a second launch
- `{"cmd": "status" | "activate" | "restore", "profile"?, "dry_run"}` from the CLI, answered with `{"ok", "code", "log", "message"}`; any other command is refused.

CLI exit codes: 0 ok / active, 1 errors, 2 usage or unknown profile, 3 unreachable or UAC declined, 4 busy, 5 normal, 6 active with another profile.

## Package layout

- `gamemode/core/`: everything that isn't a screen.
  - `module.py`: the `Module` base class, `Item`, `Context`. `registry.py` discovers every `Module` subclass in `gamemode/modules/` with pkgutil and validates ids, kinds and tiers.
  - `orchestrator.py`: `activate`, `restore`, crash recovery (`settle_previous_boot`, `recover_stale`, `settle_empty`), `restore_everything` (the restore tool), `apply_persistent` / `undo_persistent`, `uninstall`.
  - `journal.py`: the change journal (`journal.json`). `fileio.py` writes JSON atomically.
  - `config.py` (settings), `profiles.py` (`ProfileStore`), `starter_profiles.py`, `machine.py` (the machine pack).
  - `safety.py`: what may never be targeted (see Safety contract).
  - `proc.py`, `sysinfo.py`, `perf.py`: handle-free process enumeration, per-process memory/CPU via `NtQuerySystemInformation`, per-process VRAM via PDH counters.
  - `watcher.py` (process and fullscreen triggers, dead-man restore), `hotkey.py` (`RegisterHotKey`), `volumekeys.py` (the volume and mute keys while Explorer is closed), `autostart.py` (the logon task), `library.py` (local game library scan).
  - `checks.py`, `preflight.py`: read-only probes for the Ready? screen. `gpu.py`, `display.py`, `coretemp.py`, `anticheat.py`: read-only hardware and driver state.
  - `gamefolder.py`: a folder on a profile's app list (`match_executables`) stands for the game programs in it, so a renamed `.exe` is still found. `ProfileStore` turns folders into program names, and everything under the folder is protected by its path. It only lists files, on a thread.
  - `stats.py`, `session.py`, `history.py`: system-wide samples, before/after snapshots, `history.jsonl`.
  - `logfmt.py`: log lines carry a result marker (`"\x1f" + OK/DONE/SKIP/OFF/WOULD/FAIL`) that only the UI renders; everything else prints `logfmt.plain(line)`.
- `gamemode/modules/`: one file per optimization.
- `gamemode/ui/`: the window (see UI).
- `gamemode/cli.py`, `gamemode/restore_tool.py`: the two console tools.

## Modules

A new optimization is one new file in `gamemode/modules/` with a `Module` subclass that sets `id`. The registry, default config, profiles and screens pick it up.

- `kind`: `session` (applied on activate, reverted on restore) or `persistent` (Apply / Undo on the System screen, never touched by activate/restore).
- `risk_tier`: `safe` and `moderate` default on, `aggressive` and `experimental` default off.
- `anticheat_safe = False`: skipped while a game with kernel anti-cheat runs.
- `confirm_text`: a persistent module asks before Apply and Undo.

The contract every module follows:

1. **Dry run.** Log the intended action, change nothing, and report rows with `ctx.preview(what, before, after)` so Preview can list them.
2. **Journal first.** Call `ctx.record(prior)` before changing anything, and `ctx.discard(entry)` if the change failed.
3. **Exact revert.** `revert(entry, ctx)` checks the live state first and restores exactly the journaled value. Return `True` to clear the entry. Return `GaveUp(text)` to clear it when another try wouldn't help; the text goes in the session report.
4. **Processes only through the context.** Use `ctx.processes()` (protected PIDs and exempt names removed) or `ctx.process_tree(roots)` (adds children, re-checking each), never `proc.snapshot()` directly. Identify targets with `ProcessTarget` (name and install-path glob).

Journal entries carry the boot time and whether the change survives a reboot. At start, entries a reboot already reset are dropped; anything left is offered as a restore, never reverted without a click. `orchestrator.activate` sets the journal's active flag before the first module, so an activation that dies part way is offered as a restore next time.

### Reopen closed apps

`close_apps` journals one entry that lists the apps to open again, before it closes the first one. `closeplan.reopens(cfg)` decides whether it does: on for a profile with `"auto_activate": true`, off for the others, and the switch on the close checklist overrides it in that activation's copy of the config. Nothing about it is saved in the profile.

Restore starts each app through `core/userstart.py`, a one-off scheduled task with `LeastPrivilege`, because Tweakset itself runs elevated. `close_shell` opens Explorer the same way. Apps reopen after every other revert (`revert_last`), so the displays, services and taskbar are back when they start. A Store app's `.exe` can't be started by path, so its app ID is read from the package manifest before it closes, and Explorer starts it as `shell:AppsFolder\<app ID>`. An app that's already running is left alone. An app that doesn't come back gets one try, because an entry that stays journaled would keep Tweakset on and stop the next automatic activation. The watcher doesn't count a reopened app as started by you (`Watcher.reopened`), so it can't activate another profile. Local AI servers never reopen here (`stop_ai_servers` restarts the ones with a task). A password manager that an **Aggressive** profile closed does.

## Safety contract

- Nothing opens a handle to a process before its name has cleared the exempt and game checks. Enumeration (`proc`, `sysinfo`, `perf`) is handle-free.
- `safety.blocked_reason(name)` refuses anti-cheat, security and antivirus software, VPNs, password managers, accessibility tools, script hosts, core Windows processes and Tweakset itself. Every way to add a target (settings, profiles, Discover, the machine pack) goes through it; the registry refuses a module with a blocked item and the sanitizer strips blocked names.
- One category can be lifted: a profile marked **Aggressive** in Edit profile (`"aggressive": true`) may close password managers (`safety.OVERRIDABLE`). `orchestrator.lifted_blocks` returns them only when the profile isn't a protected-game profile and `anticheat.scan()` read the service list and found no kernel anti-cheat (an unreadable list lifts nothing). Only `activate` and the close checklist pass the result to `build_context`. It reaches `close_apps`, Discover's **Add to profile** and the `close_apps` section of the profile sanitizer; `ctx.process_tree` takes a lifted process only under a root of the same category. Trimming, the GPU screen's **Close** and every other category ignore it. Modules with `aggressive_only` (Main display only, Close Explorer during the game) run only when the override is in effect.
- While an **Aggressive** profile is on and none of its listed apps run, `Watcher._unlisted_game` takes an app that has filled the screen for `fullscreen_trigger.min_seconds` for the session's game. These never count: apps on `fullscreen_trigger.ignore` (common browsers, video players and chat apps), local AI servers, names `safety.may_be_taken_for_the_game` refuses, apps on a **Protected game** profile's list, and programs in the Windows folder, such as the lock screen. A maximized window isn't full screen. One app counts at a time: a listed app that starts, or another app that fills the screen that long, takes its place, because the first one may have been a launcher or a chat app. The app belongs to the session, so its exit restores and the dead-man timer waits for it. While an app that may be the game fills the screen, the session doesn't end and `close_shell` doesn't open Explorer. `safety.set_running_games` makes every app taken exempt while it runs, and `close_shell` closes Explorer for the current one. It isn't saved to the profile. Nothing turns on because of it: that's the fullscreen trigger's job.
- `close_shell` is the only module that closes a blocked core Windows process: the names in `safety.SHELL_PROCESSES`, through `safety.shell_closable`, matched by Windows folder and sign-in session. `blocked_reason` still refuses those names, so nothing else can target them. Activation only starts its `Keeper` thread, because you need the taskbar to start the game. The Keeper closes the shell 30 seconds after one of the profile's apps appears, or after the watcher takes a full-screen app for the game, and opens Explorer 10 seconds after they're gone, whatever the watcher setting is. It waits for a visible Explorer copy window, but not for a hidden one, because Explorer keeps finished copy windows hidden. It ignores local AI servers, and it opens Explorer mid-game if kernel anti-cheat starts, or if you turn on dry run or turn off the switch or **Aggressive** (`follow()`). Restore and `App._exit_now()` also open Explorer. "Open" means the taskbar window exists, because a folder window can run without a taskbar. It starts through a one-off scheduled task with `LeastPrivilege` and normal priority, because Task Scheduler's default priority is low and every app started from the desktop would inherit it. Explorer is also what turns the volume and mute keys into a volume change, so the Keeper holds a `VolumeKeys` while Explorer is closed. It registers the keys with `RegisterHotKey`, with every mix of Shift, Ctrl and Alt because a game often has one held down, and steps the default playback device through `IAudioEndpointVolume`. It gives the keys back before Explorer opens.
- Processes under a game library folder (Steam, Xbox, Epic, EA, GOG, Riot, Ubisoft) are protected games by path.
- The protection lists are a union of the built-in lists, the machine pack, the user's never-touch list and the games scan. A pack can widen them, never narrow them.
- No priority, affinity, EcoQoS or MMCSS changes, anywhere. `registry` refuses a module id containing "priority" and `tests/test_phase4.py` fails on any such API.

## Data

`%LOCALAPPDATA%\Tweakset\` (or `GAMEMODE_DATA_DIR`, which tests and scripts use for a scratch folder): `settings.json` (only the values that differ from the defaults), `profiles\*.json`, `journal.json`, `machine.json` (the optional machine pack), `history.jsonl`, `activity.log` (the Activity Log; at 512 KB it becomes `activity.old.log`). Installs from before the rename used `%LOCALAPPDATA%\GameModeApp\`; the app renames it once at start, after taking the single-instance lock.

Precedence: built-in defaults, then the machine pack's settings, then `settings.json`. The machine pack is untrusted input: size-capped, validated key by key, names literal, health URLs loopback only, and a key containing "priority" is stripped at any depth.

## UI

The window is a customtkinter root holding a stack of read-only `tk.Text` panes (header, message line, body, docked log, status bar) drawn like a terminal. Screens (`ui/scr_*.py`) are data: `build(cols)` returns a `View` of styled segments, keys and embedded windows, with no Tk or system calls, so tests measure them in character cells. Clicks are tag bindings; live values are rewritten in place by tag.

- Threading: activate and restore run on a worker thread; its log lines and any call from another thread (pipe, hotkey, tray, poller) reach Tk only through `App._call_soon`, drained on the Tk thread. Nothing calls `run_hidden` or a module's `probe()` on the Tk thread.
- `ui/poller.py`: one background thread for power plan, probes, RAM and session samples, plus the shown screen's own task.
- Tray: pystray's thread isn't a daemon, so every exit goes through `App._exit_now()` (stops the poller and the tray, then `os._exit(0)`). There are no tray notifications; results go to the activity log.
- Colors: segments and screens carry color roles (`term.TEXT`, `term.ACTION`...), never colors. `ui/term.py` holds every theme in `THEMES`, and `term.hexcolor(role)` is the only way a color reaches Tk. `Shell.apply_theme` recolors every pane in place. A new theme sets every role in `term.ROLES`, and its text roles keep 4.5:1 contrast on every background (`tests/test_themes.py`).
- `ui/winresize.py`: a window subclass pauses Tcl event servicing while the border is dragged, so the window resizes smoothly and lays out once on release. Never call tkinter inside that subclass procedure: it aborts the process.
- Wording: short and plain. Lead with the verb or the fact, no internal names, no "(s)".

## Tests

`py -m pytest tests`. `tests/conftest.py` blocks every call that could change or probe the real system (`run_hidden`, so schtasks and PowerShell too; process termination; working-set trims; registry writes; local AI server APIs; DNS; display and power APIs) and stubs GPU and sensor reads to "nothing available". A test that needs one of them supplies a fake.

- `test_privacy.py` and `test_clean_install.py` scan for a private denylist when one is present and skip otherwise.
- `test_phase11_golden.py` compares a dry run of every profile with a developer's machine pack against a recording; it skips without a pack.
