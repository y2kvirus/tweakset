"""Profiles seeded on first run. Users can edit or delete them afterwards.

Activation skips an id with no installed module and logs it, so a starter
can list a module ahead of the phase that builds it. gpu_preference was
dropped in Phase 5 and profiles.normalize strips it from old profiles.
cpu_priority, network_priority and disk_priority were removed for good in
Phase 4: rule 12 forbids priority changes of any kind, and profiles.normalize
strips any module id containing "priority".

Phase 12: the starters carry nothing of one particular PC. Gaming matches no
game until the Games tab scan (or the user) adds them; games found by the scan
are protected whether or not a profile lists them. Close targets are all off
by default, so a starter closes only what the user turns on (Ollama is on in
the work starters, where a loaded model competes for RAM). Existing installs
keep their profiles as they are.

"match_executables" are the profile's workload apps. They are protected (no
module closes, trims or opens them) while the profile is active; for profiles
with "anticheat": true they're protected whichever profile is active.
"""

# Local LLM's workload apps. Local AI servers run all day, so the watcher never
# offers a profile when one starts, pack or no pack (watcher.never_trigger).
LOCAL_AI_APPS = ["ollama.exe", "llama-server.exe", "LM Studio.exe", "koboldcpp.exe"]

STARTERS = [
    {
        "name": "Gaming",
        "description": "Close the background apps you pick, stop local AI servers, pause services and "
                       "Windows Update, visual effects and Game Bar off, a high-performance power plan, "
                       "background and VRAM checks. Add your games from the Games tab.",
        "modules": ["close_apps", "stop_ai_servers", "pause_services", "pause_updates", "flush_dns",
                    "session_checks", "power_plan", "trim_ram", "visual_effects", "game_bar",
                    "pointer_precision", "vram_check"],
        "params": {},
        "power_plan": "ultimate",
        "match_executables": [],
        "anticheat": False,
    },
    {
        "name": "Creative / Render",
        "description": "CPU and RAM headroom for renders and exports. Leaves the network alone.",
        "modules": ["close_apps", "pause_services", "pause_updates", "power_plan", "trim_ram"],
        "params": {
            "close_apps": {"items": {"ollama": True}},
            # Background Transfers is network; leave it running.
            "pause_services": {"items": {"BITS": False}},
        },
        "power_plan": "ultimate",
        "match_executables": ["blender.exe", "Resolve.exe", "HandBrake.exe",
                              "Adobe Premiere Pro.exe", "Adobe Media Encoder.exe", "AfterFX.exe"],
        "anticheat": False,
    },
    {
        "name": "Local LLM",
        "description": "Frees system RAM for a local model: closes the apps you pick. The local AI "
                       "servers stay running and are never trimmed.",
        "modules": ["close_apps", "pause_services", "pause_updates", "power_plan", "trim_ram"],
        "params": {
            "close_apps": {"items": {"ollama": False}},
        },
        "power_plan": "ultimate",
        # Protected while this profile is active: never closed or trimmed.
        "match_executables": list(LOCAL_AI_APPS),
        "anticheat": False,
    },
    {
        "name": "Photo editing",
        "description": "RAM and disk headroom. Leaves the network alone for uploads and backups.",
        "modules": ["close_apps", "pause_services", "pause_updates", "power_plan", "trim_ram"],
        "params": {
            "close_apps": {"items": {"ollama": True}},
            "pause_services": {"items": {"BITS": False}},
        },
        "power_plan": "ultimate",
        "match_executables": ["Lightroom.exe", "Photoshop.exe"],
        "anticheat": False,
    },
]
