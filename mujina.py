"""Client for Nano 3S miners running Mujina firmware."""

import requests

BOARD = "nano3s-0"

# App tuning objective -> the firmware's own AutoTune profile.
PROFILES = {"efficiency": "efficient", "max_hash": "max_hash"}

# The chips are split over four clock domains; the app works with their average.
DOMAIN_OFFSETS = (-30, -10, 10, 30)
FREQ_STEP = 10
MIN_FREQ, MAX_FREQ = 130, 550        # average MHz
VOLT_BASE, VOLT_STEP = 3496, 26      # the converter's voltage grid
MIN_VOLT, MAX_VOLT = 3300, 3912
FORBIDDEN_VOLT = 3600                # collapses the core domains; the firmware rejects it
# The highest the firmware aims for by itself. Above 137 W it lowers the voltage.
MAX_WATTS, FULL_SUPPLY = 134, 140    # for a supply rated at least FULL_SUPPLY watts
SMALL_SUPPLY_SHARE = 0.8             # the most to ask of a smaller one

SUPPLY_SHARE = 0.75                  # of its rating, for a blank Max Watts and new miners

# What a newly added Nano 3S starts with, apart from Max Watts. The clock is the
# average of the firmware's Medium mode. It normally reports about 2.4% errors, so
# the general limit of 3% would be too close.
NEW_MINER = {"api": "mujina", "app_autotune": True, "app_fan": True, "auto_restart": True,
             "min_freq": 338, "max_freq": 428, "start_freq": 368,
             "min_volt": 3496, "max_volt": 3756, "start_volt": 3626,
             "max_temp": 80, "max_error_percent": 4, "monitor_interval": 15}


def read_info(session, ip):
    """Current readings under the axeOS field names the rest of the app uses."""
    response = session.get(f"http://{ip}/nano3s-detail", timeout=10)
    response.raise_for_status()
    detail = response.json()
    if not detail.get("ipc_connected"):
        return f"Error fetching system info from {ip}: miner reports its chip controller is offline"

    clocks = detail.get("pll_freq_commanded") or []
    # ghsmm is the theoretical rate for these clocks; ghsspd is the measured one.
    measured = detail.get("ghsspd", 0)
    return {
        "temp": round(detail.get("temp_max", 0), 1),
        "power": detail.get("ina_power_w", 0),
        "hashRate": measured,
        "hashRate_1m": measured,
        "expectedHashrate": detail.get("ghsmm", 0),
        "errorPercentage": detail.get("spd_dh"),
        "frequency": round(sum(clocks) / len(clocks)) if clocks else 0,
        "coreVoltage": detail.get("voltage_mv_commanded", 0),
    }


def chips_offline_uptime(session, ip):
    """Seconds since the miner started, if its web page works but its chip
    controller doesn't. None when the chips are fine or the miner can't be reached.
    """
    try:
        response = session.get(f"http://{ip}/nano3s-detail", timeout=10)
        # 503: the controller hasn't reported anything since the miner started.
        if response.status_code != 503:
            response.raise_for_status()
            if response.json().get("ipc_connected"):
                return None
        response = session.get(f"http://{ip}/api/v0/miner", timeout=10)
        response.raise_for_status()
        return response.json().get("uptime_secs")
    except (requests.exceptions.RequestException, ValueError):
        return None


def read_version(session, ip):
    """Installed firmware version, which the regular readings don't include."""
    response = session.get(f"http://{ip}/api/v0/system", timeout=10)
    response.raise_for_status()
    return (response.json().get("firmware") or {}).get("version")


def read_model(session, ip):
    """(model, chip), for example ("Avalon Nano 3S", "A3197S")."""
    response = session.get(f"http://{ip}/api/v0/system", timeout=10)
    response.raise_for_status()
    return _model(response.json())


def identify(ip, timeout=3):
    """The type of a Nano 3S running Mujina, or None if that isn't what is there."""
    try:
        response = requests.get(f"http://{ip}/api/v0/system", timeout=timeout)
        response.raise_for_status()
        system = response.json()
        if not any(board.get("name") == BOARD for board in system.get("boards") or []):
            return None              # Mujina runs on other boards too
        model, chip = _model(system)
    except (requests.exceptions.RequestException, ValueError, AttributeError, TypeError,
            LookupError):
        return None
    model = model or "Avalon Nano 3S"
    return f"{model} ({chip})" if chip else model


def _model(system):
    board = ((system.get("boards") or [{}])[0].get("model")) or ""
    name, _, chips = board.partition(" (")       # "Avalon Nano3s (A3197S x12)"
    model = (system.get("device") or {}).get("model") or name or None
    return model, chips.rstrip(")").split(" ")[0] or None


