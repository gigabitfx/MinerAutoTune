"""Opening the program when the user signs in to Windows.

A shortcut to the launcher in the Startup folder does that. The shortcut itself is
the setting, so nothing about it is kept in config.json. Windows only.
"""
import glob
import os
import subprocess
import sys

if sys.platform == "win32":
    import winreg

NAME = "Miner AutoTune"
EXE = os.path.join(os.path.dirname(os.path.abspath(__file__)), NAME + ".exe")
# Where the exe and this file put shortcuts: Windows' name for each folder, and its usual place.
_MENU = (os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs")
SHORTCUT_FOLDERS = {"Desktop": (os.environ.get("USERPROFILE", ""), "Desktop"),
                    "Programs": _MENU, "Startup": (*_MENU, "Startup")}
# Where Task Manager keeps what was switched off on its Startup page.
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
# Paths come in through the environment, so that no character in them needs escaping.
CREATE = ("$ErrorActionPreference = 'Stop'; "
          "$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:AUTOTUNE_LINK); "
          "$link.TargetPath = $env:AUTOTUNE_EXE; "
          "$link.WorkingDirectory = $env:AUTOTUNE_FOLDER; $link.Save()")


def supported():
    return sys.platform == "win32"


def available():
    """The launcher is needed: it makes sure that no second copy opens."""
    return supported() and os.path.isfile(EXE)


def _folder(name="Startup"):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows"
                            r"\CurrentVersion\Explorer\User Shell Folders") as key:
            return winreg.ExpandEnvironmentStrings(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return os.path.join(*SHORTCUT_FOLDERS[name])


def shortcuts(name="Startup"):
    """The shortcuts in one of SHORTCUT_FOLDERS that open this copy of the program."""
    wanted = {EXE.encode(encoding, "replace").lower() for encoding in ("utf-16-le", "mbcs")}
    found = []
    for path in glob.glob(os.path.join(glob.escape(_folder(name)), "*.lnk")):
        try:
            with open(path, "rb") as file:
                content = file.read().lower()
        except OSError:
            continue
        if any(target in content for target in wanted):
            found.append(path)
    return found


def _switched_off(path):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED) as key:
            state = winreg.QueryValueEx(key, os.path.basename(path))[0]
            return bool(state and state[0] & 1)
    except (OSError, TypeError):
        return False                    # never touched in Task Manager


def forget_switch(path):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, os.path.basename(path))
    except FileNotFoundError:
        pass


def enabled():
    return supported() and any(not _switched_off(path) for path in shortcuts())


def set_enabled(on):
    """Add or remove the shortcut. Raises OSError with the reason if that fails."""
    if on:
        existing = shortcuts()
        path = existing[0] if existing else os.path.join(_folder(), NAME + ".lnk")
        if not existing:
            _create(path)
        forget_switch(path)
    else:
        for path in shortcuts():
            os.remove(path)
            forget_switch(path)
    if enabled() != on:
        raise OSError("Windows didn't keep the change")


def _create(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    powershell = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0",
                              "powershell.exe")
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", CREATE],
            env={**os.environ, "AUTOTUNE_LINK": path, "AUTOTUNE_EXE": EXE,
                 "AUTOTUNE_FOLDER": os.path.dirname(EXE)},
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise OSError("Windows took too long to make the shortcut") from None
    if result.returncode:
        raise OSError(f"Could not make the shortcut {path}")
