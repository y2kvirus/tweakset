"""activate / restore / startup recovery. Each takes a `log(msg)` callback so the
GUI, and later a CLI, can drive the same code."""
from gamemode.core import anticheat, elevation, logfmt, proc, registry, safety
from gamemode.core.journal import Journal, same_boot
from gamemode.core.module import SESSION, Context, GaveUp, reboot_notice
from gamemode.core.logfmt import DONE, FAIL, SKIP


def build_context(cfg, log, journal, changes=None, allow_blocked=frozenset()) -> Context:
    """`allow_blocked`: categories lifted for this session. Only activate and
    the close checklist pass it (lifted_blocks); every other caller gets
    none, so restore, Free RAM and the screens never read the service list
    for it."""
    names = cfg.get("protected_executables", ())
    return Context(cfg=cfg, log=log, dry_run=bool(cfg.get("dry_run")),
                   protected_pids=safety.protected_pids(names=names),
                   protected_names=safety.normalize_names(names), journal=journal,
                   is_admin=elevation.is_admin(), changes=changes,
                   allow_blocked=frozenset(allow_blocked))


_UNREAD = object()


def lifted_blocks(cfg, scan=_UNREAD) -> frozenset:
    """Blocked categories this session may target: safety.OVERRIDABLE for an
    "aggressive" profile that isn't a protected-game profile while no kernel
    anticheat runs; otherwise none. `scan`: anticheat.scan()'s answer, read
    here when not given. An unreadable service list (None) lifts nothing."""
    profile = cfg.get("profile") or {}
    if not profile.get("aggressive") or profile.get("anticheat"):
        return frozenset()
    if scan is _UNREAD:
        scan = anticheat.scan()
    if scan is None or scan:
        return frozenset()
    return safety.OVERRIDABLE


def _module_map(modules):
    return {m.id: m for m in (registry.all_modules() if modules is None else modules)}


def running_matches(cfg, processes=None) -> list:
    """Names of protected workload apps (the active profile's match list plus
    every anticheat profile's games) that are running now, e.g. ['mygame.exe'].
    Name/PID enumeration only."""
    wanted = safety.normalize_names(cfg.get("protected_executables", ()))
    if not wanted:
        return []
    found = {}
    for _, name in (proc.snapshot() if processes is None else processes):
        if proc.normalize_proc_name(name) in wanted:
            found.setdefault(proc.normalize_proc_name(name), name)
    return sorted(found.values(), key=str.lower)


def activate(cfg, log, journal=None, modules=None, changes=None, outcome=None):
    """Apply the active profile's session modules. Returns {"failed": n}, the
    number of modules that raised. Under dry run, `changes` (a list) collects
    the before/after rows modules report through ctx.preview (Phase 10).
    `outcome` (a dict), when given, gets "applied" and "failed" lists of
    module labels for the session history (Phase 8)."""
    outcome = {} if outcome is None else outcome
    applied, failed_labels = outcome.setdefault("applied", []), outcome.setdefault("failed", [])
    journal = journal or Journal()
    scan = anticheat.scan()
    detected = scan or []
    ctx = build_context(cfg, log, journal, changes, lifted_blocks(cfg, scan))
    log("=== Activating Tweakset ===" + ("  (DRY RUN)" if ctx.dry_run else ""))
    candidates = registry.session_modules() if modules is None else modules
    _log_profile(cfg, log, registry.all_modules() if modules is None else modules)
    profile = cfg.get("profile", {})
    anticheat.describe(detected, log)
    protected_session = bool(profile.get("anticheat")) or bool(detected)
    if profile.get("aggressive") and not ctx.allow_blocked:
        log("  Aggressive settings are off this session")
    try:
        late = running_matches(cfg)
    except OSError:
        late = []
    if late:
        names = ", ".join(late)
        log(f"  Already running: {names}; left untouched.")
    game_now = late[0] if late else None
    if game_now is None and any(m.disruptive and m.is_enabled(cfg) for m in candidates):
        game_now = safety.running_game()
    failed = 0
    # On before the first module journals anything: if the app dies part way,
    # what was journaled is offered as a restore at the next start.
    if not ctx.dry_run:
        journal.set_active(True)
    for m in candidates:
        if not m.is_enabled(cfg):
            continue
        if protected_session and not m.anticheat_safe:
            log(f"  Skipped {m.label}" + SKIP)
            continue
        if m.aggressive_only and not ctx.allow_blocked:
            log(f"  Skipped {m.label}: only for an aggressive profile" + SKIP)
            continue
        if game_now and m.disruptive:
            log(f"  Skipped {m.label}: briefly disrupts the machine and {game_now} is already running" + SKIP)
            continue
        if m.requires_admin and not ctx.is_admin and not ctx.dry_run:
            log(f"  Skipped {m.label}: needs Administrator" + SKIP)
            continue
        try:
            m.apply(ctx.for_module(m))
            applied.append(m.label)
        except Exception as e:
            failed += 1
            failed_labels.append(m.label)
            log(f"  {m.label} failed: {e}" + FAIL)
    log("=== Tweakset ACTIVE ===" + DONE)
    return {"failed": failed}


