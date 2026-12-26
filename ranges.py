"""The lowest and highest value suggested for each miner's AutoTuner settings.

A NerdQAxe reports its own clock and voltage limits. A Bitaxe hardly has any:
its firmware takes almost any number, so its clock and voltage are the limits of
a public tool. The highest temperatures and error rate are what public guides
and tools advise.

The heat map's built-in temperatures come from where a miner switches itself off.
"""
import re
from collections import namedtuple

import requests

import mujina
from autotune import _session_for, get_cached_info

# None on either side means no limit there; never: one value in between that isn't allowed.
Range = namedtuple("Range", "low high never", defaults=(None, None, None))
NOT_USED = Range(low="none")            # this miner doesn't have the setting

# (key, column title, the boxes in the settings window it applies to)
SETTINGS = (("freq", "Freq (MHz)", ("min_freq", "max_freq", "start_freq")),
            ("volt", "Volt (mV)", ("min_volt", "max_volt", "start_volt")),
            ("temp", "Max Temp (\u00b0C)", ("max_temp",)),
            ("watts", "Max Watts", ("max_watts",)),
            ("vr_temp", "Max VR Temp (\u00b0C)", ("max_vr_temp",)),
            ("errors", "Max Err %", ("max_error_percent",)),
            ("poll", "Poll Sec", ("monitor_interval",)))

GAMMA = re.compile(r"\bGamma 60\d\b")
# A Gamma accepts any clock and voltage. These are the limits of the public
# Bitaxe-Hashrate-Benchmark tool (mrv777).
GAMMA_FREQ = Range(400, 1200)
GAMMA_VOLT = Range(1000, 1400)
# The highest advised: D-Central's overclocking guides (chip, and the NerdQAxe++'s VR),
# and Bitaxe-Hashrate-Benchmark (the Gamma's VR and watts).
GAMMA_TEMP, GAMMA_VR_TEMP, GAMMA_WATTS = 70, 86, 40
NERDQAXE_TEMP, NERDQAXE_VR_TEMP = 70, 75
DEFAULT_MAX_ERRORS = 3.0    # the tuner's, when neither the miner nor the Tuner page has one
MAX_ERRORS = 10             # Solo Satoshi's Bitaxe guide: lower the clock above this

GAMMA_SHUT_OFF = 75, 105    # (chip, VR)
GAMMA_VR_RED = 80           # 105 is too hot to aim for; this is about 75% of it
RED_BELOW_MAX = 5           # the heat map is red this many degrees below a miner's maximum
CHIP_RED_AT_MAX = ("Gamma 602", "NerdQAxe++ Rev 7")     # these normally run close to it
NERDQAXE_WATTS = 140        # the most a Rev 7 was tested at; what they report isn't enforced
MUJINA_TEMP = 90            # the limit of the firmware's hottest built-in mode

# J/TH that turns red: the most in Solo Satoshi's Gamma overclocking test, D-Central's
# figure for a NerdQAxe++ pushed to the extreme, and the Nano 3S's 140 W at 6 TH/s.
GAMMA_JTH, NERDQAXE_JTH, MUJINA_JTH = 20, 22, 23.3

_last = {}                  # ip -> (miner type, the ranges it last gave)
_info = {}                  # ip -> (miner type, the reading its ranges came from)


def is_gamma(miner):
    return bool(GAMMA.search(miner.get("type") or ""))


def is_rev7(miner):
    return (miner.get("type") or "").startswith("NerdQAxe++ Rev 7")


def is_nerdqaxe(miner):
    return (miner.get("type") or "").startswith("NerdQAxe++")


def _positive(value):
    """A usable limit, or None; the firmware uses 0 for "no limit"."""
    return value if isinstance(value, (int, float)) and value > 0 else None


def max_temps(miner, info):
    """The (chip, VR) temperatures at which a miner switches itself off; None if not known.

    info is a regular reading of the miner, or None.
    """
    if miner.get("api") == "mujina":
        return MUJINA_TEMP, None
    if is_gamma(miner):
        return GAMMA_SHUT_OFF
    if not isinstance(info, dict):
        return None, None
    fans = info.get("fans")     # on a NerdQAxe the second fan guards the VR
    second = fans[1] if isinstance(fans, list) and len(fans) > 1 else None
    return (_positive(info.get("overheat_temp")),
            _positive(second.get("overheatTemp")) if isinstance(second, dict) else None)


