import ipaddress
import json
import os
import socket
import threading
import time

# MINER_CONFIG lets a container keep the settings in a folder of their own.
CONFIG_FILE = os.environ.get("MINER_CONFIG") or "config.json"
# Set in the Dockerfile. A container has a network and a clock of its own.
IN_DOCKER = bool(os.environ.get("MINER_IN_DOCKER"))
DEFAULT_LOG_DIR = "logs"
MAX_SCAN = 65536

def own_address():
    """This computer's address on the network, or None without a connection."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))     # only picks a route; sends nothing
            return probe.getsockname()[0]
    except OSError:
        return None

def local_range(address=None):
    """(first, last) address of the home network, or None without a connection.

    address: this computer's own address, if the caller knows it better.
    """
    try:
        own = ipaddress.IPv4Address(address or own_address())
    except ValueError:
        return None
    if own.is_loopback or own.is_link_local or own.is_unspecified or not own.is_private:
        return None
    network = ipaddress.IPv4Network(f"{own}/24", strict=False)      # what home routers use
    return str(network[1]), str(network[-2])

def scan_range(start_ip, end_ip):
    """The addresses from start to end. Raises ValueError with a message for the user."""
    try:
        first, last = int(ipaddress.IPv4Address(start_ip)), int(ipaddress.IPv4Address(end_ip))
    except ValueError:
        raise ValueError("Enter both addresses like 192.168.1.1.") from None
    if last < first:
        raise ValueError("The ending IP comes before the starting IP.")
    if last - first >= MAX_SCAN:
        raise ValueError(f"That range is too large. The most is {MAX_SCAN:,} addresses.")
    return [str(ipaddress.IPv4Address(ip)) for ip in range(first, last + 1)]

_last_good_config = None
_save_lock = threading.Lock()


def load_config():
    """Load configuration settings from config.json.

    The tuner reads this every few seconds while the UI writes it, so a read
    can land mid-write. A decode failure must NOT be treated as "the file is
    broken, replace it with defaults" - that would throw away every miner and
    setting. Retry briefly, then fall back to the last good copy we held.
    """
    global _last_good_config

    if not os.path.exists(CONFIG_FILE):
        save_config(get_default_config())

    for attempt in range(3):
        try:
            with open(CONFIG_FILE, "r") as file:
                config = json.load(file)
            if isinstance(config, dict):
                _last_good_config = config
                return config
        except (json.JSONDecodeError, FileNotFoundError, OSError):
            pass
        time.sleep(0.05)          # probably a partial write; let it finish

    if _last_good_config is not None:
        print("config.json unreadable right now; using the last good copy.")
        return json.loads(json.dumps(_last_good_config))

    print("config.json unreadable and no previous copy held; using defaults.")
    return get_default_config()


def save_config(config):
    """Save configuration settings to config.json, atomically.

    Written to a temp file and renamed, so a concurrent reader sees either the
    old file or the new one - never a half-written one.
    """
    global _last_good_config
    os.makedirs(os.path.dirname(os.path.abspath(CONFIG_FILE)), exist_ok=True)
    temp_path = CONFIG_FILE + ".tmp"
    with _save_lock:                        # the window and the web page can save at once
        with open(temp_path, "w") as file:
            json.dump(config, file, indent=4)
            file.flush()
            os.fsync(file.fileno())
        for attempt in range(20):
            try:
                os.replace(temp_path, CONFIG_FILE)     # atomic on Windows and POSIX
                break
            except PermissionError:         # Windows: the file is being read just now
                if attempt == 19:
                    raise
                time.sleep(0.02)
        _last_good_config = config

def log_directory(config):
    """The folder the data logs are in, as set in the config."""
    return config.get("data_log_dir") or DEFAULT_LOG_DIR

def get_default_config():
    return {
        "voltage_step": 10,
        "frequency_step": 5,
        "monitor_interval": 5,
        "temp_tolerance": 2,
        "enforce_safe_pairing": True,
        "auto_start_autotuner": False,
        "theme": "system",      # desktop window: "system", "light" or "dark"
        # Flatline detection restarts a miner, so it wants a wide margin before
        # firing: 10 identical readings rather than 5.
        "flatline_detection_enabled": True,
        "flatline_hashrate_repeat_count": 10,
        # Tuning objective used by miners that don't set their own "tune_mode".
        # "max_hash"   -> hold the miner at its temperature ceiling for peak hashrate
        # "efficiency" -> search for the lowest J/TH (watts per terahash)
        "default_tune_mode": "max_hash",
        # How the tuner measures before deciding (see autotune.py).
        # Timing, measured from a 3h capture of ~115 real setting changes:
        # temp/hashrate took up to ~180-250s (p90) to stop moving, but half of
        # all changes settled almost at once - so this is a ceiling and the
        # tuner ends the wait early once readings go flat.
        "settle_interval": 180,         # max seconds to ignore readings after a change
        "settle_min_interval": 60,      # min wait before the early-exit check applies
        "settle_stable_temp": 1.0,      # °C spread over 4 samples that counts as settled
        "settle_stable_hashrate": 0.015,  # fractional hashrate spread that counts as settled
        "min_samples": 4,               # samples averaged per decision
        "step_down_cooldown": 20,       # min seconds between emergency step-downs
        "power_headroom": 0.97,         # don't climb past this fraction of max_watts
        # 0.95, not 0.90: on boards whose firmware reports no hardware error
        # rate (the NerdQAxe family) this ratio is the ONLY stability guard, and
        # all four measured miners run at 0.987-1.003, so 0.90 was very loose.
        "underperformance_ratio": 0.95, # below this share of expected hashrate = unstable
        # Measured: one Gamma idles at 0.01% errors, the other at 1.0-1.5%, and
        # a 60mV undervolt drove it to 6.1%. 3.0 clears normal operation on the
        # worse chip while still catching an undervolt. Override per-miner
        # (add "max_error_percent" to a miner entry) to tighten it on a good chip.
        "max_error_percent": 3.0,       # firmware-reported hardware error rate ceiling
        "hashrate_source": "hashRate_1m",  # rolling average used for decisions
        "hold_log_interval": 300,       # seconds between "holding" log lines
        # Efficiency-mode search
        "efficiency_probe_steps": 4,        # initial coarse probe, in frequency tiers
        # Measured J/TH noise at a fixed setting is ~0.9-1.1% (p90 1.24%), so a
        # 1% deadband sat right in the noise. 2% is comfortably above it.
        "efficiency_deadband": 0.02,        # J/TH change smaller than this counts as noise
        "efficiency_reprobe_interval": 3600,  # first wait before searching again; doubles up to 8 h
        "max_undervolt_mv": 50,             # how far below the paired voltage the trim may go
        # Raw miner data recorded to logs/miner_log_YYYYMMDD.csv for debugging
        # and benchmarking. Dense while a miner settles after a change, sparse
        # while it holds steady, plus a row for every adjustment or fault.
        "data_log_enabled": True,
        "message_log_enabled": True,    # what the console says, in messages_YYYYMMDD.log
        "data_log_dir": DEFAULT_LOG_DIR,
        "data_log_interval": 30,        # seconds between rows while holding steady
        "data_log_retention_days": 14,  # older daily files are deleted on rotation
        "firmware_check_hours": 6,      # look for newer firmware this often; 0 = never
        "miners": []
    }

def get_miner_defaults(miner_ip):
    """Returns the AutoTuner settings for a given miner's IP address."""
    config = load_config()
    for miner in config["miners"]:
        if miner["ip"] == miner_ip:
            return miner  # Return the miner's settings
    return {}  # Return empty dict if not found