def _log_profile(cfg, log, installed):
    """Name the profile and skip allowlisted ids with no installed module, so
    profiles can be written ahead of later phases."""
    profile = cfg.get("profile")
    if not profile:
        return
    log(f"Profile: {profile.get('name', '?')}")
    by_id = {m.id: m for m in installed}
    for mid in profile.get("modules", []):
        m = by_id.get(mid)
        if m is None:
            log(f"  Skipped '{mid}': unknown module" + SKIP)
        elif m.kind != SESSION:
            log(f"  Skipped '{mid}': persistent; apply it from System Settings" + SKIP)


def _revert_entries(entries, ctx, journal, by_id, outcome=None):
    """Revert entries newest-first, then those of revert_last modules. Returns the number that failed. `outcome`
    (a dict), when given, gets "reverted", "failed" and "gave_up" lists of
    one-line descriptions (Phase 8's post-session report)."""
    outcome = {} if outcome is None else outcome
    reverted, failed_lines = outcome.setdefault("reverted", []), outcome.setdefault("failed", [])
    failed, last_module = 0, None
    order = sorted(reversed(entries), key=lambda e: getattr(by_id.get(e["module_id"]), "revert_last", False))
    for entry in order:
        m = by_id.get(entry["module_id"])
        if m is None:
            ctx.log(f"  No module {entry['module_id']!r} to revert entry {entry['seq']}; keeping it")
            failed += 1
            failed_lines.append(describe_entry(entry, by_id))
            continue
        what = describe_entry(entry, by_id)
        if m is not last_module and m.revert_heading:
            ctx.log(m.revert_heading)
        last_module = m
        try:
            ok = m.revert(entry, ctx.for_module(m))
        except Exception as e:
            ctx.log(f"  {m.label}: revert failed: {e}" + FAIL)
            ok = False
        if ok and not ctx.dry_run:
            try:
                journal.remove(entry)
            except Exception as e:   # keep going: the older entries still need reverting
                ctx.log(f"  {m.label}: reverted, but couldn't update the journal: {e}" + FAIL)
                ok = False
        if isinstance(ok, GaveUp):
            outcome.setdefault("gave_up", []).append(ok.what)
        elif ok:
            reverted.append(what)
        else:
            failed += 1
            failed_lines.append(what)
    return failed


def restore(cfg, log, journal=None, modules=None, changes=None, outcome=None):
    """Revert this session's journal entries. Returns {"failed": n}, the
    number of entries that stay journaled. `outcome`: see _revert_entries."""
    return _restore(cfg, log, journal or Journal(), modules, changes, journal_entries=None, outcome=outcome)


