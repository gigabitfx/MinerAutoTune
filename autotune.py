import atexit
import csv
import math
import os
import queue
import re
import requests
import shutil
import statistics
import time
import threading
from datetime import datetime
from config import load_config, get_miner_defaults, log_directory, update_miner
import chips
import mujina
import pandas as pd

# Tuning objectives
MODE_MAX_HASH = "max_hash"
MODE_EFFICIENCY = "efficiency"
VALID_MODES = (MODE_MAX_HASH, MODE_EFFICIENCY)

# Global Running Flag (kept for backwards compatibility) plus per-miner stop
# events, so stopping one miner no longer stops every other miner's thread.
running = True
_stop_events = {}
_stop_lock = threading.Lock()


def _stop_event_for(bitaxe_ip):
    """Fresh stop event for this miner, replacing any event from a previous run."""
    event = threading.Event()
    with _stop_lock:
        _stop_events[bitaxe_ip] = event
    return event


_sessions = {}
_session_lock = threading.Lock()
_info_cache = {}
_info_cache_lock = threading.Lock()

# Hardware errors are averaged over this long. A single reading covers only a
# few seconds, and swings between 0.3% and 3% on a chip that averages 1.7%.
ERROR_WINDOW = 60
ERROR_MIN_SPAN = 20          # counter time needed before trusting the average
_error_windows = {}
_error_lock = threading.Lock()


DATA_LOG_COLUMNS = [
    "timestamp", "ip", "mode", "phase", "event", "frequency", "core_voltage",
    "temp", "vr_temp", "power", "hashrate", "hashrate_1m", "expected_hashrate",
    "hashrate_ratio", "jth", "error_percentage",
    # The limits in force when the row was written. Without these a row says
    # the miner sat at 68.0 C but not that 68.0 WAS its ceiling, so "holding
    # healthy" and "pinned and unable to climb" look identical after the fact -
    # and config.json can't answer it either, since it changes.
    "max_temp", "max_vr_temp", "max_freq", "max_watts",
]
_log_lock = threading.Lock()
_log_state = {"date": None, "directory": None, "handle": None, "writer": None}
_log_moved = {}              # folders the logs were moved out of -> where to
_log_queue = queue.Queue(maxsize=20000)
_log_thread = None
_log_start_lock = threading.Lock()
HISTORY_FILE = "clock_history.csv"      # written by readings.py
LOG_FILE = re.compile(r"miner_log_\d{8}(-\d+)?\.csv|" + re.escape(HISTORY_FILE))


def _purge_old_logs(directory, retention_days):
    """Delete logs past the retention window."""
    cutoff = time.time() - (max(1, int(retention_days)) * 86400)
    try:
        for name in os.listdir(directory):
            if name.startswith("miner_log_") and name.endswith(".csv"):
                path = os.path.join(directory, name)
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
    except OSError:
        pass


def _log_path_for(directory, today):
    """Today's log file, skipping any whose header is from an older column set.

    Appending new-format rows onto an old header silently shifts every value
    into the wrong column, which is worse than a second file: the data looks
    fine and isn't. When the columns change mid-day we start miner_log_X-2.csv
    instead and leave the morning's file intact and readable.
    """
    base = os.path.join(directory, f"miner_log_{today}.csv")
    for suffix in range(1, 50):
        path = base if suffix == 1 else os.path.join(
            directory, f"miner_log_{today}-{suffix}.csv")
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            return path
        try:
            with open(path, "r", newline="", encoding="utf-8") as handle:
                header = next(csv.reader(handle), [])
        except (OSError, StopIteration):
            return path
        if header == DATA_LOG_COLUMNS:
            return path
    return base


def data_log_row(config, row):
    """Hand one sample to the thread that writes the daily CSV.

    A drive that hangs would otherwise keep the miner's thread from acting on a
    temperature that is too high.
    """
    global _log_thread
    if not config.get("data_log_enabled", True):
        return
    with _log_start_lock:
        if _log_thread is None or not _log_thread.is_alive():
            _log_thread = threading.Thread(target=_write_logs, daemon=True)
            _log_thread.start()
    try:
        _log_queue.put_nowait((log_directory(config), config.get("data_log_retention_days", 14), row))
    except queue.Full:
        pass                        # the drive has been stuck for hours


def _write_logs():
    while True:
        item = _log_queue.get()
        if isinstance(item, threading.Event):
            item.set()
        else:
            _write_row(*item)


def flush_log(timeout=2):
    """Wait until everything handed over so far is written."""
    if _log_thread is None or not _log_thread.is_alive():
        return True
    written = threading.Event()
    try:
        _log_queue.put_nowait(written)
    except queue.Full:
        return False
    return written.wait(timeout)


atexit.register(flush_log)


def _close_log():
    handle = _log_state["handle"]
    _log_state.update(date=None, directory=None, handle=None, writer=None)
    if handle:
        try:
            handle.close()
        except OSError:
            pass


def _write_row(directory, retention_days, row):
    """Append one sample to today's CSV, rotating daily and purging old files.

    Flushed on each write - a log that loses the last few rows on a crash is no
    use for debugging the crash.
    """
    today = datetime.now().strftime("%Y%m%d")
    try:
        with _log_lock:
            while directory in _log_moved:      # handed over before the logs were moved
                directory = _log_moved[directory]
            if _log_state["date"] != today or _log_state["directory"] != directory:
                _close_log()
                os.makedirs(directory, exist_ok=True)
                _purge_old_logs(directory, retention_days)
                path = _log_path_for(directory, today)
                is_new = not os.path.exists(path) or os.path.getsize(path) == 0
                handle = open(path, "a", newline="", encoding="utf-8")
                writer = csv.DictWriter(handle, fieldnames=DATA_LOG_COLUMNS,
                                        extrasaction="ignore")
                _log_state.update(date=today, directory=directory, handle=handle, writer=writer)
                if is_new:
                    writer.writeheader()
            _log_state["writer"].writerow(row)
            _log_state["handle"].flush()
    except (OSError, ValueError) as exc:
        print(f"Data log write failed: {exc}")
        with _log_lock:
            _close_log()            # open it again next time; the drive may be back


# -- moving the logs to another folder ----------------------------------------

def _log_files(directory):
    try:
        return sorted(name for name in os.listdir(directory) if LOG_FILE.fullmatch(name))
    except FileNotFoundError:
        return []                   # nothing was logged yet, or the drive is gone


def _copy_log(source, target):
    """Copy to target + ".part", keeping the date, which decides when it is deleted.

    Returns the size of the copy: today's file can grow while it is copied.
    """
    part = target + ".part"
    with open(source, "rb") as old, open(part, "wb") as new:
        shutil.copyfileobj(old, new, 1024 * 1024)
        new.flush()
        os.fsync(new.fileno())
    shutil.copystat(source, part)
    return os.path.getsize(part)


def _starts_with(path, start):
    """Whether everything in the file `start` is also at the beginning of `path`."""
    if os.path.getsize(start) > os.path.getsize(path):
        return False
    with open(path, "rb") as whole, open(start, "rb") as beginning:
        while chunk := beginning.read(1024 * 1024):
            if whole.read(len(chunk)) != chunk:
                return False
    return True


def _free_name(directory, name, taken=()):
    stem, extension = os.path.splitext(re.sub(r"-\d+(?=\.csv$)", "", name))
    number = 2
    while (f"{stem}-{number}{extension}" in taken
           or os.path.lexists(os.path.join(directory, f"{stem}-{number}{extension}"))):
        number += 1
    return f"{stem}-{number}{extension}"


def move_logs(old, new, save):
    """Move the program's own logs, while logging goes on. Returns the files left behind.

    save() has to store the new folder in the config. The originals are only
    deleted after that. If anything fails before, the new files are removed again
    and the error is raised, so the old folder simply stays in use.
    """
    existed = os.path.isdir(new)
    os.makedirs(new, exist_ok=True)
    made, set_aside, copied = [], [], {}

    def copy(name):
        made.append(os.path.join(new, name + ".part"))
        copied[name] = _copy_log(os.path.join(old, name), os.path.join(new, name))

    try:
        with open(os.path.join(new, "miner_log_test.part"), "wb"):
            pass
        os.remove(os.path.join(new, "miner_log_test.part"))
        same = os.path.isdir(old) and os.path.samefile(old, new)
        if not same:
            for name in _log_files(old):
                copy(name)
        with _log_lock:
            _close_log()
            names = [] if same else _log_files(old)
            for name in names:          # nothing is being written now
                size = os.path.getsize(os.path.join(old, name))
                if copied.get(name) != size:
                    copy(name)
                if copied[name] != size:
                    raise OSError(f"{name} was not copied completely")
            for name in set(copied) - set(names):   # deleted for its age just now
                os.remove(os.path.join(new, name + ".part"))
            taken = set(names)
            for name in names:
                target = os.path.join(new, name)
                part = target + ".part"
                if os.path.exists(target) and not _starts_with(part, target):
                    other = _free_name(new, name, taken)
                    taken.add(other)
                    if name == HISTORY_FILE:    # the graphs only look for this name
                        os.rename(target, os.path.join(new, other))
                        set_aside.append((os.path.join(new, other), target))
                    else:
                        target = os.path.join(new, other)
                if not os.path.exists(target):
                    made.append(target)
                os.replace(part, target)
            save()
            if old != new:
                _log_moved.pop(new, None)
                _log_moved[old] = new
    except BaseException:
        for path in made:
            try:
                os.remove(path)
            except OSError:
                pass
        for path, original in set_aside:
            try:
                os.rename(path, original)
            except OSError:
                pass
        if not existed:
            try:
                os.rmdir(new)
            except OSError:
                pass
        raise
    left = []
    for name in names:
        try:
            os.remove(os.path.join(old, name))
        except OSError:
            left.append(name)           # open in another program
    return left


def _session_for(bitaxe_ip):
    """One pooled, keep-alive connection per miner.

    These boards run a small ESP32 HTTP server with only a handful of sockets.
    A fresh TCP connection every few seconds leaves them accumulating sockets
    in TIME_WAIT and can wedge the listener entirely - the miner keeps hashing
    and its display stays lit, but connects start timing out. Reusing one
    connection per miner avoids that churn.
    """
    with _session_lock:
        session = _sessions.get(bitaxe_ip)
        if session is None:
            session = requests.Session()
            adapter = requests.adapters.HTTPAdapter(pool_connections=1, pool_maxsize=2,
                                                    max_retries=0)
            session.mount("http://", adapter)
            _sessions[bitaxe_ip] = session
    return session


def get_cached_info(bitaxe_ip, max_age=30):
    """Most recent successful reading, so callers don't re-poll the miner.

    The UI refreshes on the same cadence as the tuner; without this they each
    open their own connection for identical data, doubling the load on a
    device that has very little socket headroom.
    """
    with _info_cache_lock:
        entry = _info_cache.get(bitaxe_ip)
    if not entry:
        return None
    fetched_at, info = entry
    return info if (time.time() - fetched_at) <= max_age else None


def load_scaling_table():
    try:
        df = pd.read_csv("cpu_voltage_scaling_safeguards.csv")
        df = df.rename(columns=lambda x: x.strip().lower().replace(" ", "_"))
        df = df.sort_values(by="frequency_(mhz)").reset_index(drop=True)
        return df.to_dict(orient="records")
    except Exception as e:
        print(f"Failed to load CPU scaling table: {e}")
        return []

def is_mujina(bitaxe_ip):
    return get_miner_defaults(bitaxe_ip).get("api") == "mujina"


def _error_window(bitaxe_ip, info):
    """This miner's recent error readings, emptied by a restart or new settings.

    Call with _error_lock held.
    """
    window = _error_windows.setdefault(bitaxe_ip, {"key": None, "uptime": 0, "readings": [],
                                                   "no_dashboard": None})
    key = (info.get("frequency"), info.get("coreVoltage"), info.get("version"))
    uptime = info.get("uptimeSeconds") or 0
    if key != window["key"] or uptime < window["uptime"]:
        window["readings"] = []
    window["key"], window["uptime"] = key, uptime
    return window


def _errors_from_counters(bitaxe_ip, info, now):
    """Error rate from a Bitaxe's own running error counters, or None.

    Counting over the whole window misses nothing between readings, unlike
    averaging the firmware's percentage, which only covers the last second.
    """
    counts = [asic.get("errorCount") for asic in
              (info.get("hashrateMonitor") or {}).get("asics") or []]
    if not counts or not all(isinstance(count, int) for count in counts):
        return None
    with _error_lock:
        readings = _error_window(bitaxe_ip, info)["readings"]
        if readings and (now - readings[-1][0] > ERROR_WINDOW
                         or any(new < old for new, old in zip(counts, readings[-1][1]))):
            readings.clear()                 # a long gap, or the chip was reset
        readings.append((now, counts, info.get("hashRate") or 0))
        while len(readings) > 2 and now - readings[1][0] >= ERROR_WINDOW:
            readings.pop(0)
        start, first, _ = readings[0]
        hash_rate = sum(reading[2] for reading in readings) / len(readings)
    if now - start < ERROR_MIN_SPAN or hash_rate <= 0:
        return None
    errors = sum(counts) - sum(first)
    # Each count stands for 2^32 hashes, like the chip's nonce counter.
    return errors * 2 ** 32 / 1e9 / (now - start) / hash_rate * 100


def _errors_from_dashboard(bitaxe_ip, info, now):
    """Error rate from a NerdQAxe, or None.

    Its regular readings leave errors out, but firmware 1.1.3 has them per chip
    on another page. Firmware without that page is only asked once.
    """
    version = info.get("version") or "unknown"
    with _error_lock:
        if _error_window(bitaxe_ip, info)["no_dashboard"] == version:
            return None
    reading = None
    try:
        response = _session_for(bitaxe_ip).get(f"http://{bitaxe_ip}/api/v2/dashboard", timeout=10)
        if response.status_code < 500:
            try:
                response.raise_for_status()
                performance = response.json()["performance"]
                chips = performance["chips"]
                errors = sum(chip["errorHashRate"] for chip in chips)
                reading = (now, errors, errors + sum(chip["hashRate"] for chip in chips),
                           performance.get("hashRateTimestamp"))
            except (requests.exceptions.HTTPError, ValueError, LookupError, TypeError):
                with _error_lock:
                    _error_window(bitaxe_ip, info)["no_dashboard"] = version
                return None
    except requests.exceptions.RequestException:
        pass                                 # try again with the next reading
    with _error_lock:
        window = _error_window(bitaxe_ip, info)
        readings = window["readings"] = [old for old in window["readings"]
                                         if now - old[0] < ERROR_WINDOW]
        # The miner updates these every 5s; don't count one update twice.
        if reading and reading[2] > 0 and (reading[3] is None or not readings
                                           or readings[-1][3] != reading[3]):
            readings.append(reading)
        total = sum(old[2] for old in readings)
        return sum(old[1] for old in readings) / total * 100 if total else None


