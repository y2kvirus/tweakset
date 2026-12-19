"""Admin check and self-elevation.

Since Phase 10, Tweakset.exe's manifest is asInvoker and ensure_admin() is
the elevation mechanism for every launch: a requireAdministrator manifest
makes Windows refuse a declined UAC prompt before any of our code runs, so
the app couldn't say why it didn't start. The logon task (HighestAvailable)
and tweakset-cli ("runas") already start it elevated, so they skip this.
"""
import ctypes
import subprocess
import sys

from gamemode.core import paths

SE_ERR_ACCESSDENIED = 5  # ShellExecute's code when the UAC prompt is declined
EXIT_DECLINED = 3        # same as tweakset-cli's "couldn't start" code
MB_ICONWARNING = 0x30
DECLINED = "The Windows permission prompt was declined, so Tweakset didn't start."

DECLINED_TEXT = (
    "Tweakset didn't start: the permission prompt was declined. Nothing was changed.\n\n"
    "Launch it again and allow the prompt (it needs an administrator account). "
    "Start with Windows, in Options, skips the prompt."
)

OTHER_USER_TEXT = (
    "Tweakset didn't start: it was run as {admin}, but {user} is signed in. "
    "Nothing was changed.\n\n"
    "Run it from an account that is an administrator on this PC."
)


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# -- who is this? ------------------------------------------------------------------
def current_user():
    """(SID string, "DOMAIN\\name") of this process's token user, e.g.
    ("S-1-5-21-...-1001", "PC\\user"). (None, None) if unreadable."""
    from ctypes import wintypes
    adv, k32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        return None, None
    try:
        size = wintypes.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        buf = ctypes.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, 1, buf, size, ctypes.byref(size)):
            return None, None
        psid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        text = wintypes.LPWSTR()
        if not adv.ConvertSidToStringSidW(psid, ctypes.byref(text)):
            return None, None
        sid = text.value
        k32.LocalFree(text)
    finally:
        k32.CloseHandle(token)
    name = ctypes.create_unicode_buffer(256)
    n = wintypes.DWORD(256)
    sam = name.value if ctypes.windll.secur32.GetUserNameExW(2, name, ctypes.byref(n)) else None
    return sid, sam


def session_user():
    """"DOMAIN\\name" of the user signed in to this process's session, or None."""
    from ctypes import wintypes
    wts = ctypes.windll.wtsapi32
    out = []
    for info in (7, 5):  # WTSDomainName, WTSUserName
        buf, size = wintypes.LPWSTR(), wintypes.DWORD()
        if not wts.WTSQuerySessionInformationW(None, -1, info, ctypes.byref(buf), ctypes.byref(size)):
            return None
        out.append(buf.value or "")
        wts.WTSFreeMemory(buf)
    return "\\".join(out) if out[1] else None


def is_current_user(user_id) -> bool:
    """True when a task's UserId (SID, "DOMAIN\\name" or "name") is this
    process's user."""
    if not user_id:
        return False
    sid, sam = current_user()
    want = user_id.strip().lower()
    if sid and want == sid.lower():
        return True
    if sam:
        return want in (sam.lower(), sam.split("\\")[-1].lower())
    return False


def elevated_as_other_user():
    """(admin, user) when this elevated process runs as someone other than
    the signed-in user (a standard user typed an admin's password at the UAC
    prompt), else None."""
    _sid, sam = current_user()
    who = session_user()
    if not sam or not who or sam.lower() == who.lower():
        return None
    return sam, who


def runas(exe, params, show=1):
    """Start exe elevated (UAC prompt). Returns None on success, else a short
    message saying why it didn't start."""
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, show)
    if rc > 32:
        return None
    if rc == SE_ERR_ACCESSDENIED:
        return DECLINED
    return f"Couldn't start Tweakset (ShellExecute error {rc})."


def relaunch_command(argv=None):
    """(exe, params) that runs this program again with the same arguments."""
    args = sys.argv[1:] if argv is None else argv
    if getattr(sys, "frozen", False):
        return sys.executable, subprocess.list2cmdline(args)
    return sys.executable, subprocess.list2cmdline([paths.main_script(), *args])


def _message_box(text):
    try:
        ctypes.windll.user32.MessageBoxW(None, text, paths.APP_NAME, MB_ICONWARNING)
    except Exception:
        pass


def ensure_admin(runas_fn=None, message=None, hand_over=None):
    """Return if elevated. Otherwise hand the arguments to a running instance
    (no prompt), or relaunch elevated and exit; if the prompt is declined,
    explain that in a message box and exit with EXIT_DECLINED. Elevated as a
    different account than the signed-in one: explain and exit (R17)."""
    if is_admin():
        try:
            other = elevated_as_other_user()
        except Exception:
            other = None
        if other:
            (message or _message_box)(OTHER_USER_TEXT.format(admin=other[0], user=other[1]))
            sys.exit(EXIT_DECLINED)
        return
    argv = sys.argv[1:]
    hand_over = hand_over or _hand_over
    if hand_over(argv):
        sys.exit(0)
    exe, params = relaunch_command(argv)
    err = (runas_fn or runas)(exe, params)
    if err is None:
        sys.exit(0)
    (message or _message_box)(DECLINED_TEXT if err == DECLINED else err)
    sys.exit(EXIT_DECLINED)


def _hand_over(argv) -> bool:
    """A second launch while the elevated app runs: pass it our arguments
    over the command pipe (its DACL grants this user data access), so
    showing the window needs no UAC prompt."""
    from gamemode.core import instance
    try:
        return instance.is_running() and instance.send({"argv": argv}) is not None
    except Exception:
        return False
