"""Finds miners on the network and works out what a new one starts with."""
import re
import threading
from collections import Counter, namedtuple
from concurrent.futures import ThreadPoolExecutor

import requests

import mujina
from config import get_default_config, load_config, new_miner, save_config, scan_range

SCAN_AT_ONCE = 32            # addresses asked at the same time
TIMEOUT = 2, 5               # seconds to connect, and to answer after that

# What the tuner needs to know about a miner, apart from a Nano 3S.
LIMITS = ("min_freq", "max_freq", "start_freq", "min_volt", "max_volt", "start_volt",
          "max_temp", "max_watts", "max_vr_temp")
START_TEMP, START_VR_TEMP = 65, 70
# A Bitaxe that runs on 5 V reports up to 40 W, but some are sold with a 25 W supply.
START_WATTS_5V = 22

# What a miner starts with if its firmware is too old to report it: lowest, highest and
# stock clock and voltage, and watts. From device_config.h of ESP-Miner (Bitaxe), and
# the boards of ESP-Miner-NerdQAxePlus (the weaker of its two
# NerdOCTAXE-gamma).
STOCK = {
    "Max": (400, 600, 425, 1100, 1500, 1400, START_WATTS_5V),
    "Ultra": (400, 575, 485, 1100, 1300, 1200, START_WATTS_5V),
    "Hex": (400, 575, 485, 1100, 1300, 1200, 90),
    "Supra": (400, 575, 490, 1100, 1300, 1166, START_WATTS_5V),
    "SupraHex": (400, 575, 490, 1100, 1300, 1166, 120),
    "Gamma": (400, 690, 525, 1000, 1250, 1150, START_WATTS_5V),
    "GammaTurbo": (400, 690, 525, 1000, 1250, 1150, 60),
    "NerdAxe": (400, 575, 485, 1100, 1300, 1200, 15),
    "NerdAxeGamma": (500, 575, 515, 1120, 1200, 1150, START_WATTS_5V),
    "NerdQAxe+": (400, 575, 490, 1100, 1350, 1250, 70),
    "NerdQAxe++": (500, 600, 600, 1120, 1200, 1150, 100),
    "NerdQAxe++ Rev 7": (500, 1000, 600, 1120, 1300, 1200, 120),
    "NerdOCTAXE+": (400, 575, 490, 1100, 1350, 1250, 130),
    "NerdOCTAXE-\u03b3": (500, 600, 600, 1120, 1200, 1150, 250),
}
# Older Bitaxe firmware gives the number of its board, but not the model.
BOARDS = {"2.2": "Max", "102": "Max", "0.11": "Ultra", "20": "Ultra", "30": "Hex",
          "40": "Supra", "60": "Gamma", "70": "SupraHex", "80": "GammaTurbo"}

# The names miners have until their owner changes them.
FACTORY_NAME = re.compile(r"(bitaxe|nerd[a-z]*|espressif)\+*", re.IGNORECASE)
MAX_NAME = 32

# settings: for its entry in the config. name: its own name on the network, or "".
Found = namedtuple("Found", "type settings name")


def _nerdqaxe_name(info):
    """The model name of a NerdQAxe++, with "Rev 7" where that's what it is.

    A NerdQAxe++ doesn't report its revision, but its firmware only uses these
    power limits after finding the regulator that came with revision 7. An
    early firmware for that board named the regulator instead.
    """
    model = info["deviceModel"]
    if "TPS546" in model or (info.get("maxPower") == 120 and info.get("maxCurrentA") == 10):
        return "NerdQAxe++ Rev 7"
    return model


def type_name(info, asic):
    """For example "Gamma 602 (BM1370)", or None if the miner doesn't say.

    info and asic: its answers to /api/system/info and /api/system/asic.
    """
    model, chip = info.get("deviceModel"), info.get("ASICModel")
    if not model:                    # a Bitaxe only gives its name here
        model = asic.get("deviceModel")
    elif model.startswith("NerdQAxe++"):
        model = _nerdqaxe_name(info)
    board = str(info.get("boardVersion") or "")
    if model and board and board not in model:
        model = f"{model} {board}"
    if not model:
        return None
    return f"{model} ({chip})" if chip and chip not in model else model


def _positive(value):
    return value if isinstance(value, (int, float)) and value > 0 else None


def _span(asic, options, default):
    """(lowest, highest, stock) of what a miner's dashboard offers; "" if it doesn't say."""
    offered, stock = asic.get(options), _positive(asic.get(default))
    values = [value for value in offered if _positive(value)] if isinstance(offered, list) else []
    if not values:
        return "", "", stock or ""
    if stock:
        values.append(stock)
    return min(values), max(values), stock or ""


def _stock(info, asic):
    """This model's entry in STOCK, or blanks if it isn't in there."""
    model = str(info.get("deviceModel") or asic.get("deviceModel") or "")
    if str(info.get("deviceModel")).startswith("NerdQAxe++"):
        model = _nerdqaxe_name(info)
    board = str(info.get("boardVersion") or "")
    if not model:
        # "601" by its series, "60"; the oldest ones have a dot.
        series = board[:2] if re.fullmatch(r"\d{3}", board) else ""
        model = BOARDS.get(board) or BOARDS.get(series, "")
    return STOCK.get(model.replace(" ", "")) or STOCK.get(model) or ("",) * 7