def _measure_errors(bitaxe_ip, info):
    """Replace errorPercentage with a one-minute average, where the miner allows it."""
    now = time.time()
    if info.get("errorPercentage") is None:
        rate = _errors_from_dashboard(bitaxe_ip, info, now)
    else:
        info["hashRateHasErrors"] = True
        rate = _errors_from_counters(bitaxe_ip, info, now)
    if rate is not None:
        info["errorPercentage"] = rate


def get_system_info(bitaxe_ip):
    """Fetch system info from the miner's API."""
    try:
        if is_mujina(bitaxe_ip):
            info = mujina.read_info(_session_for(bitaxe_ip), bitaxe_ip)
            if isinstance(info, dict):
                with _info_cache_lock:
                    _info_cache[bitaxe_ip] = (time.time(), info)
            return info
        response = _session_for(bitaxe_ip).get(f"http://{bitaxe_ip}/api/system/info", timeout=10)
        response.raise_for_status()
        info = response.json()
        _measure_errors(bitaxe_ip, info)
        with _info_cache_lock:
            _info_cache[bitaxe_ip] = (time.time(), info)
        return info
    except requests.exceptions.RequestException as e:
        return f"Error fetching system info from {bitaxe_ip}: {e}"

def set_system_settings(bitaxe_ip, core_voltage, frequency):
    """Set system parameters via Bitaxe API dynamically."""
    settings = {"coreVoltage": core_voltage, "frequency": frequency}
    try:
        response = _session_for(bitaxe_ip).patch(f"http://{bitaxe_ip}/api/system",
                                                 json=settings, timeout=10)
        response.raise_for_status()
        return f"{bitaxe_ip} -> Applied settings: Voltage = {core_voltage}mV, Frequency = {frequency}MHz"
    except requests.exceptions.RequestException as e:
        return f"{bitaxe_ip} -> Error setting system settings: {e}"

def restart_bitaxe(bitaxe_ip):
    """Restart the miner using its API."""
    try:
        if is_mujina(bitaxe_ip):
            mujina.reboot(_session_for(bitaxe_ip), bitaxe_ip)
            return f"{bitaxe_ip} -> Restart initiated."
        response = _session_for(bitaxe_ip).post(f"http://{bitaxe_ip}/api/system/restart", timeout=10)
        response.raise_for_status()
        return f"{bitaxe_ip} -> Restart initiated."
    except requests.exceptions.RequestException as e:
        return f"{bitaxe_ip} -> Error restarting system: {e}"

def get_tier_voltage_for_freq(freq, tier_list):
    """Return voltage for the closest frequency in tier list."""
    sorted_tiers = sorted(tier_list, key=lambda x: x["frequency_(mhz)"])
    for tier in reversed(sorted_tiers):
        if freq >= tier["frequency_(mhz)"]:
            return tier["voltage"]
    return sorted_tiers[0]["voltage"]

def _clamp(value, low, high):
    return max(low, min(high, value))


def _fmt(value, spec, missing="-"):
    """Format a reading to a fixed width, or a placeholder if it isn't available.

    Keeps the status line's columns aligned when a board doesn't report a
    field — the NerdQAxe firmware has no error percentage, for instance.
    """
    if not isinstance(value, (int, float)):
        return missing
    try:
        return format(float(value), spec)
    except (ValueError, TypeError):
        return missing

def settle_seconds_for(config):
    """How long to ignore readings after a change, so the die temp, power draw
    and the rolling hashrate average all catch up before the next decision.

    `settle_interval` sets it; without one it depends on which hashrate is used.

    Measured, not guessed: over a 3-hour capture of ~115 real setting changes
    across three miners, temperature took up to ~180-250s to stop moving
    (p90) and the 1-minute hashrate up to ~200s. Half of all changes settled
    almost immediately, though, which is why this is a ceiling and
    `_is_stable` is allowed to end the wait early.
    """
    if config.get("settle_interval"):
        return config["settle_interval"]
    return 180 if config.get("hashrate_source", "hashRate_1m") != "hashRate" else 60


def _is_stable(readings, temp_band, hash_band):
    """True once the last few readings have stopped moving.

    Bands come from the measured noise floor: the 1-minute hashrate has a
    coefficient of variation around 0.4%, so a spread of ~1.5% across four
    consecutive samples means "no longer changing" rather than "identical".
    """
    if len(readings) < 4:
        return False
    recent = readings[-4:]
    temps = [r[0] for r in recent if isinstance(r[0], (int, float))]
    hashes = [r[1] for r in recent if isinstance(r[1], (int, float)) and r[1] > 0]
    if len(temps) < 4 or len(hashes) < 4:
        return False
    if max(temps) - min(temps) > temp_band:
        return False
    mean_hash = sum(hashes) / len(hashes)
    return (max(hashes) - min(hashes)) <= hash_band * mean_hash


def resolve_miner_limits(config, bitaxe_ip, fallbacks):
    """Per-miner tuning limits, re-read from config so edits apply live.

    These used to be frozen as thread arguments, which meant every change in
    the AutoTuner grid needed the tuner stopped and started again.
    """
    entry = {}
    for miner in config.get("miners", []):
        if miner.get("ip") == bitaxe_ip:
            entry = miner
            break
    limits = {}
    for key, fallback in fallbacks.items():
        value = entry.get(key)
        limits[key] = value if isinstance(value, (int, float)) else fallback
    # Cleared, these have a meaning of their own: no power limit, and the same as max_temp.
    limits.update((key, "") for key in ("max_watts", "max_vr_temp") if entry.get(key) == "")
    limits["enforce_safe_pairing"] = bool(config.get("enforce_safe_pairing", False))
    return limits


def resolve_miner_number(config, bitaxe_ip, key, default):
    """Per-miner numeric override, falling back to the global value.

    Needed because a threshold like max_error_percent has to be set by the
    worst chip if it is global: one of these Gammas idles at 0.01% hardware
    errors and another at 1.0-1.5%, so a single ceiling loose enough for the
    second is far too loose for the first.
    """
    for miner in config.get("miners", []):
        if miner.get("ip") == bitaxe_ip:
            value = miner.get(key)
            if isinstance(value, (int, float)):
                return value
            break
    value = config.get(key)
    return value if isinstance(value, (int, float)) else default

def _tier_index_at_or_below(freq, tier_freqs):
    """Index of the highest tier frequency <= freq (-1 if none / empty list)."""
    idx = -1
    for i, f in enumerate(tier_freqs):
        if f <= freq:
            idx = i
        else:
            break
    return idx

def propose_step_up(freq, volt, steps, tier_list, tier_freqs,
                    min_freq, max_freq, min_volt, max_volt,
                    frequency_step, voltage_step):
    """Next higher (frequency, voltage) pair. Tier-aware, and tolerant of
    frequencies that are not exactly on a tier boundary."""
    steps = max(1, int(steps))
    if tier_freqs:
        idx = _tier_index_at_or_below(freq, tier_freqs)
        # If freq sits between tiers, idx is the tier below, so idx+1 is already a step up.
        new_idx = min(idx + steps, len(tier_freqs) - 1)
        new_freq = tier_freqs[new_idx]
        if new_freq <= freq:
            return freq, volt
        new_volt = get_tier_voltage_for_freq(new_freq, tier_list)
    else:
        new_freq = freq + (frequency_step * steps)
        new_volt = volt
        # Keep the voltage ramp tracking the frequency ramp proportionally.
        freq_range = max(1, max_freq - min_freq)
        volt_range = max(1, max_volt - min_volt)
        if (new_freq - min_freq) / freq_range > (new_volt - min_volt) / volt_range:
            new_volt += voltage_step

    new_freq = _clamp(new_freq, min_freq, max_freq)
    new_volt = _clamp(new_volt, min_volt, max_volt)
    return new_freq, new_volt

def propose_step_down(freq, volt, steps, tier_list, tier_freqs,
                      min_freq, max_freq, min_volt, max_volt,
                      frequency_step, voltage_step):
    """Next lower (frequency, voltage) pair. Always finds a lower setting when
    one exists, even if the current frequency is not exactly on a tier."""
    steps = max(1, int(steps))
    if tier_freqs:
        idx = _tier_index_at_or_below(freq, tier_freqs)
        if idx < 0:
            new_freq = max(min_freq, freq - frequency_step)
            new_volt = volt
        else:
            # Snap down: if we're exactly on a tier, move to the previous one.
            new_idx = idx - steps if tier_freqs[idx] >= freq else idx - (steps - 1)
            new_idx = max(0, new_idx)
            new_freq = tier_freqs[new_idx]
            new_volt = get_tier_voltage_for_freq(new_freq, tier_list)
        if new_freq >= freq and freq > min_freq:
            new_freq = max(min_freq, freq - frequency_step)
    else:
        new_freq = max(min_freq, freq - (frequency_step * steps))
        new_volt = max(min_volt, volt - (voltage_step * steps))

    new_freq = _clamp(new_freq, min_freq, max_freq)
    new_volt = _clamp(new_volt, min_volt, max_volt)
    return new_freq, new_volt


# Max Hashrate mode remembers clocks that failed, or it would climb straight
# back to them. A clock that fails again soon after a retry waits twice as long.
FAILED_WAIT_MAX = 8 * 3600
FAILED_COOLING = 120         # after a step down, heat may be left from the last clock


def remember_failed(failed, freq, now, first_wait):
    """Note that this clock went over a limit or was unstable."""
    until, wait = failed.get(freq, (None, None))
    if until is None or now - until > wait:
        wait = first_wait                    # new, or it had worked for a good while
    elif now >= until:
        wait = min(wait * 2, max(FAILED_WAIT_MAX, first_wait))
    failed[freq] = (now + wait, wait)


def climb_ceiling(failed, freq, now, max_freq, frequency_step, tier_freqs):
    """(highest clock to climb to, seconds until more is allowed).

    A clock that is still waiting blocks itself and everything above. Once its
    wait is over it is the highest one allowed, so retries go one at a time.
    """
    above = [f for f in failed if freq < f <= max_freq]
    if not above:
        return max_freq, 0
    lowest = min(above)
    wait = failed[lowest][0] - now
    if wait <= 0:
        # The failed clock may have been a start setting between two tiers.
        return min([f for f in tier_freqs if f >= lowest], default=lowest), 0
    if tier_freqs:
        return max([f for f in tier_freqs if f < lowest], default=freq), wait
    return lowest - frequency_step, wait


# Lowering the voltage below the one that goes with the clock, for miners whose own
# chip doesn't need all of it.
TRIM_ERRORS = 0.5            # only below this share of Max Err %
TRIM_COST = 0.7              # the most extra errors per 10 mV, in %. It buys about 1% clock.
VR_MARGIN = 0.5              # stop climbing this far below Max VR Temp, in °C
INPUT_VOLTS_STOP, INPUT_VOLTS_LOW = 4.9, 4.8     # 5 V miners: stop climbing, back off


def new_trim_state():
    return {
        "before": None,          # what it was like before the last step, while that is judged
        "failed": {},            # mV below the paired voltage -> as remember_failed keeps it
        "hot": set(),            # clocks that failed because of heat, not errors
        "free": 0,               # mV saved, when there is no table to compare with
    }


def may_trim(trim, saving, now):
    """Whether this many mV less, or nearly, hasn't failed lately."""
    return not any(until > now and tried - 3 <= saving for tried, (until, _) in trim["failed"].items())


def new_search_state(steps, wait):
    return {
        "phase": "freq",         # then "volt", then "hold"
        "steps": max(2, int(steps)),
        "direction": -1,         # down first; that's usually where J/TH improves
        "tried": set(),          # directions that were no better with these steps
        "trims": [30, 20, 10],   # mV to try, the next one after each that was no better
        "best": None,
        "last": None,            # the best setting of the search before
        "since": None,
        "wait": wait,            # until the next search
    }


def efficiency_jth(power_watts, hashrate_ghs):
    """Joules per terahash. Lower is better. None when there's nothing to divide by."""
    if not hashrate_ghs or hashrate_ghs <= 0:
        return None
    return power_watts / (hashrate_ghs / 1000.0)


def read_expected_hashrate(info, frequency):
    """Hashrate this miner should be producing at its current frequency, in GH/s.

    Prefers the firmware's own `expectedHashrate` when present. The fallback
    computes it from the core count, defaulting asicCount to 1: axeOS on a
    single-ASIC Bitaxe doesn't report that field at all, and treating a missing
    value as 0 makes the expected hashrate 0, which silently disables every
    check that compares against it.
    """
    reported = info.get("expectedHashrate")
    if isinstance(reported, (int, float)) and reported > 0:
        return float(reported)

    small_core_count = info.get("smallCoreCount") or 0
    asic_count = info.get("asicCount") or 1
    if small_core_count:
        return frequency * ((small_core_count * asic_count) / 1000.0)
    return 0.0


def read_hashrate(info, config):
    """Hashrate to make decisions from, in GH/s.

    The instantaneous `hashRate` swings several percent between polls, so the
    firmware's own rolling average is a far better signal than anything we can
    average ourselves over a few samples. Costs reaction time: a 1-minute
    average needs about a minute after a change before it means anything, which
    is what the settle interval covers.
    """
    source = config.get("hashrate_source", "hashRate_1m")
    for key in (source, "hashRate"):
        value = info.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return 0.0


def read_error_rate(info):
    """Hardware error rate as a percentage, or None if this firmware doesn't report one.

    Deliberately does NOT use sharesRejected: on these miners the rejects are
    "duplicate share" stratum artifacts, which say nothing about chip stability.
    Backing off because of them would cost hashrate for no reason.
    """
    reported = info.get("errorPercentage")
    if isinstance(reported, (int, float)) and reported >= 0:
        return float(reported)
    return None


def good_hashrate(info, hash_rate, errors):
    """The part of a hashrate that is worth something: without the failed hashes.

    A Bitaxe counts every hash the chip tried, so a voltage that is too low looks
    efficient: at 9% errors it still reports 97% of the expected hashrate. The other
    miners already leave the failed ones out.
    """
    if errors is None or not info.get("hashRateHasErrors"):
        return hash_rate
    return hash_rate * (1 - min(errors, 100) / 100)


