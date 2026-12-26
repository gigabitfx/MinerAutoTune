"""Tells the user when a miner's firmware has a newer stable release.

Only ever looks: nothing here downloads or installs firmware.
"""
import re
import threading
import time

import requests

import miner_type
import mujina
from autotune import _session_for, get_cached_info, is_mujina
from config import get_miners, load_config

REPO_MUJINA = "IxTechCrypto/mujina"
REPO_NERD = "shufps/ESP-Miner-NerdQAxePlus"
REPO_BITAXE = "bitaxeorg/ESP-Miner"

TICK = 15                    # seconds between looks at what is installed
RETRY = 3600                 # after GitHub couldn't be reached
MUJINA_VERSION_EVERY = 600   # this version isn't in the regular readings
ARROW = "\u2b06"

_lock = threading.Lock()
_installed = {}       # ip -> (repo, version)
_latest = {}          # repo -> tag of the newest stable release
_next_check = {}      # repo -> monotonic time of the next GitHub request
_next_read = {}       # Mujina ip -> monotonic time of the next version request
_announced = set()    # (ip, tag) already logged
_failing = set()      # repos whose last check failed
_wake = threading.Event()
_manual = threading.Event()
_thread = None
_stop = None


def parse_version(text):
    """Sortable form of a version tag, or None if it isn't one."""
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)([\w.+-]*)", str(text or "").strip(), re.I)
    if not match:
        return None
    numbers = [int(part) for part in match.group(1).split(".")]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    test_build = re.search(r"(?<![a-z])(alpha|beta|rc)(?![a-z])", match.group(2).lower())
    return numbers, not test_build       # a final release sorts after its own test builds


def is_newer(latest, installed):
    new, old = parse_version(latest), parse_version(installed)
    return bool(new and old and new > old)


def _repo_for(info):
    return REPO_NERD if "nerd" in str(info.get("deviceModel") or "").lower() else REPO_BITAXE


def _note_installed(ip):
    """Pick the version out of the tuner's own last reading; no request is made."""
    if is_mujina(ip):
        return
    info = get_cached_info(ip, max_age=300)
    if info and parse_version(info.get("version")):
        with _lock:
            _installed[ip] = (_repo_for(info), info["version"])


def _read_mujina(ip):
    now = time.monotonic()
    if now < _next_read.get(ip, 0):
        return
    _next_read[ip] = now + MUJINA_VERSION_EVERY
    try:
        version = mujina.read_version(_session_for(ip), ip)
    except (requests.exceptions.RequestException, ValueError, AttributeError):
        _next_read[ip] = now + 60        # offline or rebooting; the tuner reports that
        return
    if parse_version(version):
        with _lock:
            _installed[ip] = (REPO_MUJINA, version)


def fetch_latest(repo):
    """Tag of the newest stable release, or None. GitHub leaves test builds out."""
    try:
        response = requests.get(f"https://api.github.com/repos/{repo}/releases/latest",
                                headers={"Accept": "application/vnd.github+json",
                                         "User-Agent": "firmware-check"}, timeout=15)
        response.raise_for_status()
        tag = response.json().get("tag_name")
    except (requests.exceptions.RequestException, ValueError, AttributeError):
        return None
    return tag if parse_version(tag) else None


def status(ip):
    """(installed version, newer version or None) - either can be None."""
    _note_installed(ip)
    with _lock:
        repo, version = _installed.get(ip, (None, None))
        latest = _latest.get(repo)
    return version, latest if is_newer(latest, version) else None


def label(ip):
    """Table text for one miner, without the "v" some versions start with."""
    version, update = (re.sub(r"^v(?=\d)", "", text or "", flags=re.I) for text in status(ip))
    if not version:
        return "-"
    return f"{version} {ARROW} {update}" if update else version


def up_to_date(ip):
    """True or False, or None while the installed or the newest version isn't known."""
    version, update = status(ip)
    with _lock:
        known = _installed.get(ip, (None,))[0] in _latest
    return not update if version and known else None


def release_page(ip):
    """Release page for this miner's firmware, or None if it isn't known yet."""
    _, update = status(ip)
    with _lock:
        repo = _installed.get(ip, (None,))[0]
    if not repo:
        return None
    base = f"https://github.com/{repo}/releases"
    return f"{base}/tag/{update}" if update else base


def update_page(ip):
    """Page to update this miner from, or None when there is no update."""
    if not status(ip)[1]:
        return None
    with _lock:
        repo = _installed[ip][0]
    if repo == REPO_MUJINA:
        return release_page(ip)
    return f"http://{ip}/#/pages/settings" if repo == REPO_NERD else f"http://{ip}/#/update"


def _check_once(log, manual=False):
    """One pass: read installed versions, ask GitHub if it's time, report."""
    try:
        hours = float(load_config().get("firmware_check_hours", 6))
    except (TypeError, ValueError):
        hours = 6
    if hours <= 0 and not manual:
        return

    ips = [miner["ip"] for miner in get_miners()]
    for ip in ips:
        if is_mujina(ip):
            if manual:
                _next_read.pop(ip, None)
            _read_mujina(ip)
        else:
            _note_installed(ip)

    with _lock:
        repos = {_installed[ip][0] for ip in ips if ip in _installed}
    was_failing = bool(_failing)
    now = time.monotonic()
    for repo in sorted(repos):
        if not manual and now < _next_check.get(repo, 0):
            continue
        tag = fetch_latest(repo)
        if tag:
            with _lock:
                _latest[repo] = tag
            _failing.discard(repo)
            _next_check[repo] = now + max(hours, 1) * 3600
        else:
            _failing.add(repo)
            _next_check[repo] = now + RETRY
    if _failing and (manual or not was_failing):
        log("Couldn't check GitHub for firmware updates. Trying again in an hour.", "warning")

    if manual:
        _announced.clear()
    updates, unknown = 0, []
    for ip in ips:
        version, update = status(ip)
        if not version:
            unknown.append(ip)
        if not update:
            continue
        updates += 1
        if (ip, update) not in _announced:
            _announced.add((ip, update))
            log(f"{ip} -> Firmware update available: {update} (installed: {version}). "
                f"{update_page(ip)}", "warning")

    if manual and not _failing:
        text = f"Firmware check done: {updates} of {len(ips)} miners have an update available."
        if unknown:
            text += f" Version not read yet: {', '.join(unknown)}."
        log(text, "info" if updates or unknown else "success")


def _run(log, stop, also):
    while not stop.is_set():
        _wake.clear()
        manual = _manual.is_set()
        if manual:
            _manual.clear()
        miner_type.refresh(log)
        _check_once(log, manual)
        if also:
            also(log)
        if not _manual.is_set() and not stop.is_set():
            _wake.wait(TICK)


def start(log, also=None):
    """Start the background checker; does nothing if it is already running.

    also: called with log after each look at the miners.
    """
    global _thread, _stop
    with _lock:
        if _thread and _thread.is_alive() and not _stop.is_set():
            return
        _stop = threading.Event()
        _thread = threading.Thread(target=_run, args=(log, _stop, also), daemon=True)
        _thread.start()


def stop():
    if _stop:
        _stop.set()
        _wake.set()


def check_now():
    """Ask GitHub again right away, whatever the schedule says."""
    _manual.set()
    _wake.set()
