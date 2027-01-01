# Tweakset

Tweakset gets your Windows PC ready for a game or another heavy session, then restores it when you're done. It closes the apps you choose, pauses Windows Update and background services, switches to a faster power plan, and turns off a few distractions. Turn it off and every change goes back to how it was.

Tweakset runs entirely on your PC. It has no account, no telemetry, and no updater, and it doesn't connect to the internet.

![The Tweakset main screen, with the Gaming profile picked and the Activate button](docs/screenshots/01-main.png)

<details>
<summary>More screenshots</summary>

![Preview, listing each change Tweakset would make with its current and new value](docs/screenshots/02-preview.png)

![The Modules screen, with a switch for each change](docs/screenshots/03-modules.png)

![The Ready? screen, checking the PC before a session](docs/screenshots/04-ready.png)

![The first step of first-run setup](docs/screenshots/05-setup.png)

</details>

## What it changes

You turn each change on or off, and save your choices as profiles. Tweakset comes with Gaming, Creative / Render, Local LLM, and Photo editing profiles, and you can add your own.

These changes last for one session. Tweakset reverts them when you turn it off:

- Closes the background apps you choose, including their helper processes. If you want, it opens them again afterwards
- Stops local AI servers such as Ollama, then restarts the ones it stopped
- Pauses Windows Update and non-essential services
- Switches to a faster power plan
- Trims the memory of idle background apps
- Turns off Xbox Game Bar popups and capture, visual effects, and Enhance Pointer Precision
- Turns off every display except the main one, for a profile you mark **Aggressive** that includes **Main display only**
- Closes Explorer (the taskbar, desktop, and folder windows), Start, search, taskbar flyouts, and the touch keyboard while your game runs, for a profile you mark **Aggressive** that includes **Close Explorer during the game**. The taskbar and desktop come back after the game, but the folder windows you had open don't. Your keyboard's volume and mute keys keep working in the meantime, without the on-screen volume bar
- Takes an app that fills the screen for 20 seconds for your game, if none of the profile's own apps run, while a profile you mark **Aggressive** is on. That way, a game or launcher you haven't added yet works too, and everything is undone when it closes. Parts of Windows and common browsers, video players and chat apps don't count
- Flushes the DNS cache and logs checks such as free space, VRAM, and the GPU link

These changes stay until you undo them on the **System** screen: power plan settings (USB selective suspend and core parking), global timer resolution, and Ethernet power saving.

Before you start, **Ready?** checks your PC and **Preview** lists every change Tweakset would make. After a session, **History** shows its memory, VRAM, and temperature.

## What it never does

- Never touches a running game's process. Tweakset only reads process names. While a game with kernel anti-cheat runs, it also skips memory trimming.
- Never closes or changes anti-cheat, antivirus, or security software, VPNs, accessibility tools, or core Windows processes. The one exception is Explorer, Start, search, taskbar flyouts, and the touch keyboard, and only when you turn on **Close Explorer during the game** in an **Aggressive** profile.
- Never closes a password manager unless you mark a profile **Aggressive** and add the app to it. **Aggressive** does nothing for a protected game or while kernel anti-cheat runs.
- Never changes process priority, CPU affinity, or power throttling for any app.
- Never installs drivers, injects code into other programs, or shows an overlay.
- Never changes Defender, firewall, or VPN settings.
- Never deletes files to "clean" your PC, including the shader cache.
- Never promises an FPS gain. It removes background load, and how much that helps depends on your PC.

## Requirements

- Windows 11, 64-bit (x64). Windows 10 22H2 might work, but it isn't tested.
- An administrator account. Tweakset asks for permission when it starts, because stopping services, switching power plans, and closing apps that run as administrator all need it.

## Install

1. Download the latest zip file from the [Releases page](../../releases).
2. Check that the zip file's SHA-256 hash matches the `.sha256` file next to it.
3. Extract the zip file to a folder, for example `C:\Program Files\Tweakset`.
4. Run `Tweakset.exe`. The first time, it helps you choose your apps and games.

Releases aren't code-signed yet, so Windows SmartScreen might warn you about an unknown publisher. To run Tweakset anyway, select **More info**, then **Run anyway**. You can also build it from source.

## Use Tweakset

- To turn Tweakset on, choose a profile and select **Activate**. To restore your PC, select it again.
- To open the closed apps again when Tweakset turns off, turn on **Reopen them when Tweakset turns off** on the screen that lists the apps before they close. It applies to that session only. For a profile with **Activate automatically**, it's already on. Apps start fresh, without administrator rights, and local AI servers don't reopen this way.
- To turn Tweakset on or off from anywhere, press Ctrl+Alt+G. You can change the shortcut in **Options**.
- To change the colors, go to **Options** and select **Theme**. Each press steps to the next theme: Pacific Night, SoCal Sunset, Paper (light) or High Contrast.
- To have Tweakset offer itself when you start a game, add the game to a profile. When the game closes, Tweakset can turn itself off.
- If a game's `.exe` name changes with updates or loaders, add its folder instead. In **Edit profile**, enter the folder under **Auto-match executables**, for example `C:\Games\My Game`. For a folder named after its version, use `*`, for example `C:\Games\MyLoader-*`.
- To see what Tweakset did in an earlier run, open `%LOCALAPPDATA%\Tweakset\activity.log`.
- To control Tweakset from a script, use `tweakset-cli.exe --status`, `--activate [--profile NAME]`, or `--restore`. To see what would happen without changing anything, add `--dry-run`.

## Restore and uninstall

When you turn Tweakset off, it reverts every change it made. Apps it closed open again only if you chose that. If Tweakset closed or your PC crashed while it was on, Tweakset offers to restore the next time it starts.

If Tweakset won't start, run `TweaksetRestore.exe` from the Tweakset folder. It reverts every change Tweakset recorded.

To uninstall Tweakset:

1. Quit Tweakset from its tray icon.
2. In the Tweakset folder, run:

   ```
   TweaksetRestore.exe --uninstall
   ```

   This reverts every change and removes the logon task.
3. Delete the data folder, `%LOCALAPPDATA%\Tweakset`.
4. Delete the Tweakset folder.

## Machine packs

A machine pack holds settings for one PC, such as games to protect, a local AI server's restart task, the network adapter to tune, and check thresholds. It's an optional JSON file. To import one, go to **Options** > **Machine pack**. A pack can add protections, but it can't remove the built-in ones.

## Build from source

Before you start, install these on a Windows PC:

- Python 3.14, 64-bit
- Git

To build Tweakset:

1. Clone this repository and open a terminal in its folder.
2. Install the pinned dependencies:

   ```
   py -m pip install -r requirements-dev.txt
   ```

3. Run the tests. They never change your system, because the test setup blocks every call that could.

   ```
   py -m pytest tests
   ```

4. Build the app:

   ```
   powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1
   ```

The build is in `dist\Tweakset\`. To learn how the app fits together, see [the architecture notes](docs/ARCHITECTURE.md).

## License

Tweakset is released under the [MIT License](LICENSE). The release also includes third-party software under its own licenses, listed in `THIRD_PARTY_NOTICES.md` in the zip file.