def steady_hashrate(measured, expected, errors):
    """The good hashrate, from the clock and the errors rather than counted.

    A Bitaxe's counted hashrate differs by about 0.85% from one minute to the next,
    which is as much as a step of the tuner gains. Clock and errors vary far less.
    measured: the counted one, without the failed hashes. It is used if there are no
    error readings, or if it is so much lower that a part of the chip must be idle.
    """
    if errors is None or not expected:
        return measured
    return min(expected * (1 - min(errors, 100) / 100), measured * 1.03)


def input_voltage_5v(info):
    """The supply's voltage in volts on a miner that runs on 5 V, else None."""
    millivolts = info.get("voltage")
    if isinstance(millivolts, (int, float)) and 3000 < millivolts < 6500:
        return millivolts / 1000
    return None


def fan_target(info):
    """The chip temperature the miner's own fan control aims for, or None.

    Also None if the fan is already at full speed: it can't cool any further then.
    """
    speed, target = info.get("fanspeed"), None
    fans = info.get("fans")
    if isinstance(fans, list) and fans and isinstance(fans[0], dict):      # a NerdQAxe
        speed = fans[0].get("speedPerc")
        if fans[0].get("mode") == 2:
            target = (fans[0].get("pid") or {}).get("targetTemp")
    elif info.get("autofanspeed") == 1:
        target = info.get("temptarget")
    if not isinstance(target, (int, float)) or (isinstance(speed, (int, float)) and speed >= 95):
        return None
    return target


def resolve_tune_mode(config, bitaxe_ip):
    """Per-miner tuning objective, falling back to the global default."""
    default_mode = config.get("default_tune_mode", MODE_MAX_HASH)
    for miner in config.get("miners", []):
        if miner.get("ip") == bitaxe_ip:
            mode = miner.get("tune_mode") or default_mode
            break
    else:
        mode = default_mode
    return mode if mode in VALID_MODES else MODE_MAX_HASH


def new_efficiency_state(initial_steps, max_undervolt=50):
    return {
        "phase": "freq",          # "freq" search first, then a voltage trim
        "direction": -1,          # search downward first; that's usually where J/TH improves
        "steps": max(1, int(initial_steps)),
        # How far below the paired voltage the trim may go. The trim's stop
        # signal is a drop in reported hashrate, and a chip can start producing
        # bad shares before that number moves, so the trim is bounded rather
        # than trusted to notice on its own.
        "max_undervolt": max(0, int(max_undervolt)),
        "trim_ref": None,         # voltage the trim measures down from
        "last_eff": None,
        "last_setting": None,
        "best_eff": None,
        "best_setting": None,
        "converged_at": None,
    }


# App-driven tuning for Mujina miners. Hashrate and errors are measured over
# ~131s windows, so a reading is only clean once a full window has passed.
MUJINA_SETTLE = 270
MUJINA_WARMUP = 300
MUJINA_APPLY_GRACE = 20      # time for a sent setting to show up in readings
MUJINA_BACKOFF_COOLDOWN = 30
MUJINA_TRIM_ERRORS = 2.0     # only trade voltage for clocks below this error %

# Fan control ("app_fan"). The miner's fan loop uses an outlet sensor that is
# stuck at 50.0°C, so by itself the fan sits at whatever the curve says for 50°C.
# The app looks the curve up with the working outlet reading instead, and moves
# the 50°C point to get that speed. Warm chips can only ask for more.
MUJINA_FAN_SENSOR = 50.0
MUJINA_FAN_STEP = 5          # the outlet moves the fan in steps of this many %
MUJINA_FAN_COOLING = 0.3     # °C the outlet drops per extra % of fan (measured: ~0.27)
MUJINA_FAN_LAG = 30          # ignore outlet readings this soon after a change
MUJINA_FAN_READINGS = 5      # outlet readings per decision, about a minute
MUJINA_FAN_SLOWER_WAIT = 180  # the outlet must ask for less this long
MUJINA_FAN_SPEEDS = (60, 70, 85, 100)   # steps for warm chips, in %
MUJINA_FAN_LEAD = 2          # speed up this far below Max Temp, before clocks are cut
MUJINA_FAN_BAND = 4          # and slow down again once this much cooler than that
MUJINA_FAN_RAISE_WAIT = 45   # time for one step to cool the chips before the next
MUJINA_FAN_QUIET = 300       # stay cool this long before slowing down a step
MUJINA_FAN_QUIET_MAX = 3600
MUJINA_FAN_CHECK = 300       # how often to look for a curve changed elsewhere

# Automatic restart ("auto_restart"). After some reboots the miner's web page
# comes back but its chip controller doesn't, and the firmware never recovers.
MUJINA_RESTART_AFTER = 360   # chips offline this long, and at least this long
                             # since the miner started (startup can take 180s)
MUJINA_RESTART_GAP = 600     # between attempts
MUJINA_RESTART_TRIES = 3     # then it needs unplugging
MUJINA_RESTART_RESET = 1800  # this much normal mining allows new attempts
MUJINA_RESTART_POLL = 60     # how often to look while the chips are offline


def _mujina_limits(config, bitaxe_ip, psu):
    """Tuning limits for a Mujina miner, or a string saying what's wrong with them.

    The firmware only steps in at ~137W under manual settings, so max_watts
    here is what actually protects the power supply: the configured Max Watts,
    or psu_fraction of the supply's rating when that is blank, and never more
    than the supply can take.

    psu: what mujina.read_psu gave, or None.
    """
    entry = next((m for m in config.get("miners", []) if m.get("ip") == bitaxe_ip), {})
    limits = {}
    for key in ("min_freq", "max_freq", "min_volt", "max_volt", "max_temp"):
        value = entry.get(key)
        if not isinstance(value, (int, float)):
            return f"{key} is not set"
        limits[key] = value
    if not mujina.MIN_FREQ <= limits["min_freq"] <= limits["max_freq"] <= mujina.MAX_FREQ:
        return f"min/max frequency must be within {mujina.MIN_FREQ}-{mujina.MAX_FREQ} MHz"
    if not mujina.MIN_VOLT <= limits["min_volt"] <= limits["max_volt"] <= mujina.MAX_VOLT:
        return f"min/max voltage must be within {mujina.MIN_VOLT}-{mujina.MAX_VOLT} mV"
    fraction = entry.get("psu_fraction", mujina.SUPPLY_SHARE)
    if not isinstance(fraction, (int, float)) or not 0 < fraction <= 1:
        return "psu_fraction must be above 0 and at most 1"

    configured = entry.get("max_watts")
    if not isinstance(configured, (int, float)) or configured <= 0:
        configured = None
    limits["max_watts"], limits["reduced_from"] = configured, None
    if psu:
        psu_watts, cap = psu
        limits["max_watts"] = min(configured or psu_watts * fraction, cap)
        if configured and configured > cap:
            limits["reduced_from"] = configured
    limits["psu_known"] = bool(psu)
    limits["can_search"] = entry.get("new_tuning") is True
    limits["max_errors"] = resolve_miner_number(config, bitaxe_ip, "max_error_percent", 3.0)
    return limits


MUJINA_SEARCH_READINGS = 8   # readings to average before comparing J/TH
MUJINA_SEARCH_GAIN = 0.004   # the least that counts as better


def new_mujina_search(wait=0):
    """For Best Efficiency on a Mujina miner."""
    return {"best": None,        # the best setting's (clock, voltage), J/TH
            "tried": set(),      # settings that were no better than it
            "last": None,        # the best setting of the search before
            "until": None,       # when to search again, once this one is done
            "wait": wait}


def new_mujina_state(now, start=(None, None)):
    return {
        "setting": None,         # (average MHz, mV) the miner should be running
        "sent_at": float("-inf"),
        "settle_until": now + MUJINA_SETTLE,
        "readings": [],
        "origin": None,          # (setting, hashrate) to return to if a trial fails
        "trial": "",             # "climb", "trim" or "search" while origin is set
        "search": new_mujina_search(),
        "banned": {},            # setting -> time it may be tried again
        "over_power": 0,
        "last_backoff": float("-inf"),
        "outside_change": False,  # set for the caller, which then clears the power target
        "start": start,
        "last_hold_log": float("-inf"),
    }


def _mujina_tune_step(bitaxe_ip, info, limits, state, send, log_callback, now, mode, config):
    """One poll of the tuner: at most one change. Returns the reason for it, or "".

    send(freq, volt) applies a change (None = leave alone) and raises on failure,
    in which case the state is untouched and the next poll decides again.
    """
    actual = (info["frequency"], info["coreVoltage"])
    if not all(actual):
        return ""
    if state["setting"] is None:
        state["setting"] = actual
    elif actual != state["setting"] and now - state["sent_at"] >= MUJINA_APPLY_GRACE:
        log_callback(f"{bitaxe_ip} -> Settings changed outside the app. Continuing from "
                     f"{actual[0]} MHz / {actual[1]} mV.", "info")
        state.update(setting=actual, origin=None, trial="", settle_until=now + MUJINA_SETTLE,
                     outside_change=True)
        state["readings"].clear()

    if not info["hashRate"]:     # still starting up, or paused
        state["settle_until"] = max(state["settle_until"], now + MUJINA_WARMUP)
        state["readings"].clear()
        state["over_power"] = 0
        return ""

    freq, volt = state["setting"]
    power, max_watts = info["power"], limits["max_watts"]

    def move(new, reason, level="info"):
        send(new[0] if new[0] != freq else None, new[1] if new[1] != volt else None)
        state.update(setting=new, sent_at=now, settle_until=now + MUJINA_SETTLE)
        state["readings"].clear()
        log_callback(f"{bitaxe_ip} -> {reason} -> {new[0]} MHz / {new[1]} mV", level)
        return reason

    def ban(setting):
        state["banned"][setting] = now + config.get("efficiency_reprobe_interval", 3600)

    def is_banned(setting):
        return state["banned"].get(setting, 0) > now

    def hold_log(message, level="success"):
        if now - state["last_hold_log"] >= config.get("hold_log_interval", 300):
            state["last_hold_log"] = now
            log_callback(f"{bitaxe_ip} -> {message}", level)

    lower_volt, higher_volt = mujina.next_volt(volt, -1), mujina.next_volt(volt, 1)

    # 1. Safety, on every poll. A single high power reading is just ripple.
    state["over_power"] = state["over_power"] + 1 if max_watts and power > max_watts else 0
    too_hot = info["temp"] > limits["max_temp"]
    if too_hot or state["over_power"] >= 2:
        if now - state["last_backoff"] < MUJINA_BACKOFF_COOLDOWN:
            return ""
        if freq > limits["min_freq"]:
            new = (max(limits["min_freq"], min(freq - mujina.FREQ_STEP, limits["max_freq"])), volt)
        elif lower_volt >= limits["min_volt"]:
            new = (freq, lower_volt)
        else:
            hold_log("Over the limit but already at minimum settings.", "warning")
            return ""
        cause = f"{info['temp']}°C" if too_hot else f"{power:.1f} W"
        reason = move(new, f"Over limit ({cause}). Backing off", "warning")
        ban((freq, volt))
        state.update(last_backoff=now, origin=None, trial="")
        return reason

    # 2. Above the configured window, e.g. after a limit was lowered.
    if freq > limits["max_freq"] or volt > limits["max_volt"]:
        new_volt = volt
        while new_volt > limits["max_volt"]:
            new_volt = mujina.next_volt(new_volt, -1)
        reason = move((min(freq, limits["max_freq"]), new_volt), "Above the configured range. Lowering",
                      "warning")
        state.update(origin=None, trial="")
        return reason

    searching = mode != MODE_MAX_HASH
    if searching and not limits["can_search"]:
        hold_log("App tuning on this miner only supports Max Hashrate. Holding its settings.", "warning")
        return ""

    def fits(new, measured):
        """Whether the estimated power (clock x voltage squared) stays under the limit."""
        estimate = measured * (new[0] / freq) * (new[1] / volt) ** 2
        return limits["psu_known"] and estimate <= max_watts * 0.99

    if state["origin"] and (state["trial"] == "search") != searching:
        state.update(origin=None, trial="")          # the goal was changed meanwhile

    start_freq, start_volt = state["start"]
    # Like the other miners, it carries on from its own clock if that is in range.
    if (start_freq or start_volt) and freq < limits["min_freq"]:
        new = (_clamp(start_freq or freq, limits["min_freq"], limits["max_freq"]),
               _clamp(start_volt or volt, limits["min_volt"], limits["max_volt"]))
        if new[1] == mujina.FORBIDDEN_VOLT:
            new = (new[0], mujina.next_volt(new[1], -1))
        if new != (freq, volt) and fits(new, power):
            reason = move(new, "Start settings")
            state["start"] = (None, None)
            return reason
    state["start"] = (None, None)

    # 3. Measure, once the last change has settled.
    errors = info["errorPercentage"]
    if now < state["settle_until"] or not isinstance(errors, (int, float)):
        return ""
    readings = state["readings"]
    readings.append((info["hashRate"], errors, power, info["temp"]))
    del readings[:-18]           # about two measurement windows
    if len(readings) < (MUJINA_SEARCH_READINGS if searching else 2):
        return ""
    hash_rate, errors, power, temp = (sum(column) / len(readings) for column in zip(*readings))

    def undo(why):
        origin = state["origin"][0]
        reason = move(origin, f"{why}. Going back", "warning")
        ban((freq, volt))
        state.update(origin=None, trial="")
        return reason

    def attempt(new, trial, reason):
        result = move(new, reason, "success")
        state["origin"] = state["origin"] or ((freq, volt), hash_rate)
        state["trial"] = trial
        return result

    def search_step():
        """Best Efficiency: try the settings next to the best one until none is better.

        The best one is measured again after each that wasn't, so that a change in
        the room's temperature doesn't count as a gain.
        """
        search, here = state["search"], (freq, volt)
        jth = power / hash_rate * 1000
        if state["origin"]:
            if jth > search["best"][1] * (1 - MUJINA_SEARCH_GAIN):
                search["tried"].add(here)
                return undo(f"{jth:.2f} J/TH is no better than {search['best'][1]:.2f}")
            state.update(origin=None, trial="")
            search.update(best=(here, jth), tried=set())
        elif search["best"] is None or search["best"][0] != here:    # new, or something moved it
            search.update(new_mujina_search(search["wait"]), last=search["last"], best=(here, jth))
        elif search["until"] and now < search["until"]:
            hold_log(f"Holding best efficiency: {freq} MHz / {volt} mV at {jth:.2f} J/TH, "
                     f"{hash_rate:.0f} GH/s, {errors:.1f}% errors.")
            return ""
        else:
            if search["until"]:
                search.update(tried=set(), until=None)
            search["best"] = (here, jth)

        step = 2 * mujina.FREQ_STEP          # one step changes less than can be measured
        cool = temp < limits["max_temp"] - config.get("temp_tolerance", 2)
        for new in ((freq, lower_volt), (freq - step, volt), (freq - step, lower_volt),
                    (freq + step, volt)):
            if (limits["min_freq"] <= new[0] <= limits["max_freq"]
                    and limits["min_volt"] <= new[1] <= limits["max_volt"]
                    and new not in search["tried"] and not is_banned(new)
                    and (new[0] < freq or new[1] < volt or (cool and fits(new, power)))):
                return attempt(new, "search", f"{jth:.2f} J/TH. Trying another setting")

        retry = config.get("efficiency_reprobe_interval", 3600)
        search["wait"] = (min(search["wait"] * 2, max(FAILED_WAIT_MAX, retry))
                          if search["last"] == here and search["wait"] else retry)
        search.update(last=here, until=now + search["wait"])
        log_callback(f"{bitaxe_ip} -> Best efficiency: {freq} MHz / {volt} mV at {jth:.2f} J/TH. "
                     f"Checking again in {search['wait'] / 3600:.1f} h.", "success")
        if freq - step < limits["min_freq"]:
            log_callback(f"{bitaxe_ip} -> That is about its Min Freq. A lower one may save more "
                         f"energy.", "info")
        return ""

    # 4. Too many errors: more voltage if the supply allows it, else less clock.
    if errors > limits["max_errors"]:
        if searching and state["origin"]:
            state["search"]["tried"].add((freq, volt))
            return undo(f"{errors:.1f}% errors")
        raised = (freq, higher_volt)
        if limits["can_search"] and errors > limits["max_errors"] * 4 and not state["origin"]:
            # Far too little, for example after a firmware update. Don't take all day.
            for _ in range(2):
                further = (freq, mujina.next_volt(raised[1], 1))
                if further[1] <= limits["max_volt"] and fits(further, power) and not is_banned(further):
                    raised = further
        if (state["trial"] != "trim" and raised[1] <= limits["max_volt"]
                and fits(raised, power) and not is_banned(raised)):
            return move(raised, f"{errors:.1f}% errors. Raising voltage", "warning")
        if state["origin"]:
            return undo(f"{errors:.1f}% errors")
        if freq > limits["min_freq"]:
            reason = move((max(limits["min_freq"], freq - mujina.FREQ_STEP), volt),
                          f"{errors:.1f}% errors. Lowering clocks", "warning")
            ban((freq, volt))
            return reason
        hold_log(f"{errors:.1f}% errors but already at minimum clocks.", "warning")
        return ""

    if searching:
        return search_step()

    # 5. Did the last trial pay off? A trim may cost a little, as it only exists
    #    to make room for a climb; a climb has to earn its place.
    if state["origin"]:
        allowed = 0.985 if state["trial"] == "trim" else 0.995
        if hash_rate < state["origin"][1] * allowed:
            return undo(f"{hash_rate:.0f} GH/s is no better")
        if state["trial"] == "climb":
            state.update(origin=None, trial="")

    if volt < limits["min_volt"] and fits((freq, higher_volt), power):
        return move((freq, higher_volt), "Below the configured voltage. Raising")

    # 6. Climb, or free up power for a climb by trimming voltage.
    climbed = (freq + mujina.FREQ_STEP, volt)
    limiter = "power"
    if climbed[0] > limits["max_freq"]:
        limiter = "max frequency"
    elif temp >= limits["max_temp"] - config.get("temp_tolerance", 2):
        limiter = "temperature"
    elif not limits["psu_known"]:
        limiter = "power supply unknown"
    elif is_banned(climbed):
        limiter = "next step failed recently"
    elif fits(climbed, power):
        return attempt(climbed, "climb", f"{power:.0f} W, {temp:.0f}°C. Climbing")
    elif (errors < MUJINA_TRIM_ERRORS and lower_volt >= limits["min_volt"]
            and not is_banned((freq, lower_volt)) and not is_banned((climbed[0], lower_volt))):
        return attempt((freq, lower_volt), "trim", f"{errors:.1f}% errors at {power:.0f} W. Trimming voltage")

    if state["origin"]:
        return undo("Trim left no room to climb")
    hold_log(f"Holding at {freq} MHz / {volt} mV: {hash_rate:.0f} GH/s, {temp:.0f}°C, "
             f"{power:.1f} W of {max_watts or 0:.0f} W, {errors:.1f}% errors ({limiter}).")
    return ""