def _fill(reported, stock):
    """(lowest, highest, stock), with what the miner didn't report from its model's entry."""
    low, high, usual = (own or known for own, known in zip(reported, stock))
    if "" in (low, high, usual):
        return low, high, usual
    if reported[2]:                     # its own stock value counts, even outside the range
        return min(low, usual), max(high, usual), usual
    return low, high, min(max(usual, low), high)


def starting_values(info, asic):
    """Careful limits for a new miner: stock, and the range of its own dashboard."""
    stock = _stock(info, asic)
    watts = _positive(info.get("maxPower")) or stock[6]
    if info.get("nominalVoltage") == 5:
        watts = min(watts or START_WATTS_5V, START_WATTS_5V)
    values = (*_fill(_span(asic, "frequencyOptions", "defaultFrequency"), stock[:3]),
              *_fill(_span(asic, "voltageOptions", "defaultVoltage"), stock[3:6]),
              START_TEMP, watts, START_VR_TEMP)
    return dict(zip(LIMITS, values))


def _tuner_page():
    """The Tuner page's values that a miner can have for itself."""
    config, usual, values = load_config(), get_default_config(), {}
    for key in ("max_error_percent", "monitor_interval"):
        value = _positive(config.get(key)) or usual[key]
        values[key] = int(value) if value == int(value) else value
    return values


def _get(ip, path):
    response = requests.get(f"http://{ip}{path}", timeout=TIMEOUT)
    response.raise_for_status()
    answer = response.json()
    if not isinstance(answer, dict):
        raise ValueError(f"unexpected answer from {ip}{path}")
    return answer


def _own_name(info):
    name = info.get("hostname")
    name = " ".join(name.split())[:MAX_NAME] if isinstance(name, str) else ""
    return "" if FACTORY_NAME.fullmatch(name) else name


def recognize(ip):
    """What the miner at this address is, as Found, or None if there isn't one.

    Its settings are {} if it stopped answering halfway. They can be read later.
    """
    try:
        info = _get(ip, "/api/system/info")
    except requests.exceptions.ConnectionError:
        return None                         # nothing there
    except (requests.exceptions.RequestException, ValueError):
        info = {}                           # a web page, but not a Bitaxe's answer
    if not any(key in info for key in ("ASICModel", "deviceModel", "hashRate")):
        model = mujina.identify(ip)
        return Found(model, mujina.starting_values(ip), "") if model else None

    settled = True
    try:
        asic = _get(ip, "/api/system/asic")
    except requests.exceptions.HTTPError as error:
        asic = {}
        settled = error.response is not None and error.response.status_code == 404   # old firmware
    except (requests.exceptions.RequestException, ValueError):
        asic, settled = {}, False
    try:
        model = type_name(info, asic)
    except (AttributeError, TypeError):
        model = None
    return Found(model or str(info.get("ASICModel") or "Unknown"),
                 {**starting_values(info, asic), **_tuner_page()} if settled else {},
                 _own_name(info))


def is_blank(miner):
    """Whether none of a miner's limits have been filled in yet."""
    return all(miner.get(key) in (None, "") for key in LIMITS)


def advice(settings):
    """What to tell the user about the settings a new miner got."""
    if is_blank(settings):
        return "Its limits are filled in once it answers."
    if settings.get("api") or not any(settings[key] == "" for key in LIMITS):
        return "Its limits are filled in. Check them on the Miners page before you enable it."
    return ("It didn't report all of its limits. Fill in the rest on the Miners page before you "
            "enable it.")


def find_miners(start_ip, end_ip, progress=None):
    """Entries for the miners between two addresses that aren't in the list yet.

    progress(checked, total, found) is called after each address, from any thread.
    Raises ValueError with a message for the user if the addresses are wrong.
    """
    addresses = scan_range(start_ip, end_ip)
    listed = load_config()["miners"]
    known = {miner["ip"] for miner in listed}
    addresses = [ip for ip in addresses if ip not in known]
    counting, checked, seen = threading.Lock(), 0, 0

    def check(ip):
        nonlocal checked, seen
        miner = recognize(ip)
        with counting:
            checked += 1
            seen += miner is not None
            if progress:
                progress(checked, len(addresses), seen)
        return miner

    with ThreadPoolExecutor(SCAN_AT_ONCE) as pool:
        found = [(ip, miner) for ip, miner in zip(addresses, pool.map(check, addresses))
                 if miner]
    names = Counter(miner.name.lower() for _, miner in found)
    names.update((miner.get("nickname") or "").lower() for miner in listed)
    return [new_miner(miner.type, ip,
                      miner.name if miner.name and names[miner.name.lower()] == 1
                      else f"Miner-{ip}", miner.settings)
            for ip, miner in found]


def add_miners(found):
    """Put these entries in the list, and return the ones that weren't in it yet."""
    config = load_config()          # loaded only now, so that nothing saved meanwhile is undone
    known = {miner["ip"] for miner in config["miners"]}
    added = [miner for miner in found if miner["ip"] not in known]
    if added:
        config["miners"].extend(added)
        save_config(config)
    return added
