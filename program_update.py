"""Tells the user when a newer version of this program is out.

Only ever looks. "Miner AutoTune.exe --update" asks and downloads it, and maintenance.py
replaces the files, because the program has to be closed for that. Windows only.
"""
import os
import subprocess
import time

import firmware
import maintenance
import startup
from config import load_config

REPO = "gigabitfx/MinerAutoTune"
FOLDER = os.path.dirname(os.path.abspath(__file__))
EVERY = 24 * 3600

_latest = None              # tag of the newest release
_next_check = 0             # monotonic time
_announced = None
_updater = None


def supported():
    """Not in a folder with .git: that is somebody's work on the program."""
    return startup.available() and not os.path.exists(os.path.join(FOLDER, ".git"))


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
            "install it. Your settings and logs stay as they are.", "info")


def start():
    """Open the launcher's update window. Raises OSError if that fails."""
    global _updater
    if available() and (_updater is None or _updater.poll() is not None):
        _updater = subprocess.Popen([startup.EXE, "--update", available()], cwd=FOLDER)
