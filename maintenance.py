"""Updating and uninstalling this copy of the program. Windows only.

    python maintenance.py update FOLDER     from the unpacked new version, by the exe
    pythonw maintenance.py uninstall        from Windows' list of installed apps

The exe asks about an update, downloads it, and shows what the first one prints if it
fails. Nothing here needs a package, because one may be missing at that point.

Only copies installed before 1.0.3 have the exe, and only they are updated and uninstalled
this way. Its source is in the history of the project, last in 1.0.2.
"""
import ctypes
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time

import minerautotune

if sys.platform == "win32":
    import winreg
    from ctypes import wintypes

NAME = minerautotune.NAME
FOLDER = os.path.dirname(os.path.abspath(__file__))
# As set in gui.py; the last is what older versions used.
TITLE = re.compile(r"Miner AutoTune( \d+(\.\d+)*)?|Bitaxe Multi Autotuner")
FILE_LIST = "launcher/files.txt"        # tools/make_release.py puts it in the download
PREVIOUS = "previous version"
# The user's own, in the program's folder. The exe knows them too.
OWN = ("config.json", "config.json.tmp", "logs", "data")
# The names that autotune.py and readings.py give their files.
LOG_FILE = re.compile(r"(miner_log_\d{8}|clock_history)(-\d+)?\.csv|messages_\d{8}(-\d+)?\.log", re.I)
# As in the exe.
REMEMBERED = r"Software\Miner AutoTune"
LISTED = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Miner AutoTune"
STARTING = r"Local\Miner AutoTune Miner AutoTune"       # held while the exe is starting it
CLOSE_SECONDS = 180                     # it lets every monitor finish first
WM_CLOSE = 0x10


class Problem(Exception):
    """Something to tell the user, in words."""


def version(folder=FOLDER):
    """The version of the copy in a folder, such as "1.1.0.0", or None if it isn't known."""
    try:
        with open(os.path.join(folder, "launcher", "launcher.cs"), encoding="utf-8") as file:
            found = re.search(r'^\[assembly: AssemblyVersion\("([\d.]+)"', file.read(), re.M)
    except OSError:
        return None
    return found and found.group(1)


def shown_version(folder=FOLDER):
    """The version as people see it, such as "1.1", or "" if it isn't known."""
    return re.sub(r"^(\d+\.\d+(\.[1-9]\d*)?).*", r"\1", version(folder) or "")


def _same(one, other):
    return bool(one and other) and os.path.normcase(os.path.normpath(one)) == \
        os.path.normcase(os.path.normpath(other))


def _is_work(folder):
    """A folder with .git is somebody's work on the program."""
    return os.path.exists(os.path.join(folder, ".git"))


# --- The open program ---

def open_window():
    """The window of the program if it is open, of whatever version, or None."""
    user32 = ctypes.WinDLL("user32")
    text, found = ctypes.create_unicode_buffer(100), []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(window, _):
        window = wintypes.HWND(window)
        if user32.IsWindowVisible(window):
            user32.GetClassNameW(window, text, len(text))
            if text.value == "TkTopLevel":
                user32.GetWindowTextW(window, text, len(text))
                if TITLE.fullmatch(text.value):
                    found.append(window)
        return not found

    user32.EnumWindows(look, 0)
    return found[0] if found else None


def show_open_window():
    """Bring the program's window forward if it is open already. True if it is."""
    if sys.platform != "win32":
        return False
    window = open_window()
    if window:
        user32 = ctypes.WinDLL("user32")
        if user32.IsIconic(window):
            user32.ShowWindowAsync(window, 9)           # SW_RESTORE
        user32.SetForegroundWindow(window)
    return bool(window)


def close_program():
    """Close the open program like its X does, and wait for its end. False if it stays."""
    window = open_window()
    if not window:
        return True
    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    process = wintypes.DWORD()
    user32.GetWindowThreadProcessId(window, ctypes.byref(process))
    handle = kernel32.OpenProcess(0x100000, False, process.value)       # SYNCHRONIZE
    if not handle:
        return not open_window()                        # it had just ended
    handle = wintypes.HANDLE(handle)
    try:
        user32.PostMessageW(window, WM_CLOSE, 0, 0)
        return kernel32.WaitForSingleObject(handle, CLOSE_SECONDS * 1000) == 0
    finally:
        kernel32.CloseHandle(handle)


# --- Files ---