def _span(miner, key):
    """The Range of a miner's clock ("freq") or voltage ("volt"); empty if not known."""
    return (last(miner) or fixed(miner)).get(key) or Range()


def blue_values(miner, chosen):
    """Where the heat map's blue starts: {"freq", "volt"}. chosen: as for red_values."""
    own = chosen.get(miner.get("type") or "")
    own = own if isinstance(own, dict) else {}
    return {key: _positive(own.get(key)) or _span(miner, key).low or 0
            for key in ("freq", "volt")}


def must_ask(miner):
    """Whether only the miner itself can tell its clock and voltage, and hasn't yet."""
    return last(miner) is None and "freq" not in fixed(miner)


def _built_in_red(miner, info, max_errors):
    chip, vr = max_temps(miner, info)
    if chip and not (miner.get("type") or "").startswith(CHIP_RED_AT_MAX):
        chip -= RED_BELOW_MAX
    if miner.get("api") == "mujina":
        watts, jth = mujina.MAX_WATTS, MUJINA_JTH
    elif is_gamma(miner):
        watts, jth = GAMMA_WATTS, GAMMA_JTH
    elif is_nerdqaxe(miner):
        watts, jth = NERDQAXE_WATTS, NERDQAXE_JTH
    else:
        watts, jth = _positive(info.get("maxPower")) if isinstance(info, dict) else None, None
    vr = GAMMA_VR_RED if is_gamma(miner) else vr and vr - RED_BELOW_MAX
    return {"chip": chip, "vr": vr, "watts": watts, "jth": jth,
            "freq": _span(miner, "freq").high, "volt": _span(miner, "volt").high,
            "errors": _positive(miner.get("max_error_percent")) or max_errors}


def red_values(miner, info, chosen, max_errors=DEFAULT_MAX_ERRORS):
    """Where the heat map turns red: {"chip", "vr", "watts", "jth", "freq", "volt", "errors"}.

    None for what isn't known. info is a regular reading of the miner, or None.
    chosen: the user's own values, as heatmap.load() gives them. max_errors: the Tuner
    page's Max Hardware Error, for miners without their own.
    """
    red = _built_in_red(miner, info, max_errors)
    own = chosen.get(miner.get("type") or "")
    if isinstance(own, dict):
        red = {key: _positive(own.get(key)) or value for key, value in red.items()}
    return red


def built_in_text(miner, max_errors=DEFAULT_MAX_ERRORS):
    """The built-in red values in words, for the settings window."""
    kind, info = _info.get(miner["ip"], (None, None))
    red = _built_in_red(miner, info if kind == miner.get("type") else None, max_errors)

    def words(*units):
        return [f"{red[key]:g} {unit}" for key, unit in units if red[key]]

    first = words(("chip", "chip"), ("vr", "VR"), ("watts", "W"), ("jth", "J/TH"))
    second = [f"{text(_span(miner, key)._replace(never=None))} {unit}"
              for key, unit in (("freq", "MHz"), ("volt", "mV")) if red[key]]
    second.append(f"{red['errors']:g}% errors")
    if not red["chip"]:
        first.insert(0, "temperatures not read yet")
    if must_ask(miner):
        second.insert(0, "clock and voltage not read yet")
    return ", ".join(first) + "\n" + ", ".join(second)


def fixed(miner):
    """The ranges that are known without asking the miner."""
    if miner.get("api") == "mujina":
        return {"freq": Range(mujina.MIN_FREQ, mujina.MAX_FREQ),
                "volt": Range(mujina.MIN_VOLT, mujina.MAX_VOLT, mujina.FORBIDDEN_VOLT),
                "temp": Range(high=MUJINA_TEMP), "vr_temp": NOT_USED,
                "errors": Range(0, MAX_ERRORS), "poll": Range(low=5)}
    found = {"errors": Range(0, MAX_ERRORS), "poll": Range(low=1)}
    if is_gamma(miner):
        found.update(freq=GAMMA_FREQ, volt=GAMMA_VOLT, temp=Range(high=GAMMA_TEMP),
                     vr_temp=Range(high=GAMMA_VR_TEMP), watts=Range(high=GAMMA_WATTS))
    elif is_nerdqaxe(miner):
        found.update(temp=Range(high=NERDQAXE_TEMP), vr_temp=Range(high=NERDQAXE_VR_TEMP),
                     watts=Range(high=NERDQAXE_WATTS))
    return found