def new_mujina_fan_state():
    return {
        "speed": None,           # what the miner's 50°C point is set to
        "pending": None,         # a speed being sent, in case the reply gets lost
        "follow": None,          # speed asked for by the outlet temperature
        "chip": 0,               # speed asked for by warm chips, 0 = none
        "outlets": [],           # (time, °C)
        "less_since": None,      # since when the outlet has been asking for less
        "checked": float("-inf"),
        "changed": float("-inf"),
        "lowered": float("-inf"),
        "cool_since": None,
        "quiet": MUJINA_FAN_QUIET,
        "unverified": False,     # a change whose effect hasn't been seen yet
        "sent_auto": False,
    }


def _curve_with_speed(base, speed):
    """The user's curve with its 50°C point moved to speed, still never falling."""
    if abs(_curve_duty(base, MUJINA_FAN_SENSOR) - speed) < 0.5:
        return list(base)
    curve = [(temp, min(duty, speed) if temp < MUJINA_FAN_SENSOR else max(duty, speed))
             for temp, duty in base if temp != MUJINA_FAN_SENSOR]
    if len(curve) == 8:          # the most the miner takes
        curve.remove(min(curve[1:-1], key=lambda point: abs(point[0] - MUJINA_FAN_SENSOR)))
    return sorted(curve + [(MUJINA_FAN_SENSOR, speed)])


def _same_curve(a, b):
    """Equal, allowing for the miner rounding what it saves."""
    return len(a) == len(b) and all(abs(x - y) < 0.1 for p, q in zip(a, b) for x, y in zip(p, q))


def _curve_duty(curve, temp):
    if temp <= curve[0][0]:
        return curve[0][1]
    for (t0, d0), (t1, d1) in zip(curve, curve[1:]):
        if temp <= t1:
            return d0 + (temp - t0) * (d1 - d0) / (t1 - t0) if t1 > t0 else d1
    return curve[-1][1]


def _outlet_speed(base, outlet, current):
    """Speed to move to for this outlet temperature, or current if close enough.

    A faster fan cools the outlet, which lowers what the curve asks for. Going
    straight to the curve's figure would overshoot and swing up and down, so aim
    for where the two should meet.
    """
    slope = max(_curve_duty(base, outlet + 1) - _curve_duty(base, outlet),
                _curve_duty(base, outlet) - _curve_duty(base, outlet - 1))
    change = (_curve_duty(base, outlet) - current) / (1 + MUJINA_FAN_COOLING * slope)
    if abs(change) < 3:
        return current
    # Steps are counted from the user's own 50°C speed, so that one comes back exactly.
    normal = round(_curve_duty(base, MUJINA_FAN_SENSOR))
    steps = (current + change - normal) / MUJINA_FAN_STEP
    speed = normal + MUJINA_FAN_STEP * round(steps)
    if speed == current:
        speed += MUJINA_FAN_STEP if change > 0 else -MUJINA_FAN_STEP
    return max(round(base[0][1]), min(100, speed))


def _is_fan_curve(curve, base, speed):
    """Whether this is the user's curve as the fan control sets it for that speed."""
    # The app's first fan control raised the whole curve instead of one point,
    # and may have left it like that.
    return _same_curve(curve, _curve_with_speed(base, speed)) or (
        speed in MUJINA_FAN_SPEEDS and speed > _curve_duty(base, MUJINA_FAN_SENSOR)
        and _same_curve(curve, [(temp, max(duty, speed)) for temp, duty in base]))


def _mujina_fan_off(session, bitaxe_ip, entry, log_callback):
    """Give the miner the user's own curve back, once fan control is off.

    Returns True after sending it. "fan_curve" is only emptied once the miner is
    seen to have it, on a later poll.
    """
    base = [tuple(point) for point in entry["fan_curve"]]
    curve = mujina.read_fan_curve(session, bitaxe_ip)
    if not _same_curve(curve, base):
        if any(_is_fan_curve(curve, base, speed) for speed in range(101)):
            mujina.set_fan_curve(session, bitaxe_ip, base)
            return True
        log_callback(f"{bitaxe_ip} -> Fan control is off. The fan curve was changed on the miner, "
                     f"so it is left as it is.", "info")
    else:
        log_callback(f"{bitaxe_ip} -> Fan control is off. The miner uses your own fan curve.", "adjust")
    update_miner(bitaxe_ip, {"fan_curve": []})
    return False


def _mujina_fan_step(session, bitaxe_ip, entry, temp, max_temp, state, log_callback, now):
    """One poll of the fan control. Returns what it did, or "".

    The user's own curve is kept in "fan_curve"; the miner's copy has its 50°C
    point moved to the speed wanted now.
    """
    def sync():
        """Compare the miner's curve with ours; anything else is a new one from the user."""
        curve = mujina.read_fan_curve(session, bitaxe_ip)
        state["checked"] = now
        base = [tuple(point) for point in entry.get("fan_curve") or []]
        if base:
            # After an app restart, any speed may still be set from last time.
            known = (range(101) if state["speed"] is None
                     else {state["speed"], state["pending"]} - {None})
            for speed in known:
                if _is_fan_curve(curve, base, speed):
                    if state["speed"] is None:
                        state["follow"] = speed
                    state.update(speed=speed, pending=None)
                    return base
        update_miner(bitaxe_ip, {"fan_curve": [list(point) for point in curve]})
        entry["fan_curve"] = curve
        speed = round(_curve_duty(curve, MUJINA_FAN_SENSOR))
        state.update(speed=speed, pending=None, follow=speed, chip=0, less_since=None)
        log_callback(f"{bitaxe_ip} -> Using the miner's fan curve as yours ({speed}% at "
                     f"{MUJINA_FAN_SENSOR:.0f}°C).", "info")
        return curve

    if (state["speed"] is None or not entry.get("fan_curve")
            or now - state["checked"] >= MUJINA_FAN_CHECK):
        base = sync()
        state["unverified"] |= state["speed"] > _curve_duty(base, MUJINA_FAN_SENSOR) + 1
    base = [tuple(point) for point in entry["fan_curve"]]

    try:
        actual, outlet = mujina.read_fan(session, bitaxe_ip)
    except (requests.exceptions.RequestException, ValueError, LookupError):
        actual = outlet = None       # the chip temperature still counts

    if state["unverified"] and actual is not None and now - state["changed"] >= 10:
        state["unverified"] = False
        if actual < state["speed"] - 3:
            if state["sent_auto"]:
                log_callback(f"{bitaxe_ip} -> The fan is at {actual}% instead of {state['speed']}% "
                             f"and isn't responding.", "error")
                return ""
            mujina.fan_auto(session, bitaxe_ip)       # most likely left in manual mode
            state.update(sent_auto=True, unverified=True, changed=now)
            log_callback(f"{bitaxe_ip} -> The fan was at {actual}% instead of {state['speed']}%. "
                         f"Switched it to automatic mode.", "warning")
            return "Fan set to automatic"
        state["sent_auto"] = False

    # 1. The outlet, on the user's curve. The middle of the last few readings
    #    ignores the odd jump.
    if (isinstance(outlet, (int, float)) and 5 <= outlet <= 110
            and now - state["changed"] >= MUJINA_FAN_LAG):
        state["outlets"].append((now, outlet))
    state["outlets"] = [r for r in state["outlets"] if now - r[0] <= 120][-MUJINA_FAN_READINGS:]
    if len(state["outlets"]) == MUJINA_FAN_READINGS:
        outlet = statistics.median(value for _, value in state["outlets"])
        follow = _outlet_speed(base, outlet, state["follow"])
    elif not state["outlets"] and now - state["changed"] > 120:
        outlet, follow = None, round(_curve_duty(base, MUJINA_FAN_SENSOR))    # no usable reading
    else:
        follow = state["follow"]
    if follow >= state["follow"] or state["chip"] > state["follow"]:
        # Air cooled by the extra speed for warm chips says nothing about the normal speed.
        state["less_since"] = None
        follow = max(follow, state["follow"])
    else:
        state["less_since"] = state["less_since"] or now
        if now - state["less_since"] < MUJINA_FAN_SLOWER_WAIT:
            follow = state["follow"]

    # 2. Warm chips, on every poll.
    chip = state["chip"]
    raise_at = max_temp - MUJINA_FAN_LEAD
    if temp <= 0 or temp >= raise_at - MUJINA_FAN_BAND:
        state["cool_since"] = None
    elif state["cool_since"] is None:
        state["cool_since"] = now
    if temp > max_temp:
        chip = 100
    elif temp > raise_at:
        if now - state["changed"] >= MUJINA_FAN_RAISE_WAIT:
            chip = next((s for s in MUJINA_FAN_SPEEDS if s > max(state["speed"], follow)), 100)
    elif chip and state["cool_since"] is not None and now - state["cool_since"] >= state["quiet"]:
        chip = max((s for s in MUJINA_FAN_SPEEDS if s < chip), default=0)

    speed = max(follow, chip)
    if speed != state["speed"]:
        previous = base
        base = sync()            # never overwrite a curve that was just changed elsewhere
        if base != previous:
            return ""
    before = state["speed"]
    if speed != before:
        state["pending"] = speed
        mujina.set_fan_curve(session, bitaxe_ip, _curve_with_speed(base, speed))
        state.update(speed=speed, pending=None, changed=now, unverified=True, outlets=[])
    if chip > state["chip"]:
        # Needed again soon after slowing down: wait longer before the next try,
        # so the fan doesn't keep going up and down.
        soon = now - state["lowered"] < 1800
        state["quiet"] = min(state["quiet"] * 2, MUJINA_FAN_QUIET_MAX) if soon else MUJINA_FAN_QUIET
    elif chip < state["chip"]:
        state.update(lowered=now, cool_since=None)
    if follow != state["follow"]:
        state["less_since"] = None
    by_chip = chip != state["chip"] and (chip == speed or speed < before)
    state.update(chip=chip, follow=follow)
    if speed == before:
        return ""
    cause = (f"hottest chip {temp}°C" if by_chip
             else f"outlet {outlet:.1f}°C" if outlet is not None else "no outlet reading")
    reason = f"Fan {'up' if speed > before else 'down'} to {speed}%"
    log_callback(f"{bitaxe_ip} -> {reason} ({cause})", "adjust")
    return reason