def _again(work, *args):
    """A virus scanner or the search may have a file open for a moment."""
    for attempt in range(16):
        try:
            return work(*args)
        except OSError:
            if attempt == 15:
                raise
            time.sleep(0.2)


def _files_in(folder):
    return [os.path.join(place, name) for place, _, names in os.walk(folder) for name in names]


def replace(new, folder):
    """Move the files of the new version in and the old ones to "previous version".

    All or nothing: if something goes wrong, the old version is put back.
    """
    previous, older = os.path.join(folder, PREVIOUS), os.path.join(os.path.dirname(new), "older")
    moved, made = [], False

    def move(source, target):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        _again(os.rename, source, target)
        moved.append((source, target))

    try:
        if os.path.isdir(previous):
            _again(os.rename, previous, older)
        made = True
        os.mkdir(previous)
        settings = os.path.join(folder, "config.json")
        if os.path.isfile(settings):
            shutil.copy2(settings, previous)
        # The file with the version number last: until then it is still the old version.
        for path in sorted(_files_in(new), key=lambda path: path.lower().endswith("launcher.cs")):
            name = os.path.relpath(path, new)
            # A download has none of them; this is in case one ever does.
            if name.split(os.sep)[0].lower() in (*OWN, PREVIOUS, ".git"):
                continue
            target = os.path.join(folder, name)
            if os.path.isfile(target):
                move(target, os.path.join(previous, name))
            move(path, target)
    except OSError as error:
        try:
            for source, target in reversed(moved):
                _again(os.rename, target, source)
            if made and os.path.isdir(previous):
                _again(shutil.rmtree, previous)
            if os.path.isdir(older):
                os.rename(older, previous)
        except OSError:
            raise Problem(f"{error}\n\nThe old files could not all be put back. The rest of "
                          f"them are in {previous}") from None
        raise Problem(f"{error}\n\nThe version you had was put back.") from None


def update(folder):
    """Replace the copy in a folder with the one that this file belongs to."""
    if not close_program():
        raise Problem(f"{NAME} did not close, so nothing was changed. Close it yourself, "
                      "then try again.")
    replace(FOLDER, folder)


# --- Windows' list of installed apps ---