def _lowest_offered(asic):
    """The lowest clock in the list a miner's dashboard offers, or None."""
    offered = asic.get("frequencyOptions")
    return min(filter(_positive, offered), default=None) if isinstance(offered, list) else None


def _get(ip, path):
    response = _session_for(ip).get(f"http://{ip}{path}", timeout=5)
    response.raise_for_status()
    answer = response.json()
    if not isinstance(answer, dict):
        raise ValueError(f"unexpected answer from {ip}{path}")
    return answer


def read(miner):
    """Ask a miner for its ranges. Returns {setting key: Range}, without unknown ones.

    Falls back to its previous answer, and returns None if there isn't one.
    """
    ip, found = miner["ip"], fixed(miner)
    try:
        if miner.get("api") == "mujina":
            supply = mujina.read_psu(_session_for(ip), ip)
            if supply:
                found["watts"] = Range(high=supply[1])
        else:
            info = get_cached_info(ip, max_age=300) or _get(ip, "/api/system/info")
            if _positive(info.get("maxPower")):
                found["watts"] = Range(_positive(info.get("minPower")),
                                       NERDQAXE_WATTS if is_nerdqaxe(miner)
                                       else info["maxPower"])
            _info[ip] = miner.get("type"), info
            for key, limit in zip(("temp", "vr_temp"), max_temps(miner, info)):
                if limit:           # nothing above it is ever reached
                    advised = found.get(key, Range()).high
                    found[key] = Range(high=min(limit, advised or limit))
            if not is_gamma(miner):
                asic = _get(ip, "/api/system/asic")
                if "absMaxFrequency" in asic:
                    found["freq"] = Range(_lowest_offered(asic),
                                          _positive(asic["absMaxFrequency"]))
                if "absMaxVoltage" in asic:
                    found["volt"] = Range(_positive(asic.get("absMinVoltage")),
                                          _positive(asic["absMaxVoltage"]))
    except (requests.exceptions.RequestException, ValueError, LookupError, TypeError,
            AttributeError):
        return last(miner)
    _last[ip] = (miner.get("type"), found)
    return found


def last(miner):
    """What the miner answered before, or None."""
    kind, found = _last.get(miner.get("ip"), (None, None))
    return found if found and kind == miner.get("type") else None


def text(limits, key=None):
    """A Range in words, for the table. For Max Watts that is only the highest value."""
    if limits is None:
        return "not known"
    if limits == NOT_USED:
        return "none"
    low, high, never = (value if value is None else f"{value:g}" for value in limits)
    if low is None or key == "watts":
        words = high or "no limit"
    else:
        words = f"{low} or more" if high is None else f"{low} \u2013 {high}"
    return f"{words}, not {never}" if never else words


def outside(limits, entered):
    """Whether what was typed in a box is a number the miner doesn't accept."""
    try:
        value = float(entered)
    except ValueError:
        return False            # blank uses a default
    if limits is None or limits == NOT_USED:
        return False
    return ((limits.low is not None and value < limits.low)
            or (limits.high is not None and value > limits.high) or value == limits.never)


def rows(miners, found, unread):
    """[(label, ranges, what to say for missing ones), ...]: one row per miner type.

    unread: ip -> text for the miners that haven't answered. Miners of one type
    share a row unless their ranges differ or one of them hasn't answered.
    """
    groups = []
    for miner in miners:
        ip, kind = miner["ip"], miner.get("type") or "Unknown type"
        name, missing = miner.get("nickname") or ip, unread.get(ip)
        same = [group for group in groups if group[:3] == [kind, found[ip], None]]
        if same and not missing:
            same[0][3].append(name)
        else:
            groups.append([kind, found[ip], missing, [name]])
    kinds = [group[0] for group in groups]
    return [(f"{kind}: {', '.join(names)}" if kinds.count(kind) > 1 else kind, limits, missing)
            for kind, limits, missing, names in groups]