def new_mujina_restart_state():
    return {
        "offline_since": None,   # chips offline, with the web page answering
        "mining_since": None,
        "tries": 0,
        "last_try": 0.0,
        "gave_up": False,
        "announced": False,      # said that the chips are offline
    }


def _mujina_restart_step(bitaxe_ip, uptime, state, log_callback, now):
    """Restart a miner whose chips stay offline.

    uptime is None when that isn't what is wrong. Returns the CSV event, or "".
    """
    state["mining_since"] = None
    if uptime is None:
        state["offline_since"] = None
        return ""
    if state["offline_since"] is None:
        state["offline_since"] = now
        if not state["announced"]:
            state["announced"] = True
            log_callback(f"{bitaxe_ip} -> The miner is on, but its chips aren't responding.", "warning")
    if (min(now - state["offline_since"], uptime) < MUJINA_RESTART_AFTER
            or now - state["last_try"] < MUJINA_RESTART_GAP):
        return ""
    if state["tries"] >= MUJINA_RESTART_TRIES:
        if state["gave_up"]:
            return ""
        state["gave_up"] = True
        log_callback(f"{bitaxe_ip} -> The chips still aren't responding after {state['tries']} "
                     f"restarts. The miner needs unplugging for about 10 seconds.", "error")
        return "restart_gave_up"
    state["tries"] += 1
    state["last_try"] = now
    state["offline_since"] = None
    log_callback(f"{bitaxe_ip} -> Chips offline for {MUJINA_RESTART_AFTER // 60} minutes. Restarting the "
                 f"miner (attempt {state['tries']} of {MUJINA_RESTART_TRIES}).", "error")
    result = restart_bitaxe(bitaxe_ip)
    log_callback(result, "error" if "Error" in result else "info")
    return f"chips_offline_restart_{state['tries']}"


def _mujina_restart_ok(bitaxe_ip, hash_rate, state, log_callback, now):
    """Note a good reading, and allow new attempts after enough normal mining."""
    if state["announced"]:
        state["announced"] = False
        log_callback(f"{bitaxe_ip} -> The chips are responding again.", "success")
    state["offline_since"] = None
    if not hash_rate:
        state["mining_since"] = None
    elif state["mining_since"] is None:
        state["mining_since"] = now
    elif state["tries"] and now - state["mining_since"] >= MUJINA_RESTART_RESET:
        state.update(tries=0, gave_up=False)


def _monitor_mujina(bitaxe_ip, log_callback, stop_event):
    """Monitor a Mujina miner, and tune it one of two ways (or not at all).

    "app_autotune": true   - the app sets clocks and voltage within the miner's
                             limits and a share of its power supply's rating.
                             With "app_fan" it also runs the fan.
    "firmware_autotune"    - otherwise, unless false, the miner's own AutoTune is
                             kept on the chosen objective; nothing else is sent.
    There is deliberately no flatline restart: hashrate is measured over ~131s
    windows, so identical readings are normal. With "auto_restart" the app does
    restart the miner when its chips stay offline.
    """
    session = _session_for(bitaxe_ip)
    applied_mode = None          # None = profile needs checking against the miner
    consecutive_failures = 0
    last_data_log = 0.0
    event = ""
    tuner = None                 # app tuning state, while app_autotune is on
    psu = None                   # kept over an outage in case the next read fails
    setup = []                   # one-off writes still to do before tuning
    psu_checked = 0.0
    active_limits = None
    fan = new_mujina_fan_state()
    fan_failed = False
    restart = new_mujina_restart_state()

    while running and not stop_event.is_set():
        config = load_config()
        # The firmware wants AutoTune writes at least 5s apart.
        interval = max(5, resolve_miner_number(config, bitaxe_ip, "monitor_interval", 15))
        mode = resolve_tune_mode(config, bitaxe_ip)
        row = {"timestamp": datetime.now().isoformat(timespec="seconds"),
               "ip": bitaxe_ip, "mode": mode}

        try:
            info = get_system_info(bitaxe_ip)
            if stop_event.is_set():
                break

            if isinstance(info, str):
                consecutive_failures += 1
                applied_mode = None          # it may come back without its profile
                tuner = None                 # or on other settings, or another supply
                backoff = min(interval * (2 ** min(consecutive_failures, 5)), 300)
                failure = f"unreachable_{consecutive_failures}"
                if get_miner_defaults(bitaxe_ip).get("auto_restart") is True:
                    uptime = mujina.chips_offline_uptime(session, bitaxe_ip)
                    if not running or stop_event.is_set():
                        break
                    if uptime is not None:
                        backoff = min(backoff, MUJINA_RESTART_POLL)
                    done = _mujina_restart_step(bitaxe_ip, uptime, restart, log_callback, time.time())
                    failure = "; ".join(filter(None, (failure, done)))
                else:
                    restart = new_mujina_restart_state()
                data_log_row(config, {**row, "event": failure})
                if consecutive_failures in (2, 4) or consecutive_failures % 10 == 0:
                    log_callback(f"{info} (retry {consecutive_failures}, "
                                 f"next in {int(backoff)}s)", "error")
                stop_event.wait(backoff)
                continue

            if consecutive_failures:
                event = f"recovered_after_{consecutive_failures}"
                if consecutive_failures > 1:
                    log_callback(f"{bitaxe_ip} -> Back online after {consecutive_failures} "
                                 f"failed reads.", "success")
                consecutive_failures = 0
            _mujina_restart_ok(bitaxe_ip, info["hashRate"], restart, log_callback, time.time())

            entry = get_miner_defaults(bitaxe_ip)
            app_tuning = entry.get("app_autotune") is True
            if app_tuning:
                applied_mode = None
                now = time.time()
                if tuner is None:
                    start = tuple(value if isinstance(value, (int, float)) else None
                                  for value in (entry.get("start_freq"), entry.get("start_volt")))
                    # Start settings are for the app starting, not for every outage.
                    tuner = new_mujina_state(now, start if active_limits is None else (None, None))
                    if event.startswith("recovered"):
                        tuner["settle_until"] = now + MUJINA_WARMUP
                    setup = ["autotune", "power_target"]
                    psu_checked = 0.0
                try:
                    if psu_checked == 0.0 or (psu is None and now - psu_checked >= 300):
                        psu_checked = now
                        psu = mujina.read_psu(session, bitaxe_ip) or psu
                except requests.exceptions.RequestException as e:
                    log_callback(f"{bitaxe_ip} -> Could not read the power supply: {e}", "error")

                limits = _mujina_limits(config, bitaxe_ip, psu)
                if limits != active_limits:
                    if isinstance(limits, str):
                        log_callback(f"{bitaxe_ip} -> Not tuning, only monitoring: {limits}.", "error")
                    else:
                        watts = f"{limits['max_watts']:.0f} W" if limits["max_watts"] else "unknown"
                        log_callback(f"{bitaxe_ip} -> App tuning. Power limit {watts} "
                                     f"(supply: {psu[0] if psu else 'unknown'} W), max {limits['max_temp']}°C.",
                                     "info")
                        if limits["reduced_from"]:
                            log_callback(f"{bitaxe_ip} -> Max Watts {limits['reduced_from']} is too much for "
                                         f"the supply ({psu[0]:.0f} W). "
                                         f"Using {watts}.", "warning")
                        tuner["banned"].clear()
                        tuner["search"] = new_mujina_search()
                    active_limits = limits

                try:
                    if isinstance(limits, str):
                        pass
                    elif setup:
                        # Either of these would fight the app. One write per poll:
                        # the firmware drops writes that come too close together.
                        if setup[0] == "autotune":
                            if mujina.get_profile(session, bitaxe_ip) is not None:
                                mujina.set_profile(session, bitaxe_ip, None)
                                log_callback(f"{bitaxe_ip} -> Miner AutoTune turned off", "adjust")
                        else:
                            mujina.power_target_off(session, bitaxe_ip)
                        setup.pop(0)
                    else:
                        event = _mujina_tune_step(
                            bitaxe_ip, info, limits, tuner,
                            lambda freq, volt: mujina.set_tuning(session, bitaxe_ip, freq, volt),
                            log_callback, now, mode, config) or event
                        if tuner["outside_change"]:
                            # The dashboard's Apply Mode also switches on the
                            # power target, and so may whatever just moved the
                            # voltage. Clear it on the next poll.
                            tuner["outside_change"] = False
                            setup = ["power_target"]
                except (requests.exceptions.RequestException, ValueError) as e:
                    log_callback(f"{bitaxe_ip} -> Error changing miner settings: {e}", "error")

                if entry.get("app_fan") is True and isinstance(limits, dict):
                    try:
                        done = _mujina_fan_step(session, bitaxe_ip, entry, info["temp"],
                                                limits["max_temp"], fan, log_callback, now)
                        event = "; ".join(filter(None, (event, done)))
                        fan_failed = False
                    except (requests.exceptions.RequestException, ValueError, LookupError) as e:
                        if not fan_failed:       # retried on every poll; say it once
                            log_callback(f"{bitaxe_ip} -> Error controlling the fan: {e}", "error")
                        fan_failed = True
            else:
                tuner = None
                active_limits = None

            fan_sent = False
            if not (app_tuning and entry.get("app_fan") is True) and entry.get("fan_curve"):
                fan = new_mujina_fan_state()
                try:
                    fan_sent = _mujina_fan_off(session, bitaxe_ip, entry, log_callback)
                    fan_failed = False
                except (requests.exceptions.RequestException, ValueError, LookupError) as e:
                    if not fan_failed:
                        log_callback(f"{bitaxe_ip} -> Error restoring the fan curve: {e}", "error")
                    fan_failed = True

            # Not in the same poll as the curve: the firmware drops writes that
            # come too close together.
            if (not app_tuning and entry.get("firmware_autotune", True) and mode != applied_mode
                    and not fan_sent):
                profile = mujina.PROFILES[mode]
                try:
                    if mujina.get_profile(session, bitaxe_ip) != profile:
                        mujina.set_profile(session, bitaxe_ip, profile)
                        event = f"AutoTune {profile}"
                        log_callback(f"{bitaxe_ip} -> Miner AutoTune set to '{profile}'", "adjust")
                    applied_mode = mode
                except requests.exceptions.RequestException as e:
                    log_callback(f"{bitaxe_ip} -> Error setting miner AutoTune: {e}", "error")

            hash_rate, expected = info["hashRate"], info["expectedHashrate"]
            jth = efficiency_jth(info["power"], hash_rate)
            log_callback(
                f"{bitaxe_ip:<15} "
                f"{_fmt(info['temp'], '5.1f'):>5}°C  "
                f"VR {'-':>4}°C | "
                f"{_fmt(hash_rate, '6.0f'):>6}/{_fmt(expected, '5.0f'):<5} GH/s | "
                f"{_fmt(info['power'], '6.2f'):>6} W | "
                f"{_fmt(jth, '5.1f'):>5} J/TH | "
                f"{_fmt(info['errorPercentage'], '5.2f'):>5}% err | "
                f"{_fmt(info['coreVoltage'], '4.0f'):>4} mV | "
                f"{_fmt(info['frequency'], '4.0f'):>4} MHz", "status")

            now = time.time()
            if event or now - last_data_log >= config.get("data_log_interval", 30):
                data_log_row(config, {
                    **row, "event": event,
                    "frequency": info["frequency"], "core_voltage": info["coreVoltage"],
                    "temp": info["temp"], "power": round(info["power"], 3),
                    "hashrate": hash_rate, "hashrate_1m": hash_rate,
                    "expected_hashrate": expected,
                    "hashrate_ratio": round(hash_rate / expected, 4) if expected else "",
                    "jth": round(jth, 3) if jth else "",
                    "error_percentage": info["errorPercentage"],
                    **({key: active_limits[key] for key in ("max_temp", "max_freq", "max_watts")}
                       if isinstance(active_limits, dict) else {}),
                })
                last_data_log = now
                event = ""
        except Exception as e:
            log_callback(f"{bitaxe_ip} -> UNCAUGHT ERROR: {e}", "error")

        stop_event.wait(interval)

    log_callback(f"{bitaxe_ip} -> Monitoring stopped.", "warning")


def _current_settings(bitaxe_ip, min_freq, stop_event):
    """The clock and voltage a miner is running at, or None to use the start settings.

    None when it doesn't answer, or runs below Min Freq: a Bitaxe that shut
    itself down from heat comes back at 50 MHz, which is no place to carry on from.
    """
    for attempt in range(3):
        if attempt and stop_event.wait(5):
            return None
        info = get_system_info(bitaxe_ip)
        if isinstance(info, dict):
            frequency, voltage = info.get("frequency"), info.get("coreVoltage")
            if (isinstance(frequency, (int, float)) and isinstance(voltage, (int, float))
                    and frequency >= min_freq and voltage > 0):
                return round(frequency), round(voltage)
            return None
    return None


