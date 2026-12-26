"""Fills in each miner's type (model and chip) from what the miner itself reports."""
import threading
import time

import requests

import discover
import mujina
from autotune import _session_for, get_cached_info, is_mujina
from config import get_miner_defaults, get_miners, update_miner

REFRESH = 3600       # look again this often, in case another miner took over the IP
RETRY = 60           # after a miner didn't answer

_lock = threading.Lock()
_known = {}          # ip -> type as reported by the miner
_next_read = {}      # ip -> monotonic time of the next request


def known(ip):
    """This miner's own description of itself, or None if it hasn't been read yet."""
    with _lock:
        return _known.get(ip)


def _get(ip, path):
    response = _session_for(ip).get(f"http://{ip}{path}", timeout=10)
    response.raise_for_status()
    return response.json()


def _read(ip):
    """For example "Gamma 602 (BM1370)", or None if the miner doesn't say."""
    if is_mujina(ip):
        model, chip = mujina.read_model(_session_for(ip), ip)
        return f"{model} ({chip})" if model and chip and chip not in model else model
    info = get_cached_info(ip, max_age=300) or _get(ip, "/api/system/info")
    return discover.type_name(info, {} if info.get("deviceModel")
                              else _get(ip, "/api/system/asic"))


def _set_up(ip, log):
    """Fill in the limits of a miner that was off when it was added. True if it was read."""
    found = discover.recognize(ip)
    if not found or not found.settings:
        return False
    miner = get_miner_defaults(ip)           # it can have been edited or removed meanwhile
    if not miner or miner.get("api"):
        return False
    # Nothing works on a Nano 3S without its own settings. Another miner keeps
    # what the user typed in, which can be only a part of the limits.
    if not found.settings.get("api") and not discover.is_blank(miner):
        return False
    blank = {key: value for key, value in found.settings.items()
             if miner.get(key) in (None, "")}
    try:
        update_miner(ip, {**blank, "type": found.type})
    except OSError:
        return False                         # config file busy; try on the next pass
    with _lock:
        _known[ip] = found.type
    log(f"{ip} -> Recognized as {found.type}. {discover.advice(found.settings)}", "success")
    return True


def refresh(log):
    """Read any types that are due, and correct the saved ones."""
    for miner in get_miners():
        ip, now = miner["ip"], time.monotonic()
        if now >= _next_read.get(ip, 0):
            blank = not miner.get("api") and discover.is_blank(miner)
            if blank and _set_up(ip, log):
                _next_read[ip] = now + REFRESH
                continue
            try:
                found = _read(ip)
                _next_read[ip] = now + (RETRY if blank else REFRESH)
            except (requests.exceptions.RequestException, ValueError, AttributeError,
                    LookupError, TypeError) as error:
                found = None
                _next_read[ip] = now + RETRY
                # It answered, but not as a Bitaxe does.
                if not blank and not miner.get("api") and isinstance(
                        error, (requests.exceptions.HTTPError, ValueError)):
                    _set_up(ip, log)
            if found:
                with _lock:
                    _known[ip] = found
        reported = known(ip)
        if reported and reported != miner.get("type"):
            try:
                update_miner(ip, {"type": reported})
            except OSError:
                continue                     # config file busy; try on the next pass
            log(f"{ip} -> Type set to {reported}, as reported by the miner.", "info")