def get_profile(session, ip):
    """Active AutoTune profile, or None when AutoTune is off."""
    response = session.get(f"http://{ip}/api/v0/boards/{BOARD}/auto-tune", timeout=10)
    response.raise_for_status()
    status = response.json()
    return status.get("profile") if status.get("enabled") else None


def set_profile(session, ip, profile):
    """Switch AutoTune to a profile, or off with None."""
    response = session.patch(f"http://{ip}/api/v0/boards/{BOARD}/auto-tune",
                             json={"profile": profile}, timeout=10)
    response.raise_for_status()


def next_volt(volt, direction):
    """Next grid voltage above (+1) or below (-1), never the forbidden one."""
    offset = volt - VOLT_BASE
    index = offset // VOLT_STEP + 1 if direction > 0 else -(-offset // VOLT_STEP) - 1
    result = VOLT_BASE + index * VOLT_STEP
    return result + direction * VOLT_STEP if result == FORBIDDEN_VOLT else result


def set_tuning(session, ip, freq=None, volt=None):
    """Set the average clock (MHz) and/or core voltage (mV), live."""
    body = {}
    if freq is not None:
        if not MIN_FREQ <= freq <= MAX_FREQ:
            raise ValueError(f"{freq} MHz is outside {MIN_FREQ}-{MAX_FREQ} MHz")
        body["pll_freq_mhz"] = [int(freq + offset) for offset in DOMAIN_OFFSETS]
    if volt is not None:
        if not MIN_VOLT <= volt <= MAX_VOLT or volt == FORBIDDEN_VOLT:
            raise ValueError(f"{volt} mV is not an allowed voltage")
        body["voltage_mv"] = int(volt)
    response = session.patch(f"http://{ip}/api/v0/boards/{BOARD}/tuning", json=body, timeout=10)
    response.raise_for_status()


def power_target_off(session, ip):
    """Stop the firmware moving the voltage by itself to hit a wattage."""
    response = session.patch(f"http://{ip}/api/v0/boards/{BOARD}/power-target",
                             json={"target_w": None}, timeout=10)
    response.raise_for_status()


def read_fan_curve(session, ip):
    """Saved fan curve as [(outlet °C, duty %), ...], coolest point first."""
    response = session.get(f"http://{ip}/api/v0/boards/{BOARD}/fan-curve", timeout=10)
    response.raise_for_status()
    return [(point["temp_c"], point["duty_pct"]) for point in response.json()["points"]]


def set_fan_curve(session, ip, curve):
    """Replace the fan curve. Applied within ~1s, and kept over a reboot."""
    points = [{"temp_c": temp, "duty_pct": duty} for temp, duty in curve]
    response = session.patch(f"http://{ip}/api/v0/boards/{BOARD}/fan-curve",
                             json={"points": points}, timeout=10)
    response.raise_for_status()


def read_fan(session, ip):
    """(fan duty %, outlet °C); either is None if the miner can't tell.

    This is the outlet reading the dashboard shows. The miner's own fan loop
    uses another one, which is stuck at 50.0°C.
    """
    response = session.get(f"http://{ip}/api/v0/miner", timeout=10)
    response.raise_for_status()
    board = response.json()["boards"][0]
    outlet = next((sensor.get("temperature_c") for sensor in board["temperatures"]
                   if sensor["name"] == "outlet"), None)
    return board["fans"][0].get("percent"), outlet


def fan_auto(session, ip):
    """Leave manual fan mode, in which the curve is ignored."""
    response = session.patch(f"http://{ip}/api/v0/boards/{BOARD}/fan",
                             json={"mode": "auto"}, timeout=10)
    response.raise_for_status()


def read_psu(session, ip):
    """(rated watts of the supply, most watts to ask of it), or None if the miner can't tell.

    A Power Profile chosen on the miner's dashboard limits both.
    """
    response = session.get(f"http://{ip}/api/v0/boards/{BOARD}/psu", timeout=10)
    response.raise_for_status()
    status = response.json()
    detected = status.get("detected_ceiling_w")
    if not isinstance(detected, (int, float)) or detected <= 0:
        return None
    highest = (MAX_WATTS if detected >= FULL_SUPPLY
               else round(detected * SMALL_SUPPLY_SHARE, 1))
    profile = status.get("override_max_w")
    if isinstance(profile, (int, float)) and profile > 0:
        return min(detected, profile), min(highest, profile)
    return detected, highest


def starting_values(ip):
    """Settings for a new miner. Max Watts is left out if it can't tell its supply."""
    try:
        psu = read_psu(requests, ip)
    except (requests.exceptions.RequestException, ValueError, AttributeError):
        psu = None
    return {**NEW_MINER, **({"max_watts": int(min(psu[0] * SUPPLY_SHARE, psu[1]))} if psu else {})}


def reboot(session, ip):
    response = session.post(f"http://{ip}/api/v0/reboot", timeout=10)
    response.raise_for_status()