def _restore(cfg, log, journal, modules, changes, journal_entries, outcome=None):
    ctx = build_context(cfg, log, journal, changes)
    log("=== Restoring Normal Mode ===" + ("  (DRY RUN)" if ctx.dry_run else ""))
    entries = journal.session_entries if journal_entries is None else journal_entries
    if not entries:
        log("Nothing to revert.")
    failed = _revert_entries(entries, ctx, journal, _module_map(modules), outcome)
    if not ctx.dry_run:
        journal.set_active(bool(journal.session_entries))
    if failed:
        log(f"{logfmt.count(failed, 'change')} could not be reverted. "
            "Turn Tweakset off again to retry.")
    log("=== Normal Mode restored ===" + DONE)
    return {"failed": failed}


def settle_empty(cfg, log, journal) -> bool:
    """Startup: the journal is still on from this boot but holds nothing to
    revert (a session that only closed apps, then the app quit while on).
    Turn the flag off so the app starts off. True when it was cleared."""
    now = journal.current_boot_time()
    if not journal.active or not same_boot(journal.active_boot_time, now) or journal.session_entries:
        return False
    dry = bool(cfg.get("dry_run"))
    log("Tweakset was on when the app closed; nothing is left to restore."
        + ("  (DRY RUN)" if dry else ""))
    if not dry:
        journal.set_active(False)
    return not dry


def needs_recovery(journal) -> bool:
    now = journal.current_boot_time()
    if journal.active and not same_boot(journal.active_boot_time, now):
        return True
    return any(not same_boot(e["boot_time"], now) for e in journal.session_entries)


def stale_entries(journal) -> list:
    """Session entries journaled during a previous boot."""
    now = journal.current_boot_time()
    return [e for e in journal.session_entries if not same_boot(e["boot_time"], now)]


def pending_survivors(journal) -> list:
    """Previous-boot entries whose change outlived the reboot (power plan,
    registry): still in effect until reverted. Crash recovery offers these."""
    return [e for e in stale_entries(journal) if e.get("survives_reboot")]


def left_on(journal) -> bool:
    """Tweakset was turned on this boot and the app closed (or crashed)
    without restoring: the journal is active with entries from this boot."""
    now = journal.current_boot_time()
    return (journal.active and same_boot(journal.active_boot_time, now)
            and any(same_boot(e["boot_time"], now) for e in journal.session_entries))


def settle_previous_boot(cfg, log, journal=None, modules=None) -> list:
    """Startup, step 1 of crash recovery (Phase 10). The reboot already undid
    the changes that don't survive one (stopped services, closed apps): drop
    those entries, with a log line each. Returns the survivors, which are
    still in effect; the app offers to revert them (recover_stale does)."""
    journal = journal or Journal()
    if not needs_recovery(journal):
        return []
    dry = bool(cfg.get("dry_run"))
    by_id = _module_map(modules)
    reset = [e for e in stale_entries(journal) if not e.get("survives_reboot")]
    notes = {e["seq"]: by_id[e["module_id"]].reboot_note(e) for e in reset if e["module_id"] in by_id}
    if any(not notes.get(e["seq"]) for e in reset):
        log("Tweakset was still on when Windows last shut down. Already reset by the reboot:"
            + ("  (DRY RUN)" if dry else ""))
    for entry in sorted(reset, key=lambda e: bool(notes.get(e["seq"]))):
        log(notes.get(entry["seq"]) or f"  {describe_entry(entry, by_id)}")
        if not dry:
            journal.remove(entry)
    if not dry:
        journal.set_active(bool(journal.session_entries))
    return pending_survivors(journal)


def recover_stale(cfg, log, journal=None, modules=None, changes=None):
    """Settle entries left by a previous boot: drop the ones the reboot reset
    and revert the rest (power plan, registry). Returns {"failed": n}."""
    journal = journal or Journal()
    if not needs_recovery(journal):
        return {"failed": 0}
    log("=== Cleaning up after previous boot ===" + ("  (DRY RUN)" if cfg.get("dry_run") else ""))
    settle_previous_boot(cfg, log, journal, modules)
    ctx = build_context(cfg, log, journal, changes)
    failed = _revert_entries(pending_survivors(journal), ctx, journal, _module_map(modules))
    if not ctx.dry_run:
        journal.set_active(bool(journal.session_entries))
    if failed:
        log(f"{logfmt.count(failed, 'change')} could not be reverted; " + ("it stays" if failed == 1 else "they stay") + " journaled." + FAIL)
    log("=== Cleanup done ===" + DONE)
    return {"failed": failed}