def new_miner(miner_type, ip, nickname="", settings=None):
    """A miner's entry in the config, blank apart from these settings."""
    return {
        "nickname": nickname,
        "type": miner_type,
        "ip": ip,
        "min_freq": "",
        "max_freq": "",
        "start_freq": "",
        "min_volt": "",
        "max_volt": "",
        "start_volt": "",
        "max_temp": "",
        "max_watts": "",
        "max_vr_temp": "",
        "tune_mode": "",  # "" = use default_tune_mode; else "max_hash" or "efficiency"
        "target_hashrate": "",
        **(settings or {})
    }

def add_miner(miner_type, ip, nickname="", settings=None):
    """Adds a miner to the config, blank apart from these settings."""
    config = load_config()

    # Prevent duplicate miner entries
    if any(miner["ip"] == ip for miner in config["miners"]):
        print(f"Error: Miner with IP {ip} already exists.")
        return

    config["miners"].append(new_miner(miner_type, ip, nickname, settings))
    save_config(config)
    print(f"Added new miner: ({miner_type}) at {ip} with nickname '{nickname}'")

def remove_miner(ip):
    """Removes a miner from the config by IP address."""
    config = load_config()
    new_miners = [miner for miner in config["miners"] if miner["ip"] != ip]

    if len(new_miners) == len(config["miners"]):
        print(f"Error: Miner with IP {ip} not found.")
        return

    config["miners"] = new_miners
    save_config(config)
    print(f"Removed miner with IP: {ip}")

def update_miner(ip, new_settings):
    """Updates an existing miner's settings in config.json."""
    config = load_config()
    updated = False

    for miner in config["miners"]:
        if miner["ip"] == ip:
            miner.update(new_settings)
            updated = True
            break

    if updated:
        save_config(config)
        print(f"Updated miner {ip} settings successfully.")
    else:
        print(f"Error: Miner {ip} not found.")

def get_miners():
    """Returns the list of configured miners."""
    return load_config().get("miners", [])