def monitor_and_adjust(bitaxe_ip, bitaxe_type, interval, log_callback,
                       min_freq, max_freq, min_volt, max_volt,
                       max_temp, max_watts, start_freq=None, start_volt=None, max_vr_temp=None):
    """Monitor and auto-adjust miner settings toward the configured objective.

    Two objectives, selected per miner via `tune_mode` in config.json:
      * "max_hash"   - hold the miner as close to its temperature ceiling as the
                       power and VR limits allow; that's where peak hashrate lives.
      * "efficiency" - hill-climb on J/TH (watts per terahash), coarse-to-fine,
                       and park at the measured minimum.
    Safety limits apply identically in both modes and are checked every poll.
    """
    global running

    running = True
    stop_event = _stop_event_for(bitaxe_ip)

    if is_mujina(bitaxe_ip):
        _monitor_mujina(bitaxe_ip, log_callback, stop_event)
        return

    config = load_config()
    improved = get_miner_defaults(bitaxe_ip).get("new_tuning") is True

    # Flatline detection (thresholds re-read live, below)
    hashrate_history = []

    # max_watts deliberately excluded: blank or 0 means "don't limit on power",
    # leaving temperature as the binding constraint.
    required_fields = [min_freq, max_freq, min_volt, max_volt, max_temp]
    if any(value is None or value == "" for value in required_fields):
        log_callback(f"{bitaxe_ip} -> Missing AutoTuner settings. Skipping tuning.", "error")
        return

    if max_vr_temp in (None, ""):
        max_vr_temp = max_temp

    current_frequency = start_freq if start_freq not in [None, ""] else min_freq
    current_voltage = start_volt if start_volt not in [None, ""] else min_volt
    current_frequency = _clamp(current_frequency, min_freq, max_freq)
    current_voltage = _clamp(current_voltage, min_volt, max_volt)

    start_limits = {"min_freq": min_freq, "max_freq": max_freq,
                    "min_volt": min_volt, "max_volt": max_volt,
                    "max_temp": max_temp, "max_watts": max_watts,
                    "max_vr_temp": max_vr_temp}
    active_limits = resolve_miner_limits(config, bitaxe_ip, start_limits)

    # Carry on from where the miner is, so that restarting this program doesn't
    # throw away the climb. The start settings are for when that isn't possible.
    running_at = _current_settings(bitaxe_ip, min_freq, stop_event)
    if stop_event.is_set():
        log_callback(f"{bitaxe_ip} -> Autotuning stopped.", "warning")
        return
    scaling_table = chips.voltage_table(bitaxe_type, get_cached_info(bitaxe_ip), load_scaling_table())

    def rebuild_tiers():
        """Tier list depends on the pairing flag and the frequency window."""
        tiers = scaling_table if active_limits["enforce_safe_pairing"] else []
        freqs = sorted(t["frequency_(mhz)"] for t in tiers) if tiers else []
        return tiers, [f for f in freqs if min_freq <= f <= max_freq]

    tier_list, tier_freqs = rebuild_tiers()

    undervolt = 0
    if running_at:
        current_frequency = _clamp(running_at[0], min_freq, max_freq)
        current_voltage = _clamp(running_at[1], min_volt, max_volt)
        log_callback(f"{bitaxe_ip} -> Carrying on from {current_frequency} MHz / "
                     f"{current_voltage} mV.", "info")
        if improved or resolve_tune_mode(config, bitaxe_ip) == MODE_EFFICIENCY:
            undervolt = config.get("max_undervolt_mv", 50)      # trimmed on purpose

    # With safe pairing on, a start voltage below the paired value for the start
    # frequency just makes the tuner crawl upward one step at a time while the
    # miner underperforms. Snap it up front (never down — a deliberate undervolt
    # is left alone).
    if tier_list:
        paired_volt = _clamp(get_tier_voltage_for_freq(current_frequency, tier_list), min_volt, max_volt)
        if paired_volt - undervolt > current_voltage:
            log_callback(f"{bitaxe_ip} -> Start voltage {current_voltage}mV is below the paired value "
                         f"for {current_frequency} MHz. Starting at {paired_volt}mV.", "info")
            current_voltage = paired_volt

    # The first readings after a clock is lowered still come from the higher one.
    # They must not count against the new clock.
    last_step_down = 0
    if running_at != (current_frequency, current_voltage):
        applied_settings = set_system_settings(bitaxe_ip, current_voltage, current_frequency)
        log_callback(applied_settings, "error" if "Error" in applied_settings else "adjust")
        if running_at and current_frequency < running_at[0]:
            last_step_down = time.time()

    active_mode = resolve_tune_mode(config, bitaxe_ip)
    log_callback(f"{bitaxe_ip} -> Tuning objective: "
                 f"{'maximum hashrate' if active_mode == MODE_MAX_HASH else 'best efficiency (J/TH)'}", "info")

    # Measurement state: samples are only collected after the miner has settled.
    consecutive_failures = 0
    last_data_log = 0.0
    pending_event = ""
    samples = []
    settling = []
    settle_until = time.time() + settle_seconds_for(config)
    settle_min_until = time.time() + config.get("settle_min_interval", 60)

    def fresh_search():
        if improved:
            return new_search_state(config.get("efficiency_probe_steps", 4),
                                    config.get("efficiency_reprobe_interval", 3600))
        return new_efficiency_state(config.get("efficiency_probe_steps", 4),
                                    config.get("max_undervolt_mv", 50))

    eff_state = fresh_search()
    trim = new_trim_state()
    low_input = 0                # readings in a row with too little supply voltage
    fan_warned = None
    last_config_refresh = 0
    failed = {}                  # Max Hashrate: clock -> (retry time, wait)
    failed_error_limit = None

    nonlocal_event = [""]        # last action, picked up by the next logged row

    def apply(new_frequency, new_voltage, reason, level="info"):
        """Apply a setting change and reset the measurement window."""
        nonlocal current_frequency, current_voltage, settle_until, settle_min_until
        if new_frequency == current_frequency and new_voltage == current_voltage:
            return False
        current_frequency, current_voltage = new_frequency, new_voltage
        log_callback(f"{bitaxe_ip} -> {reason} -> {new_frequency} MHz / {new_voltage} mV", level)
        result = set_system_settings(bitaxe_ip, new_voltage, new_frequency)
        log_callback(result, "error" if "Error" in result else "adjust")
        nonlocal_event[0] = reason.split(". ")[-1].strip()[:40]
        samples.clear()
        settling.clear()
        settle_until = time.time() + settle_seconds
        settle_min_until = time.time() + config.get("settle_min_interval", 60)
        return True

    def paired(freq):
        """The voltage that goes with a clock, within the limits. Only with a table."""
        return _clamp(get_tier_voltage_for_freq(freq, tier_list), min_volt, max_volt)

    def saved(setting=None):
        """How many mV this (clock, voltage) is below the voltage that goes with the clock."""
        if not tier_list:
            return trim["free"]
        freq, volt = setting or (current_frequency, current_voltage)
        return max(0, paired(freq) - volt)

    def keep_saving(propose, steps, freqs, setting=None):
        """propose_step_up or _down, without giving up the voltage that was saved."""
        freq, volt = setting or (current_frequency, current_voltage)
        new_freq, new_volt = propose(freq, volt, steps, tier_list, freqs, min_freq, max_freq,
                                     min_volt, max_volt, frequency_step, voltage_step)
        if improved and tier_list and new_freq != freq:
            new_volt = _clamp(new_volt - saved((freq, volt)), min_volt, max_volt)
        return new_freq, new_volt

    def deepest():
        """The most mV to save. Without error readings, too little voltage shows up late."""
        return max_undervolt if avg_errors is not None else max_undervolt / 2

    def climb(avg_temp, avg_vr, avg_power, good_hash, avg_errors, supply):
        """One decision for Max Hashrate: a higher clock, or less voltage to make room for one.

        Once heat or power stops the climb, voltage that isn't needed is what is left to
        gain: 10 mV less saves about 1.7% of the power, which allows about 1% more clock.
        """
        before, trim["before"] = trim["before"], None
        if before:
            if avg_errors is None or before["errors"] is None:
                cost, most = (1 - good_hash / before["good"]) * 100, 1.0
            else:
                cost, most = avg_errors - before["errors"], TRIM_COST * before["step"] / 10
            if cost > most or good_hash < before["good"] * 0.985:
                remember_failed(trim["failed"], saved(), now, reprobe_interval)
                trim["free"] = max(0, trim["free"] - before["step"])
                apply(*before["setting"], f"Less voltage costs {cost:.1f}% of the hashrate. Going back",
                      "warning")
                return
            for freq in trim["hot"]:         # with less power, these may work after all
                failed.pop(freq, None)
            trim["hot"].clear()

        room = min(target_temp - avg_temp, max_vr_temp - VR_MARGIN - avg_vr)
        ceiling, wait = climb_ceiling(failed, current_frequency, now, max_freq, frequency_step,
                                      tier_freqs)
        limiter = ("power" if avg_power >= watt_ceiling
                   else "VR temp" if avg_vr >= max_vr_temp - VR_MARGIN
                   else "temp" if room <= 0
                   else "supply voltage" if supply and supply < INPUT_VOLTS_STOP else "")
        if not limiter and ceiling > current_frequency:
            steps = _clamp(int(room / 1.5), 1, 8)
            if power_limited:                # 5 MHz takes about 1% more power
                steps = _clamp(int((watt_ceiling / avg_power - 1) / 0.012), 1, steps)
            new_frequency, new_voltage = keep_saving(
                propose_step_up, steps, [f for f in tier_freqs if f <= ceiling])
            if apply(min(new_frequency, ceiling), new_voltage,
                     f"{round(avg_temp, 1)}°C, {round(room, 1)}°C headroom. Climbing", "success"):
                return
        if current_frequency >= max_freq:
            limiter = limiter or "max frequency"
        elif limiter or any(freq > current_frequency for freq in trim["hot"]):
            if (current_voltage - voltage_step >= min_volt and saved() + voltage_step <= deepest()
                    and (avg_errors or 0) < max_error_percent * TRIM_ERRORS
                    and may_trim(trim, saved() + voltage_step, now)):
                before = {"setting": (current_frequency, current_voltage), "errors": avg_errors,
                          "good": good_hash, "step": voltage_step}
                errors = "" if avg_errors is None else f", {avg_errors:.2f}% errors"
                apply(current_frequency, current_voltage - voltage_step,
                      f"Held back by {limiter or 'heat'}{errors}. Lowering voltage", "success")
                trim["before"] = before
                trim["free"] += voltage_step
                return
        hold_log(f"{bitaxe_ip} -> Holding at {current_frequency} MHz / {current_voltage} mV — "
                 f"{round(avg_temp, 1)}°C, {int(good_hash)} GH/s"
                 f"{f', {round(avg_power / good_hash * 1000, 1)} J/TH' if good_hash else ''} "
                 + (f"({limiter}-limited)." if limiter else
                    f"(next step failed recently, trying again in {max(1, round(wait / 60))} min)."))

    def search(jth, power, good_hash, avg_temp, avg_vr, supply):
        """One measurement of the search for Best Efficiency, and its next step.

        First the clock, in steps that get smaller, then the voltage. Everything is
        compared with the best setting so far. jth is None if this one was unstable.
        """
        state, here = eff_state, (current_frequency, current_voltage)
        if state["phase"] == "hold":
            if now - state["since"] < state["wait"]:
                hold_log(f"{bitaxe_ip} -> Holding best efficiency: {here[0]} MHz / {here[1]} mV at "
                         f"{round(jth or state['best']['jth'], 2)} J/TH.")
                return
            log_callback(f"{bitaxe_ip} -> Checking for a better setting.", "info")
            state.update(phase="freq", steps=2, direction=-1, tried=set(), trims=[10, -10],
                         last=state["best"]["setting"], best=None)
        best, measured = state["best"], {"setting": here, "jth": jth, "power": power, "good": good_hash}
        if best is None or (here == best["setting"] and jth):
            if jth is None:
                return
            state["best"] = measured
        elif here != best["setting"]:
            if jth is None:
                better = False
            elif state["phase"] == "freq":
                better = jth < best["jth"] * (1 - max(0.005, eff_deadband * state["steps"] / 8))
            elif here[1] < best["setting"][1]:
                # Power is a steadier reading than J/TH, which moves too little per step.
                better = (power < best["power"] * 0.99 and good_hash > best["good"] * 0.99
                          and jth < best["jth"])
            else:
                better = jth < best["jth"] * 0.997
            if better:
                state["best"] = measured
                state["tried"] = {-state["direction"]}       # that is where it came from
            elif state["phase"] == "freq":
                state["tried"].add(state["direction"])
            else:
                if jth is None:
                    remember_failed(trim["failed"], saved(), now, reprobe_interval)
                state["trims"].pop(0)
        best = state["best"]
        found = f"Best {best['jth']:.2f} J/TH at {best['setting'][0]} MHz / {best['setting'][1]} mV"

        while state["phase"] == "freq":
            if len(state["tried"]) == 2:
                state.update(steps=state["steps"] // 2, tried=set(), direction=-1)
                if state["steps"] < 2:       # one tier changes less than can be measured
                    state["phase"] = "volt"
                    state["reference"] = best["setting"][1]
                    break
            if state["direction"] in state["tried"]:
                state["direction"] *= -1
            up = state["direction"] > 0
            if not up or (power < watt_ceiling and avg_temp < target_temp
                          and avg_vr < max_vr_temp - VR_MARGIN
                          and not (supply and supply < INPUT_VOLTS_STOP)):
                new = keep_saving(propose_step_up if up else propose_step_down, state["steps"],
                                  tier_freqs, best["setting"])
                if new[0] != best["setting"][0] and apply(*new, f"{found}. Trying another clock"):
                    return
            state["tried"].add(state["direction"])

        freq, volt = best["setting"]
        while state["trims"]:
            new_volt = volt - state["trims"][0]
            below = (saved((freq, new_volt)) if tier_list else state["reference"] - new_volt)
            if (min_volt <= new_volt <= max_volt and below <= deepest()
                    and (state["trims"][0] < 0 or may_trim(trim, below, now))
                    and apply(freq, new_volt, f"{found}. Trying another voltage")):
                return
            state["trims"].pop(0)

        last = state["last"]
        same = last and abs(last[0] - freq) <= 10 and abs(last[1] - volt) <= 10
        state.update(phase="hold", since=now,
                     wait=min(state["wait"] * 2, max(FAILED_WAIT_MAX, reprobe_interval)) if same
                     else reprobe_interval)
        apply(freq, volt, "Going to the best setting")
        log_callback(f"{bitaxe_ip} -> {found}. Checking again in {state['wait'] / 3600:.1f} h.", "success")
        if freq <= min_freq:
            log_callback(f"{bitaxe_ip} -> That is its Min Freq. A lower one may save more energy.", "info")

    settle_seconds = settle_seconds_for(config)
    last_hold_log = [0.0]

    def hold_log(message, level="success"):
        """Steady-state 'nothing to do' messages, throttled so they don't flood the log."""
        now = time.time()
        if now - last_hold_log[0] >= config.get("hold_log_interval", 300):
            last_hold_log[0] = now
            log_callback(message, level)

    while running and not stop_event.is_set():
        try:
            if time.time() - last_config_refresh > 5:
                config = load_config()
                last_config_refresh = time.time()

                # Live limits: apply edits from the AutoTuner grid without a restart.
                new_limits = resolve_miner_limits(config, bitaxe_ip, start_limits)
                if new_limits != active_limits:
                    changed = [k for k in new_limits if new_limits[k] != active_limits[k]]
                    active_limits = new_limits
                    min_freq, max_freq = active_limits["min_freq"], active_limits["max_freq"]
                    min_volt, max_volt = active_limits["min_volt"], active_limits["max_volt"]
                    max_temp, max_watts = active_limits["max_temp"], active_limits["max_watts"]
                    max_vr_temp = active_limits["max_vr_temp"] or max_temp
                    tier_list, tier_freqs = rebuild_tiers()
                    log_callback(f"{bitaxe_ip} -> Settings changed ({', '.join(changed)}). "
                                 f"Applying without restart.", "info")
                    # A narrowed window may leave the miner outside it.
                    clamped_f = _clamp(current_frequency, min_freq, max_freq)
                    clamped_v = _clamp(current_voltage, min_volt, max_volt)
                    if (clamped_f, clamped_v) != (current_frequency, current_voltage):
                        if clamped_f < current_frequency:
                            last_step_down = time.time()        # as after a start
                        apply(clamped_f, clamped_v, "Now outside the configured range. Clamping",
                              "warning")
                    eff_state = fresh_search()
                    failed.clear()           # they failed under other limits
                    trim = new_trim_state()
                    fan_warned = None

                # Live-switchable objective: picked up within one config refresh.
                new_mode = resolve_tune_mode(config, bitaxe_ip)
                if new_mode != active_mode:
                    active_mode = new_mode
                    failed.clear()
                    eff_state = fresh_search()
                    trim = new_trim_state()
                    samples.clear()
                    log_callback(f"{bitaxe_ip} -> Objective switched to "
                                 f"{'maximum hashrate' if active_mode == MODE_MAX_HASH else 'best efficiency (J/TH)'}.",
                                 "info")

            voltage_step = config.get("voltage_step", 10)
            frequency_step = config.get("frequency_step", 5)
            temp_tolerance = config.get("temp_tolerance", 2)
            # Per-miner override so one flaky board can be polled more slowly
            # without slowing the healthy ones - which is what you need to tell
            # "this miner is being hammered" from "this miner's network drops".
            interval = max(1, resolve_miner_number(config, bitaxe_ip, "monitor_interval",
                                                   config.get("monitor_interval", 5)))
            settle_seconds = settle_seconds_for(config)
            min_samples = max(2, config.get("min_samples", 4))
            if improved and active_mode == MODE_EFFICIENCY:
                min_samples = max(min_samples, math.ceil(60 / interval))    # small gains need it
            step_down_cooldown = config.get("step_down_cooldown", 20)
            # Power limiting is optional. Without it the tuner climbs on
            # temperature alone and power is recorded but never acted on.
            power_limited = isinstance(max_watts, (int, float)) and max_watts > 0
            watt_ceiling = (max_watts * config.get("power_headroom", 0.97)
                            if power_limited else float("inf"))
            underperf_ratio = config.get("underperformance_ratio", 0.90)
            max_error_percent = resolve_miner_number(config, bitaxe_ip, "max_error_percent", 3.0)
            if max_error_percent != failed_error_limit:
                failed_error_limit = max_error_percent
                failed.clear()
                trim = new_trim_state()
            flatline_repeat_count = config.get("flatline_hashrate_repeat_count", 5)
            flatline_enabled = config.get("flatline_detection_enabled", True)
            eff_deadband = config.get("efficiency_deadband", 0.02)
            reprobe_interval = config.get("efficiency_reprobe_interval", 3600)
            target_temp = max_temp - temp_tolerance
            max_undervolt = config.get("max_undervolt_mv", 50)
            info = get_system_info(bitaxe_ip)
            if not running or stop_event.is_set():
                break

            if isinstance(info, str):
                consecutive_failures += 1
                data_log_row(config, {"timestamp": datetime.now().isoformat(timespec="seconds"),
                                      "ip": bitaxe_ip, "mode": active_mode,
                                      "event": f"unreachable_{consecutive_failures}",
                                      "frequency": current_frequency,
                                      "core_voltage": current_voltage,
                                      "max_temp": max_temp,
                                      "max_vr_temp": max_vr_temp,
                                      "max_freq": max_freq,
                                      "max_watts": max_watts if power_limited else ""})
                # Ease off an unresponsive miner rather than retrying every few
                # seconds - if its HTTP server is wedged, hammering it doesn't help.
                backoff = min(interval * (2 ** min(consecutive_failures, 5)), 300)
                # Announce from the SECOND failure. A single missed read that
                # recovers on the next attempt is a network blip, not news -
                # it still goes to the CSV as unreachable_1, so the outage
                # report sees it even though the console stays quiet.
                if consecutive_failures in (2, 4) or consecutive_failures % 10 == 0:
                    log_callback(f"{info} (retry {consecutive_failures}, "
                                 f"next in {int(backoff)}s)", "error")
                stop_event.wait(backoff)
                continue

            if not isinstance(info, dict):
                log_callback(f"{bitaxe_ip} -> Unexpected system info format: {info}", "error")
                stop_event.wait(interval)
                continue

            if consecutive_failures:
                # Always recorded, so the outage's length is recoverable from
                # the log; only announced if the outage itself was announced.
                data_log_row(config, {"timestamp": datetime.now().isoformat(timespec="seconds"),
                                      "ip": bitaxe_ip, "mode": active_mode,
                                      "event": f"recovered_after_{consecutive_failures}",
                                      "frequency": current_frequency,
                                      "core_voltage": current_voltage,
                                      "max_temp": max_temp,
                                      "max_vr_temp": max_vr_temp,
                                      "max_freq": max_freq,
                                      "max_watts": max_watts if power_limited else ""})
                if consecutive_failures > 1:
                    log_callback(f"{bitaxe_ip} -> Back online after {consecutive_failures} "
                                 f"failed reads.", "success")
                consecutive_failures = 0

            expected_hashrate = read_expected_hashrate(info, current_frequency)

            temp = info.get("temp", 0)
            vr_temp = info.get("vrTemp", 0) or 0
            raw_hash_rate = info.get("hashRate", 0) or 0
            hash_rate = read_hashrate(info, config)
            error_rate = read_error_rate(info)
            power_consumption = info.get("power", 0) or 0
            now = time.time()

            # Flatline detection runs on the instantaneous figure, as it always has.
            hashrate_history.append(raw_hash_rate)
            if len(hashrate_history) > flatline_repeat_count:
                hashrate_history.pop(0)

            if flatline_enabled and len(set(hashrate_history)) == 1 and len(hashrate_history) == flatline_repeat_count:
                log_callback(f"{bitaxe_ip} -> Flatline detected ({raw_hash_rate} GH/s). Restarting...", "error")
                restart_bitaxe(bitaxe_ip)
                hashrate_history.clear()
                samples.clear()
                settling.clear()
                settle_until = time.time() + max(settle_seconds, 60)
                settle_min_until = time.time() + config.get("settle_min_interval", 60)
                stop_event.wait(60)
                continue

            jth = efficiency_jth(power_consumption, hash_rate)
            # Boards that report no hardware error rate (older NerdQAxe firmware)
            # show hashrate against expected instead - that is the signal the
            # tuner actually gates them on, so the column is never dead space.
            if isinstance(error_rate, (int, float)):
                err_field = f"{error_rate:5.2f}% err"
            elif expected_hashrate > 0 and hash_rate > 0:
                err_field = f"{(hash_rate / expected_hashrate - 1) * 100:+5.1f}% hr "
            else:
                err_field = f"{'-':>5}  err"
            # Fixed-width columns so successive lines stack readably. Optional
            # readings keep their column with a placeholder rather than being
            # omitted, otherwise a board that reports no error rate (the
            # NerdQAxes) would shift every field after it out of alignment.
            log_callback(
                f"{bitaxe_ip:<15} "
                f"{_fmt(temp, '5.1f'):>5}°C  "
                f"VR {_fmt(vr_temp, '4.1f'):>4}°C | "
                f"{_fmt(hash_rate, '6.0f'):>6}/{_fmt(expected_hashrate, '5.0f'):<5} GH/s | "
                f"{_fmt(power_consumption, '6.2f'):>6} W | "
                f"{_fmt(jth, '5.1f'):>5} J/TH | "
                f"{err_field} | "
                f"{_fmt(current_voltage, '4.0f'):>4} mV | "
                f"{_fmt(current_frequency, '4.0f'):>4} MHz", "status")

            # Data log. Dense while the miner is settling after a change (that
            # is where the interesting dynamics are) and sparse while holding
            # steady, plus an unconditional row for every action or problem.
            settling_now = now < settle_until
            log_every = config.get("data_log_interval", 30)
            event = nonlocal_event[0] or pending_event
            if event or settling_now or (now - last_data_log) >= log_every:
                ratio = (hash_rate / expected_hashrate) if expected_hashrate else None
                data_log_row(config, {
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "ip": bitaxe_ip,
                    "mode": active_mode,
                    "phase": eff_state.get("phase") if active_mode == MODE_EFFICIENCY else "",
                    "event": event,
                    "frequency": current_frequency,
                    "core_voltage": current_voltage,
                    "temp": temp,
                    "vr_temp": vr_temp,
                    "power": round(power_consumption, 3) if power_consumption else power_consumption,
                    "hashrate": round(raw_hash_rate, 2) if raw_hash_rate else raw_hash_rate,
                    "hashrate_1m": round(hash_rate, 2) if hash_rate else hash_rate,
                    "expected_hashrate": round(expected_hashrate, 1) if expected_hashrate else "",
                    "hashrate_ratio": round(ratio, 4) if ratio else "",
                    "jth": round(jth, 3) if jth else "",
                    "error_percentage": error_rate if error_rate is not None else "",
                    # Blank max_watts means the power ceiling is switched off,
                    # which is not the same as a ceiling of 0.
                    "max_temp": max_temp,
                    "max_vr_temp": max_vr_temp,
                    "max_freq": max_freq,
                    "max_watts": max_watts if power_limited else "",
                })
                last_data_log = now
                nonlocal_event[0] = ""
                pending_event = ""

            # ---------------------------------------------------------------
            # 1. Safety limits. Checked on every poll, in both modes, without
            #    waiting for a measurement window.
            # ---------------------------------------------------------------
            supply = input_voltage_5v(info) if improved else None
            low_input = low_input + 1 if supply and supply < INPUT_VOLTS_LOW else 0
            over_limit = (temp is None or temp > max_temp or vr_temp > max_vr_temp or
                          (power_limited and power_consumption > max_watts) or low_input >= 2)

            aims_for = fan_target(info) if active_mode == MODE_MAX_HASH else None
            if aims_for and aims_for >= target_temp and aims_for != fan_warned:
                fan_warned = aims_for
                log_callback(f"{bitaxe_ip} -> The miner's own fan control aims for {aims_for:g}°C, "
                             f"but the clock only goes up below {target_temp:g}°C. Set a lower "
                             f"fan target on the miner's page, or raise Max Temp.", "warning")

            if over_limit:
                pending_event = pending_event or "over_limit"
                if now - last_step_down >= step_down_cooldown:
                    if temp is None or temp > max_temp:
                        reason, overshoot = "temp", (temp - max_temp) if temp else 2
                    elif vr_temp > max_vr_temp:
                        reason, overshoot = "VR temp", vr_temp - max_vr_temp
                    elif low_input >= 2:
                        reason, overshoot = "supply voltage", 1
                    else:
                        reason, overshoot = "power", 1
                    steps = _clamp(int(overshoot / 1.5) + 1, 1, 8)
                    new_frequency, new_voltage = keep_saving(propose_step_down, steps, tier_freqs)
                    too_fast = current_frequency
                    if apply(new_frequency, new_voltage, f"Over {reason} limit. Backing off", "warning"):
                        # Only the clock that went over is to blame, not the ones
                        # passed on the way down while the chip is still cooling.
                        if (temp is not None and active_mode == MODE_MAX_HASH
                                and now - last_step_down > FAILED_COOLING):
                            remember_failed(failed, too_fast, now, reprobe_interval)
                            trim["hot"].add(too_fast)
                    else:
                        log_callback(f"{bitaxe_ip} -> Over {reason} limit but already at minimum settings.", "warning")
                    last_step_down = now
                    trim["before"] = None
                    # A forced move invalidates any efficiency search in progress.
                    eff_state = fresh_search()
                stop_event.wait(interval)
                continue

            # ---------------------------------------------------------------
            # 2. Measurement window. Ignore readings until the miner has settled,
            #    then average several samples so decisions aren't made on noise.
            # ---------------------------------------------------------------
            if now < settle_until:
                # Adaptive settling: wait out the full window only if the miner
                # is still moving. Measured settle times ranged from immediate
                # to ~250s, so a fixed wait is either too slow or too short.
                settling.append((temp, hash_rate))
                if len(settling) > 4:
                    settling.pop(0)
                if now >= settle_min_until and _is_stable(
                        settling,
                        config.get("settle_stable_temp", 1.0),
                        config.get("settle_stable_hashrate", 0.015)):
                    settle_until = now
                    settling.clear()
                else:
                    stop_event.wait(interval)
                    continue

            samples.append((temp, hash_rate, power_consumption,
                            error_rate if error_rate is not None else -1, vr_temp))
            if len(samples) < min_samples:
                stop_event.wait(interval)
                continue

            avg_temp = sum(s[0] for s in samples) / len(samples)
            avg_hash = sum(s[1] for s in samples) / len(samples)
            avg_power = sum(s[2] for s in samples) / len(samples)
            error_samples = [s[3] for s in samples if s[3] >= 0]
            avg_errors = (sum(error_samples) / len(error_samples)) if error_samples else None
            avg_vr = sum(s[4] for s in samples) / len(samples)
            samples.clear()
            good_hash = (steady_hashrate(good_hashrate(info, avg_hash, avg_errors),
                                         expected_hashrate, avg_errors) if improved else avg_hash)
            avg_jth = efficiency_jth(avg_power, good_hash)

            # ---------------------------------------------------------------
            # 3. Stability guard, both modes.
            #
            # Where the firmware reports a hardware error rate, that is the real
            # signal: a chip pushed past its stable point produces bad nonces
            # while its reported hashrate still looks fine. Otherwise fall back
            # to comparing against the expected hashrate, which only notices
            # once the damage is large enough to move the average.
            # ---------------------------------------------------------------
            hashrate_ok = (expected_hashrate <= 0 or
                           avg_hash >= expected_hashrate * underperf_ratio)
            errors_ok = (avg_errors is None or avg_errors <= max_error_percent)
            healthy = hashrate_ok and errors_ok

            if not healthy:
                unhealthy_reason = (f"{round(avg_errors, 2)}% hardware errors" if not errors_ok
                                    else f"{int(avg_hash)}/{int(expected_hashrate)} GH/s")
                best = eff_state.get("best_setting")
                saving, trim["before"] = saved(), None
                if improved and active_mode == MODE_EFFICIENCY and eff_state["best"] and (
                        eff_state["best"]["setting"] != (current_frequency, current_voltage)):
                    log_callback(f"{bitaxe_ip} -> Unstable ({unhealthy_reason}).", "warning")
                    search(None, avg_power, good_hash, avg_temp, avg_vr, supply)
                elif improved and saving > 0:
                    # Too little voltage. Give some back, and don't take it again for a while.
                    remember_failed(trim["failed"], saving, now, reprobe_interval)
                    steps = math.ceil(avg_errors / max_error_percent) if avg_errors else 2
                    give = min(saving, voltage_step * steps)
                    trim["free"] = max(0, trim["free"] - give)
                    new_frequency = current_frequency
                    if (avg_power >= watt_ceiling or avg_temp >= target_temp
                            or avg_vr >= max_vr_temp - VR_MARGIN):      # no room for more power
                        new_frequency = keep_saving(propose_step_down, 1, tier_freqs)[0]
                    volt = (paired(new_frequency) - saving + give if tier_list
                            else current_voltage + give)
                    apply(new_frequency, _clamp(volt, min_volt, max_volt),
                          f"Unstable ({unhealthy_reason}). Giving back voltage", "warning")
                    eff_state = fresh_search()
                elif (active_mode == MODE_EFFICIENCY and best
                        and best != (current_frequency, current_voltage)):
                    # A probe went too far. Fall back to the best setting that
                    # was actually measured healthy rather than blindly adding volts.
                    apply(best[0], best[1],
                          f"Probe unhealthy ({unhealthy_reason}). "
                          f"Reverting to best known-good", "warning")
                    eff_state["converged_at"] = now
                elif current_voltage < max_volt and avg_power < watt_ceiling:
                    new_voltage = _clamp(current_voltage + voltage_step, min_volt, max_volt)
                    apply(current_frequency, new_voltage,
                          f"Unstable ({unhealthy_reason}). Raising voltage", "warning")
                    eff_state = fresh_search()
                else:
                    new_frequency, new_voltage = keep_saving(propose_step_down, 1, tier_freqs)
                    too_fast = current_frequency
                    # Low hashrate without errors is more likely a pool outage
                    # than a bad clock. Where errors aren't reported, a moderate
                    # drop is the only sign of one.
                    clock_failed = not errors_ok or (avg_errors is None
                                                     and avg_hash > expected_hashrate / 2)
                    if (apply(new_frequency, new_voltage,
                              f"Unstable ({unhealthy_reason}) at max voltage. Backing off", "warning")
                            and clock_failed and active_mode == MODE_MAX_HASH):
                        remember_failed(failed, too_fast, now, reprobe_interval)
                    last_step_down = now
                    eff_state = fresh_search()
                stop_event.wait(interval)
                continue

            # ---------------------------------------------------------------
            # 4. Objective.
            # ---------------------------------------------------------------
            if improved and active_mode == MODE_EFFICIENCY:
                search(avg_jth, avg_power, good_hash, avg_temp, avg_vr, supply)
            elif improved:
                climb(avg_temp, avg_vr, avg_power, good_hash, avg_errors, supply)
            elif active_mode == MODE_EFFICIENCY:
                _efficiency_step(
                    bitaxe_ip, log_callback, apply, eff_state, avg_jth, avg_temp,
                    current_frequency, current_voltage, tier_list, tier_freqs,
                    min_freq, max_freq, min_volt, max_volt, frequency_step, voltage_step,
                    watt_ceiling, avg_power, target_temp, eff_deadband, reprobe_interval,
                    config.get("efficiency_probe_steps", 4), hold_log, now)
            else:
                headroom = target_temp - avg_temp
                if headroom > 0 and avg_power < watt_ceiling and vr_temp < max_vr_temp:
                    # Proportional climb: big moves while far from the ceiling,
                    # single tiers once we're close, so it converges without overshooting.
                    steps = _clamp(int(headroom / 1.5), 1, 8)
                    ceiling, wait = climb_ceiling(failed, current_frequency, now, max_freq,
                                                  frequency_step, tier_freqs)
                    if ceiling > current_frequency:
                        new_frequency, new_voltage = propose_step_up(
                            current_frequency, current_voltage, steps, tier_list,
                            [f for f in tier_freqs if f <= ceiling],
                            min_freq, max_freq, min_volt, max_volt, frequency_step, voltage_step)
                        new_frequency = min(new_frequency, ceiling)
                    if ceiling <= current_frequency < max_freq:
                        hold_log(f"{bitaxe_ip} -> Holding at {current_frequency} MHz / {current_voltage} mV — "
                                 f"{round(avg_temp, 1)}°C, {int(avg_hash)} GH/s (next step failed recently, "
                                 f"trying again in {max(1, round(wait / 60))} min).")
                    elif ceiling <= current_frequency:
                        log_callback(f"{bitaxe_ip} -> {round(avg_temp, 1)}°C with "
                                     f"{round(headroom, 1)}°C of headroom, but already at max settings "
                                     f"({current_frequency} MHz / {current_voltage} mV).", "info")
                    elif not apply(new_frequency, new_voltage,
                                 f"{round(avg_temp, 1)}°C, {round(headroom, 1)}°C headroom. Climbing",
                                 "success"):
                        log_callback(f"{bitaxe_ip} -> {round(avg_temp, 1)}°C with "
                                     f"{round(headroom, 1)}°C of headroom, but already at max settings "
                                     f"({current_frequency} MHz / {current_voltage} mV).", "info")
                else:
                    if power_limited and avg_power >= watt_ceiling:
                        limiter = f"power, {round(avg_power, 1)}W of {max_watts}W"
                    elif vr_temp >= max_vr_temp:
                        # Worth calling out separately: a VR limit set at or below
                        # where the board idles pins the tuner in place — it can
                        # neither climb nor (being not strictly over) back off.
                        limiter = f"VR temp, {vr_temp}°C vs max_vr_temp {max_vr_temp}"
                    else:
                        limiter = "temp"
                    hold_log(f"{bitaxe_ip} -> Holding at {current_frequency} MHz / {current_voltage} mV — "
                             f"{round(avg_temp, 1)}°C, {int(avg_hash)} GH/s"
                             f"{f', {round(avg_jth, 1)} J/TH' if avg_jth else ''} "
                             f"({limiter}-limited).")

            stop_event.wait(interval)

        except Exception as e:
            log_callback(f"{bitaxe_ip} -> UNCAUGHT ERROR: {str(e)}", "error")
            stop_event.wait(max(1, interval))

    log_callback(f"{bitaxe_ip} -> Autotuning stopped.", "warning")


def _efficiency_step(bitaxe_ip, log_callback, apply, eff_state, avg_jth, avg_temp,
                     current_frequency, current_voltage, tier_list, tier_freqs,
                     min_freq, max_freq, min_volt, max_volt, frequency_step, voltage_step,
                     watt_ceiling, avg_power, target_temp, deadband, reprobe_interval,
                     initial_steps, hold_log, now):
    """One iteration of a hill climb that minimises J/TH, in two phases.

    Phase 1 ("freq") walks the frequency axis coarse-to-fine: probe, compare
    J/TH with the previous measurement, keep going while it improves; when it
    stops improving, fall back to the best setting, reverse, and halve the step.

    Phase 2 ("volt") then trims voltage down one step at a time at that
    frequency, which is where most of the remaining efficiency hides — the
    paired voltage is a safe guess, not this chip's minimum. It stops at the
    first step that doesn't help, or that costs hashrate.

    After both phases the miner holds until the next re-probe.
    """
    if avg_jth is None:
        return

    setting = (current_frequency, current_voltage)

    # Track the best setting seen this search.
    if eff_state["best_eff"] is None or avg_jth < eff_state["best_eff"]:
        eff_state["best_eff"] = avg_jth
        eff_state["best_setting"] = setting

    # Converged: hold until it's time to re-probe (ambient drifts, so the
    # optimum moves over hours).
    if eff_state["converged_at"] is not None:
        if now - eff_state["converged_at"] >= reprobe_interval:
            log_callback(f"{bitaxe_ip} -> Re-probing efficiency curve.", "info")
            eff_state.update(new_efficiency_state(initial_steps, eff_state.get("max_undervolt", 50)))
        else:
            hold_log(f"{bitaxe_ip} -> Holding best efficiency: {current_frequency} MHz / "
                     f"{current_voltage} mV at {round(avg_jth, 2)} J/TH.")
        return

    probe_args = (eff_state, tier_list, tier_freqs, min_freq, max_freq,
                  min_volt, max_volt, frequency_step, voltage_step,
                  watt_ceiling, avg_power, avg_temp, target_temp)

    previous_eff = eff_state["last_eff"]
    eff_state["last_eff"] = avg_jth
    eff_state["last_setting"] = setting

    # First measurement of this phase: nothing to compare against yet.
    if previous_eff is None:
        new_frequency, new_voltage = _probe(current_frequency, current_voltage, *probe_args)
        if not apply(new_frequency, new_voltage, f"Baseline {round(avg_jth, 2)} J/TH. Probing"):
            _advance(bitaxe_ip, log_callback, apply, eff_state, avg_jth, probe_args)
        return

    improvement = (previous_eff - avg_jth) / previous_eff

    if improvement > deadband:
        # Better. Keep moving the same way.
        new_frequency, new_voltage = _probe(current_frequency, current_voltage, *probe_args)
        if not apply(new_frequency, new_voltage,
                     f"{round(avg_jth, 2)} J/TH ({round(improvement * 100, 1)}% better). Continuing"):
            _advance(bitaxe_ip, log_callback, apply, eff_state, avg_jth, probe_args)
        return

    # No better (worse, or inside the noise deadband).
    if eff_state["phase"] == "freq" and eff_state["steps"] > 1:
        # Refine: back to the best setting, reverse, halve the step size.
        best_freq, best_volt = eff_state["best_setting"]
        eff_state["direction"] *= -1
        eff_state["steps"] = max(1, eff_state["steps"] // 2)
        eff_state["last_eff"] = None  # re-baseline at the finer step size
        if not apply(best_freq, best_volt,
                     f"{round(avg_jth, 2)} J/TH is no better. Refining around best "
                     f"({round(eff_state['best_eff'], 2)} J/TH)", "info"):
            # Already sitting at the best setting, so its measurement still
            # stands as the baseline: probe straight away instead of idling.
            eff_state["last_eff"] = eff_state["best_eff"]
            new_frequency, new_voltage = _probe(best_freq, best_volt, *probe_args)
            if not apply(new_frequency, new_voltage,
                         f"Refining around best ({round(eff_state['best_eff'], 2)} J/TH)", "info"):
                _advance(bitaxe_ip, log_callback, apply, eff_state, avg_jth, probe_args)
        return

    _advance(bitaxe_ip, log_callback, apply, eff_state, avg_jth, probe_args)


def _probe(freq, volt, eff_state, tier_list, tier_freqs,
           min_freq, max_freq, min_volt, max_volt, frequency_step, voltage_step,
           watt_ceiling, avg_power, avg_temp, target_temp):
    """Next candidate setting for the search's current phase and direction."""
    if eff_state["phase"] == "volt":
        # Voltage trim: only ever downward, frequency held, and never further
        # below the paired voltage than max_undervolt allows.
        reference = eff_state.get("trim_ref")
        if reference is None:
            reference = get_tier_voltage_for_freq(freq, tier_list) if tier_list else volt
        floor = max(min_volt, reference - eff_state.get("max_undervolt", 50))
        return freq, max(floor, volt - voltage_step)

    steps = eff_state["steps"]
    if eff_state["direction"] > 0:
        # Never probe upward into a thermal or power limit.
        if avg_power >= watt_ceiling or avg_temp >= target_temp:
            return freq, volt
        return propose_step_up(freq, volt, steps, tier_list, tier_freqs,
                               min_freq, max_freq, min_volt, max_volt,
                               frequency_step, voltage_step)
    return propose_step_down(freq, volt, steps, tier_list, tier_freqs,
                             min_freq, max_freq, min_volt, max_volt,
                             frequency_step, voltage_step)


def _advance(bitaxe_ip, log_callback, apply, eff_state, avg_jth, probe_args):
    """Finish the current phase: move on to the voltage trim, or converge."""
    best_freq, best_volt = eff_state["best_setting"]

    if eff_state["phase"] == "freq":
        eff_state["phase"] = "volt"
        eff_state["steps"] = 1
        eff_state["direction"] = -1
        eff_state["trim_ref"] = best_volt  # trim measures down from here
        eff_state["last_eff"] = None  # re-baseline before trimming voltage
        log_callback(f"{bitaxe_ip} -> Frequency search done at {best_freq} MHz "
                     f"({round(eff_state['best_eff'], 2)} J/TH). Trimming voltage.", "info")
        if not apply(best_freq, best_volt, "Returning to best before voltage trim", "info"):
            # Already at the best setting, so its measurement is still valid as
            # the baseline: drop a voltage step now rather than waiting a window.
            eff_state["last_eff"] = eff_state["best_eff"]
            new_frequency, new_voltage = _probe(best_freq, best_volt, *probe_args)
            apply(new_frequency, new_voltage, "Trimming voltage", "info")
        return

    apply(best_freq, best_volt, f"{round(avg_jth, 2)} J/TH is no better. Settling on best", "info")
    eff_state["converged_at"] = time.time()
    log_callback(f"{bitaxe_ip} -> Efficiency search converged: {best_freq} MHz / {best_volt} mV "
                 f"at {round(eff_state['best_eff'], 2)} J/TH.", "success")


def stop_autotuning(bitaxe_ip=None):
    """Stop one miner's autotuning, or all of them when no IP is given."""
    global running
    with _stop_lock:
        if bitaxe_ip is None:
            running = False
            for event in _stop_events.values():
                event.set()
        elif bitaxe_ip in _stop_events:
            _stop_events[bitaxe_ip].set()

def announce_stopped(threads, log_callback, restarted):
    """Say so once every one of these monitors has finished, without blocking.

    restarted() is checked at the end: with new monitors already running, the
    message would only confuse.
    """
    threads = list(threads)
    if not threads:
        return

    def wait():
        for thread in threads:
            thread.join()
        if not restarted():
            log_callback("The monitor has stopped." if len(threads) == 1
                         else f"All {len(threads)} monitors have stopped.", "success")

    threading.Thread(target=wait, daemon=True).start()
