"""Opens the program, and makes its Windows shortcuts.

    python minerautotune.py     opens it, and on Windows puts a shortcut on the desktop

A shortcut in the Startup folder opens it when the user signs in to Windows. The shortcut
itself is that setting, so nothing about it is kept in config.json.
"""
import glob
import os
import subprocess
import sys

if sys.platform == "win32":
    import winreg

NAME = "Miner AutoTune"
FOLDER = os.path.dirname(os.path.abspath(__file__))
# Only copies that were installed before 1.0.3 have it. It opens the program and updates it.
EXE = os.path.join(FOLDER, NAME + ".exe")
MAIN = os.path.join(FOLDER, "main.py")
ICON = os.path.join(FOLDER, "bitaxe_icon.ico")
MISSING, NO_TKINTER = 10, 11            # from launcher/check_requirements.py
# Where the exe and this file put shortcuts: Windows' name for each folder, and its usual place.
_MENU = (os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs")
SHORTCUT_FOLDERS = {"Desktop": (os.environ.get("USERPROFILE", ""), "Desktop"),
                    "Programs": _MENU, "Startup": (*_MENU, "Startup")}
# Where Task Manager keeps what was switched off on its Startup page.
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
# Paths come in through the environment, so that no character in them needs escaping.
CREATE = ("$ErrorActionPreference = 'Stop'; "
          "$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:AUTOTUNE_LINK); "
          "$link.TargetPath = $env:AUTOTUNE_TARGET; "
          "$link.Arguments = $env:AUTOTUNE_ARGUMENTS; "
          "if ($env:AUTOTUNE_ICON) { $link.IconLocation = $env:AUTOTUNE_ICON }; "
          "$link.WorkingDirectory = $env:AUTOTUNE_FOLDER; $link.Save()")


def supported():
    return sys.platform == "win32"


def has_exe():
    return supported() and os.path.isfile(EXE)


def _python():
    """The Python that opens no console window, if there is one."""
    quiet = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return quiet if supported() and os.path.isfile(quiet) else sys.executable


def command():
    """What opens the program."""
    return [EXE] if has_exe() else [_python(), MAIN]


def _folder(name="Startup"):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows"
                            r"\CurrentVersion\Explorer\User Shell Folders") as key:
            return winreg.ExpandEnvironmentStrings(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return os.path.join(*SHORTCUT_FOLDERS[name])


def shortcuts(name="Startup"):
    """The shortcuts in one of SHORTCUT_FOLDERS that open this copy of the program."""
    wanted = {file.encode(encoding, "replace").lower()
              for file in (EXE, MAIN) for encoding in ("utf-16-le", "mbcs")}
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
    target, *arguments = command()
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", CREATE],
            env={**os.environ, "AUTOTUNE_LINK": path, "AUTOTUNE_TARGET": target,
                 "AUTOTUNE_ARGUMENTS": subprocess.list2cmdline(arguments),
                 "AUTOTUNE_ICON": ICON if arguments and os.path.isfile(ICON) else "",
                 "AUTOTUNE_FOLDER": os.path.dirname(MAIN)},
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise OSError("Windows took too long to make the shortcut") from None
    if result.returncode:
        raise OSError(f"Could not make the shortcut {path}")


def main():
    check = subprocess.run([sys.executable, os.path.join(FOLDER, "launcher", "check_requirements.py")],
                           stdout=subprocess.PIPE, text=True)
    if check.returncode == NO_TKINTER:
        sys.exit("Python has no Tkinter, which the window needs. The readme says how to add it.")
    if check.returncode == MISSING:
        sys.exit(f"These packages are missing:\n{check.stdout.strip()}\n\nInstall them with:\n"
                 f'"{sys.executable}" -m pip install -r requirements.txt')
    if supported():
        try:
            if not shortcuts("Desktop"):
                _create(os.path.join(_folder("Desktop"), NAME + ".lnk"))
                print(f"There is a shortcut to {NAME} on the desktop now.")
        except OSError as error:
            print(error)                # the program opens without it too
    subprocess.Popen(command(), cwd=FOLDER)


if __name__ == "__main__":
    main()
