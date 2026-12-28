"""Tells the user when a newer version of this program is out.

Only ever looks. In a copy with "Miner AutoTune.exe", that asks and downloads it, and
maintenance.py replaces the files, because the program has to be closed for that. In one
without, the download page opens. Windows only.
"""
import os
import subprocess
import time
import webbrowser

import firmware
import maintenance
import minerautotune
from config import load_config

REPO = "gigabitfx/MinerAutoTune"
PAGE = f"https://github.com/{REPO}/releases/latest"
FOLDER = os.path.dirname(os.path.abspath(__file__))
EVERY = 24 * 3600

_latest = None              # tag of the newest release
_next_check = 0             # monotonic time
_announced = None
_updater = None


def supported():
    """Not in a folder with .git: that is somebody's work on the program."""
    return minerautotune.supported() and not os.path.exists(os.path.join(FOLDER, ".git"))


def available():
    """The newer version, such as "1.2", or None."""
    return _latest.lstrip("vV") if _latest and firmware.is_newer(_latest, maintenance.version()) else None


def check(log):
    """Ask GitHub if it's time to. Called every few seconds from a background thread."""
    global _latest, _next_check, _announced
    now = time.monotonic()
    if now < _next_check or not supported():
        return
    try:
        if float(load_config().get("firmware_check_hours", 6)) <= 0:
            return
    except (TypeError, ValueError):
        pass
    tag = firmware.fetch_latest(REPO)
    _next_check = now + (EVERY if tag else firmware.RETRY)
    _latest = tag or _latest
    version = available()
    if version and version != _announced:
        _announced = version
        log(f"Miner AutoTune {version} is out. Choose Update to {version} in the menu to "
            f"{'install' if minerautotune.has_exe() else 'download'} it. Your settings and logs "
            "stay as they are.", "info")


def start():
    """Open the exe's update window, or the download page. Raises OSError if that fails."""
    global _updater
    if not minerautotune.has_exe():
        if not webbrowser.open(PAGE):
            raise OSError(f"Open this page yourself: {PAGE}")
        return
    if available() and (_updater is None or _updater.poll() is not None):
        _updater = subprocess.Popen([minerautotune.EXE, "--update", available()], cwd=FOLDER)