def restore_everything(cfg, log, journal=None, modules=None):
    """TweaksetRestore.exe: drop previous-boot entries the reboot already
    reset, then revert everything else newest first in one pass, so two
    sessions that changed the same setting unwind in the right order.
    Returns {"failed": n}."""
    journal = journal or Journal()
    if needs_recovery(journal):
        settle_previous_boot(cfg, log, journal, modules)
    now = journal.current_boot_time()
    # Under dry run the reset entries are still journaled; leave them out.
    entries = [e for e in journal.session_entries
               if e.get("survives_reboot") or same_boot(e["boot_time"], now)]
    return _restore(cfg, log, journal, modules, None, journal_entries=entries)


def uninstall(cfg, log, journal=None, modules=None):
    """TweaksetRestore.exe --uninstall, step 1: revert session entries (as
    restore_everything) and then every persistent tweak (System Settings),
    newest first. Returns {"failed": n}; failed entries stay journaled."""
    journal = journal or Journal()
    failed = 0
    if journal.session_entries or journal.active:
        failed += restore_everything(cfg, log, journal, modules)["failed"]
    persistent = [e for e in journal.entries if e.get("kind") == "persistent"]
    log("=== Undoing System Settings tweaks ===" + ("  (DRY RUN)" if cfg.get("dry_run") else ""))
    if not persistent:
        log("Nothing to undo.")
        return {"failed": failed}
    by_id = _module_map(modules)
    ctx = build_context(cfg, log, journal)
    failed += _revert_entries(persistent, ctx, journal, by_id)
    if not ctx.dry_run and any(getattr(by_id.get(e["module_id"]), "needs_reboot", False) for e in persistent):
        log(reboot_notice())
    return {"failed": failed}


def describe_entry(entry, by_id=None) -> str:
    """One line for a journal entry, e.g. "Power plan: switch back to Balanced"."""
    m = (by_id or _module_map(None)).get(entry["module_id"])
    if m is None:
        return f"{entry['module_id']}: {_describe(entry)}"
    try:
        return m.describe_entry(entry)
    except Exception:
        return f"{m.label}: {_describe(entry)}"


# -- persistent modules: applied once with a backup, undone explicitly ------

def is_applied(module, journal) -> bool:
    return bool(journal.persistent_entries(module.id))


def apply_persistent(module, cfg, log, journal=None):
    journal = journal or Journal()
    ctx = build_context(cfg, log, journal)
    log(f"=== Applying {module.label} ===" + ("  (DRY RUN)" if ctx.dry_run else ""))
    if is_applied(module, journal):
        log("  Already applied; undo it first to re-apply." + SKIP)
        return
    if module.requires_admin and not ctx.is_admin and not ctx.dry_run:
        log(f"  Skipped {module.label}: needs Administrator" + SKIP)
        return
    try:
        module.apply(ctx.for_module(module))
    except Exception as e:
        log(f"  {module.label} failed: {e}" + FAIL)
        return
    if module.needs_reboot and not ctx.dry_run and is_applied(module, journal):
        log(reboot_notice())


def undo_persistent(module, cfg, log, journal=None):
    journal = journal or Journal()
    ctx = build_context(cfg, log, journal)
    log(f"=== Undoing {module.label} ===" + ("  (DRY RUN)" if ctx.dry_run else ""))
    entries = journal.persistent_entries(module.id)
    if not entries:
        log("  Nothing to undo." + SKIP)
        return
    failed = _revert_entries(entries, ctx, journal, {module.id: module})
    if failed:
        log(f"{logfmt.count(failed, 'change')} could not be undone; the backup is kept." + FAIL)
    elif module.needs_reboot and not ctx.dry_run:
        log(reboot_notice())


def _describe(entry) -> str:
    prior = entry.get("prior_value")
    if isinstance(prior, dict):
        return ", ".join(f"{k}={v}" for k, v in prior.items())
    return str(prior)