def _read(key, name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
            return winreg.QueryValueEx(opened, name)[0]
    except OSError:
        return None


def _forget(key):
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except OSError:
        pass


def can_uninstall(folder=FOLDER):
    return os.path.isfile(os.path.join(folder, FILE_LIST)) and not _is_work(folder)


def list_in_windows():
    """Put this copy in Windows' list of installed apps, or correct its version there.

    Only the copy that the exe installed: one that was unpacked by hand can simply be
    deleted by hand.
    """
    if not minerautotune.has_exe() or not can_uninstall() or \
            not _same(_read(REMEMBERED, "Folder"), FOLDER):
        return
    number = shown_version()
    if _same(_read(LISTED, "InstallLocation"), FOLDER) and _read(LISTED, "DisplayVersion") == number:
        return
    size = sum(os.path.getsize(path) for path in program_files(FOLDER))
    values = {"DisplayName": NAME, "DisplayVersion": number, "DisplayIcon": minerautotune.EXE,
              "Publisher": "gigabitfx", "URLInfoAbout": "https://github.com/gigabitfx/MinerAutoTune",
              "InstallLocation": FOLDER, "UninstallString": f'"{minerautotune.EXE}" --uninstall',
              "EstimatedSize": size // 1024, "NoModify": 1, "NoRepair": 1}
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, LISTED) as key:
        for name, value in values.items():
            kind = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
            winreg.SetValueEx(key, name, 0, kind, value)


# --- Uninstalling ---

def program_files(folder):
    """The program's files that are there. The exe and the list are last, so that
    uninstalling can be tried again if something goes wrong before."""
    inside = os.path.normcase(os.path.join(os.path.abspath(folder), ""))
    found = {}
    with open(os.path.join(folder, FILE_LIST), encoding="utf-8") as file:
        for line in file:
            name = line.strip().replace("/", os.sep)
            path = os.path.abspath(os.path.join(folder, name))
            if name and name.split(os.sep)[0].lower() not in OWN and \
                    os.path.normcase(path).startswith(inside) and os.path.isfile(path):
                found[os.path.normcase(path)] = path
    last = [os.path.normcase(os.path.join(os.path.abspath(folder), *name.split("/")))
            for name in (FILE_LIST, NAME + ".exe")]
    return sorted(found.values(), key=lambda path: last.index(os.path.normcase(path)) + 1
                  if os.path.normcase(path) in last else 0)


def own_files(folder):
    """The settings, and the logs wherever the settings say they are."""
    settings, logs = os.path.join(folder, "config.json"), None
    try:
        with open(settings, encoding="utf-8") as file:
            logs = json.load(file).get("data_log_dir")
    except (OSError, ValueError, AttributeError):
        pass                            # no settings, or damaged ones
    logs = os.path.join(folder, logs if isinstance(logs, str) and logs else "logs")
    found = []
    if os.path.isdir(logs):
        found = [os.path.join(logs, name) for name in os.listdir(logs) if LOG_FILE.fullmatch(name)]
    return found + [path for path in (settings, settings + ".tmp") if os.path.isfile(path)]


def _check_free(path):
    """Raise OSError if another program has the file open."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = kernel32.CreateFileW(path, 0x80000000, 0, None, 3, 0, None)    # GENERIC_READ, no sharing
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    kernel32.CloseHandle(wintypes.HANDLE(handle))


def _delete(path):
    try:
        if os.path.isdir(path):
            _again(shutil.rmtree, path)
        elif os.path.exists(path):
            os.chmod(path, stat.S_IWRITE)
            _again(os.remove, path)
    except OSError as error:
        raise Problem(f"{path} could not be deleted. Close what uses it, then try again."
                      f"\n\n{error}") from None


def uninstall(everything, folder=FOLDER):
    """Remove the program, with everything also its settings and logs. Raises Problem."""
    files = program_files(folder)
    own = own_files(folder) if everything else []
    if not close_program():
        raise Problem(f"{NAME} did not close, so nothing was removed. Close it yourself, "
                      "then try again.")
    for path in files + own:            # better to find out now than halfway
        try:
            _again(_check_free, path)
        except OSError as error:
            raise Problem(f"{path} is open in another program, so nothing was removed. Close "
                          f"that, then try again.\n\n{error}") from None

    for name in minerautotune.SHORTCUT_FOLDERS:
        for path in minerautotune.shortcuts(name):
            _delete(path)
            if name == "Startup":
                minerautotune.forget_switch(path)
    for name in (PREVIOUS, "~update"):
        _delete(os.path.join(folder, name))
    folders = {folder}
    for path in own + files:
        _delete(path)
        # A log folder elsewhere is the user's own.
        place = os.path.dirname(path)
        if os.path.normcase(place + os.sep).startswith(os.path.normcase(folder + os.sep)):
            folders.add(place)
    for place in list(folders):
        compiled = os.path.join(place, "__pycache__")
        if os.path.isdir(compiled):
            for name in os.listdir(compiled):
                if name.endswith(".pyc"):
                    _delete(os.path.join(compiled, name))
            folders.add(compiled)
    for place in sorted(folders, key=len, reverse=True):        # the deepest first
        if os.path.isdir(place) and not os.listdir(place):
            try:
                _again(os.rmdir, place)
            except OSError:
                pass                    # open in another program; it is empty anyway
    # Another copy may be the one that Windows lists.
    if _same(_read(LISTED, "InstallLocation"), folder):
        _forget(LISTED)
    if _same(_read(REMEMBERED, "Folder"), folder):
        _forget(REMEMBERED)


def what_is_left(folder):
    left = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    if not left:
        return ""
    text = f"\n\nStill in {folder}:\n" + "\n".join(left[:8])
    if len(left) > 8:
        text += f"\nand {len(left) - 8} more"
    # The installer refuses a folder that has other files too.
    if "config.json" in left and all(name in OWN for name in left):
        text += f"\n\nTo use your settings again, install {NAME} into the same folder."
    return text


class UninstallWindow:
    def __init__(self):
        import tkinter as tk
        from tkinter import ttk

        ctypes.windll.user32.SetProcessDPIAware()
        self.root = root = tk.Tk()
        root.withdraw()
        root.title(NAME + " Uninstall")
        root.configure(bg="white", padx=20, pady=16)
        root.resizable(False, False)
        icon = os.path.join(FOLDER, "bitaxe_icon.ico")
        if os.path.isfile(icon):
            root.iconbitmap(icon)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _: self.close())
        style = ttk.Style(root)
        for kind in ("TLabel", "TCheckbutton", "TFrame", "TButton"):
            style.configure(kind, background="white", font=("Segoe UI", 9))
        style.configure("Problem.TLabel", foreground="#b22222")

        self.working, self.outcome = False, None
        self.everything = tk.BooleanVar(root, False)
        scale = root.winfo_fpixels("1i") / 96
        about = f"{NAME} {shown_version()}".strip()
        self.text = ttk.Label(root, wraplength=int(500 * scale), justify="left", text=(
            f"Uninstall {about} from\n{FOLDER}?\n\nIf the program is open, it stops tuning and "
            "closes first. Your miners keep running with their current settings. Python stays "
            "installed."))
        self.box = ttk.Checkbutton(root, text="Also delete my settings and logs",
                                   variable=self.everything)
        self.bar = ttk.Progressbar(root, mode="indeterminate")
        self.problem = ttk.Label(root, style="Problem.TLabel", wraplength=int(500 * scale),
                                 justify="left")
        buttons = ttk.Frame(root)
        self.cancel = ttk.Button(buttons, text="Cancel", command=self.close, width=13)
        self.go = ttk.Button(buttons, text="Uninstall", command=self.start, width=13)
        self.cancel.pack(side="right")
        self.go.pack(side="right", padx=8)
        for button in (self.go, self.cancel):
            button.bind("<Return>", lambda event: event.widget.invoke())

        root.columnconfigure(0, weight=1, minsize=int(500 * scale))
        for row, part in enumerate((self.text, self.box, self.bar, self.problem, buttons)):
            part.grid(row=row, sticky="we", pady=(0, 10 if part is not buttons else 0))
        self.bar.grid_remove()
        self.problem.grid_remove()
        root.update_idletasks()
        root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_reqwidth()) // 2}"
                      f"+{(root.winfo_screenheight() - root.winfo_reqheight()) // 3}")
        root.deiconify()
        root.lift()
        self.go.focus_force()

    def close(self):
        if not self.working:
            self.root.destroy()

    def start(self):
        everything, self.outcome = self.everything.get(), None
        self.working = True
        for part in (self.go, self.cancel, self.box):
            part.state(["disabled"])
        self.problem.grid_remove()
        self.bar.grid()
        self.bar.start(15)

        def work():
            try:
                uninstall(everything)
                self.outcome = ""
            except Problem as error:
                self.outcome = str(error)
            except Exception as error:
                self.outcome = f"That didn't work. {error}"

        threading.Thread(target=work, daemon=True).start()
        self.wait()

    def wait(self):
        if self.outcome is None:
            self.root.after(100, self.wait)
            return
        self.working = False
        self.bar.stop()
        self.bar.grid_remove()
        self.cancel.state(["!disabled"])
        self.cancel.config(text="Close")
        if self.outcome:
            self.problem.config(text=self.outcome)
            self.problem.grid()
            self.go.config(text="Try Again")
            self.go.state(["!disabled"])
            self.box.state(["!disabled"])
            self.go.focus_set()
        else:
            self.go.pack_forget()
            self.box.grid_remove()
            self.text.config(text=f"{NAME} was uninstalled." + what_is_left(FOLDER))
            self.cancel.focus_set()


def _message(text):
    ctypes.windll.user32.MessageBoxW(None, text, NAME, 0x10)            # MB_ICONERROR


def _uninstall_window():
    # Not in the folder, which couldn't be deleted then.
    os.chdir(os.environ.get("TEMP") or os.environ["SystemRoot"])
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    # So that the exe doesn't open the program meanwhile. Windows lets go of it at the end.
    starting = wintypes.HANDLE(kernel32.CreateMutexW(None, False, STARTING))
    kernel32.WaitForSingleObject(starting, 10000)
    if can_uninstall():
        UninstallWindow().root.mainloop()
    else:
        _message("This copy can't be uninstalled from here. You can delete its folder "
                 f"yourself.\n\n{FOLDER}")


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "update":
        try:
            update(os.path.abspath(sys.argv[2]))
        except (Problem, OSError) as error:
            print(error)
            sys.exit(1)
    elif sys.argv[1:] == ["uninstall"]:
        try:
            _uninstall_window()
        except Exception as error:      # pythonw has nowhere else to show it
            _message(f"Uninstalling didn't work.\n\n{error}\n\n{FOLDER}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
