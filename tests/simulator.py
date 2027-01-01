"""Made-up miners in a simulated clock, to try the tuner without any hardware.

The BM1370 and Nano 3S models follow readings logged from real miners: power, errors
and temperatures at each clock and voltage. The other chips are rough guesses around
their stock settings, as there was no such miner to measure.

The tuner talks to them through the same requests as to a real miner, so everything
from reading the answer to sending a setting is included.
"""
import importlib
import json
import math
import os
import random
import sys

import requests

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Model:
    """What a miner does at a clock (MHz) and voltage (V).

    power: a + b*f*V^2 + c*V^2.  errors: a list of (error % at the reference point,
    MHz, mV, mV that multiply it by e), whose slope is the mV that a higher clock needs.
    """
    def __init__(self, cores, power, errors, slope, chip, vr, tau=70, errors_included=True,
                 reports_errors=True, nerd=False, volts_in=5200, sag=0.0, info=None, asic=None):
        self.cores, self.power_fit, self.error_fit, self.slope = cores, power, errors, slope
        self.chip, self.vr, self.tau = chip, vr, tau
        self.errors_included, self.reports_errors, self.nerd = errors_included, reports_errors, nerd
        self.volts_in, self.sag = volts_in, sag
        self.info, self.asic = info or {}, asic or {}

    def power(self, freq, volt):
        a, b, c = self.power_fit
        square = (volt / 1000) ** 2
        return a + b * freq * square + c * square

    def errors(self, freq, volt):
        """Percent. A higher clock needs more voltage, and ever more of it far above stock."""
        total = 0
        for percent, at_freq, at_volt, scale in self.error_fit:
            needed = at_volt + self.slope * (freq - at_freq) + 0.0006 * max(0, freq - 760) ** 2
            total += percent * math.exp(min(6, (needed - volt) / scale))
        return min(total, 60)

    def hashing(self, freq, volt):
        """(all, good) GH/s."""
        errors = self.errors(freq, volt) / 100
        lost = max(0, errors - 0.03) * 0.5         # badly underfed cores drop out as well
        every = freq * self.cores / 1000 * (1 - lost)
        return every, every * (1 - errors)


def bm1370(model, board, **changes):
    options = dict(info={"boardVersion": board, "ASICModel": "BM1370", "smallCoreCount": 2040,
                         "nominalVoltage": 5, "maxPower": 40},
                   asic={"deviceModel": model, "asicCount": 1})
    return {**options, **changes}


MODELS = {
    # Two Gammas that differ a lot: one needs little voltage, the other has a hot regulator.
    "Gamma 602": Model(2040, (-6.3, 0.0229, 7.05), [(0.8, 625, 1070, 60), (2.6, 625, 1040, 8)],
                       0.41, (28.2, 1.38), (16.6, 2.0), **bm1370("Gamma", "602")),
    "Gamma 601": Model(2040, (-13.1, 0.0206, 12.04), [(2.2, 625, 1120, 27)],
                       0.41, (40.5, 0.86), (32.8, 1.67), **bm1370("Gamma", "601")),
    "NerdQAxe++": Model(8160, (-61.3, 0.0848, 68.1), [(0.76, 600, 1100, 15.7)],
                        0.3, (34.3, 0.233), (6.3, 0.5), errors_included=False, nerd=True,
                        volts_in=12100,
                        info={"deviceModel": "NerdQAxe++", "ASICModel": "BM1370", "asicCount": 4,
                              "smallCoreCount": 2040, "maxPower": 100}),
    "NerdQAxe++ Rev 7": Model(8160, (-35.7, 0.0512, 57.3), [(1.38, 700, 1160, 20)],
                              0.15, (26, 0.45), (29, 0.3), errors_included=False, nerd=True,
                              volts_in=12000,
                              info={"deviceModel": "NerdQAxe++", "ASICModel": "BM1370",
                                    "asicCount": 4, "smallCoreCount": 2040, "maxPower": 120,
                                    "maxCurrentA": 10}),
}


def _other(name, chip, cores, count, stock, watts, needs=1.2, nerd=False):
    """A chip that wasn't measured: clean at its stock setting, failing about 70 mV below it."""
    freq, volt = stock
    square = (volt / 1000) ** 2
    info = {"ASICModel": chip, "smallCoreCount": cores, "asicCount": count, "maxPower": watts * 2}
    if nerd or count > 1:
        info["deviceModel"] = name
    return Model(cores * count, (0.1 * watts, 0.8 * watts / freq / square, 0.1 * watts / square),
                 [(3.0, freq, volt - 70, 25)], needs, (25, 28 / watts), (25, 32 / watts),
                 nerd=nerd, errors_included=not nerd, volts_in=5150 if count == 1 else 12000,
                 info=info, asic={"deviceModel": name, "asicCount": count})


MODELS.update({
    "Max": _other("Max", "BM1397", 672, 1, (425, 1400), 13),
    "Ultra": _other("Ultra", "BM1366", 894, 1, (485, 1200), 12),
    "Hex": _other("Hex", "BM1366", 894, 6, (485, 1200), 62),
    "Supra": _other("Supra", "BM1368", 1276, 1, (490, 1166), 14),
    "SupraHex": _other("SupraHex", "BM1368", 1276, 6, (490, 1166), 80),
    "Gamma": _other("Gamma", "BM1370", 2040, 1, (525, 1150), 17, 0.4),
    "GammaTurbo": _other("GammaTurbo", "BM1370", 2040, 2, (525, 1150), 36, 0.4),
    "NerdAxe": _other("NerdAxe", "BM1366", 894, 1, (485, 1200), 10, nerd=True),
    "NerdAxeGamma": _other("NerdAxeGamma", "BM1370", 2040, 1, (515, 1150), 17, 0.4, nerd=True),
    "NerdQAxe+": _other("NerdQAxe+", "BM1368", 1276, 4, (490, 1250), 55, nerd=True),
    "NerdOCTAXE+": _other("NerdOCTAXE+", "BM1368", 1276, 8, (490, 1250), 105, nerd=True),
    "NerdOCTAXE-\u03b3": _other("NerdOCTAXE-\u03b3", "BM1370", 2040, 8, (600, 1150), 160, 0.4,
                               nerd=True),
})


class Answer:
    def __init__(self, body=None, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}", response=self)


class Miner:
    """One made-up miner: what it answers, and a record of what it did."""
    FAN = {"autofanspeed": 0, "fanspeed": 100}

    def __init__(self, model, clock, freq, volt, seed=1, room=0.0, offline=(), signal=None,
                 started=None):
        self.model, self.clock, self.freq, self.volt = model, clock, freq, volt
        self.random, self.room, self.offline = random.Random(seed), room, offline
        self.seed = seed
        # signal: dBm. started: a function that says when it was last switched on.
        self.signal, self.started = signal, started
        self.at, self.errors, self.history = clock.now, 0.0, []
        power = model.power(freq, volt)
        self.temp, self.vr = (base + self.ambient() + per_watt * power for base, per_watt in (model.chip, model.vr))
        self.changes, self.restarts, self.log = 0, 0, []

    def ambient(self):
        """The room is up to 1.5 degrees warmer or cooler over the day, plus self.room."""
        room = self.room(self.clock.now) if callable(self.room) else self.room
        return room + 1.5 * math.sin(self.clock.now / 86400 * 2 * math.pi)

    def advance(self):
        while self.at < self.clock.now:
            step = min(5.0, self.clock.now - self.at)
            self.at += step
            model, warm = self.model, self.ambient()
            power = model.power(self.freq, self.volt)
            for name, (base, per_watt) in (("temp", model.chip), ("vr", model.vr)):
                now = getattr(self, name)
                aim = base + warm + per_watt * power
                setattr(self, name, now + (aim - now) * (1 - math.exp(-step / model.tau)))
            every, good = model.hashing(self.freq, self.volt)
            self.errors += (every - good) * 1e9 * step / 2 ** 32
            self.history.append((self.at, step, every, good, power, self.temp, self.vr,
                                 self.freq, self.volt))

    def averages(self, seconds):
        rows = self.history[-max(1, int(seconds / 5)):]
        weight = sum(row[1] for row in rows) or 1
        return [sum(row[i] * row[1] for row in rows) / weight for i in (2, 3, 4)]

    def unreachable(self):
        """offline: (start, end) of each outage, or a function of this miner."""
        if callable(self.offline):
            return self.offline(self)
        return any(start <= self.clock.now < end for start, end in self.offline)

    def noise(self, spread):
        return 1 + self.random.gauss(0, spread)

    def info(self):
        model = self.model
        every, good, _ = self.averages(60) if self.history else (*model.hashing(self.freq, self.volt), 0)
        hashrate = every if model.errors_included else good
        power = model.power(self.freq, self.volt) * self.noise(0.004)
        # Measured: the hashrate also differs from minute to minute.
        minute = random.Random(f"{self.seed} {int(self.clock.now / 60)}")
        hashrate *= 1 + minute.gauss(0, 0.0085 if model.errors_included else 0.003)
        info = {**model.info, **self.FAN, "version": "v1", "uptimeSeconds": int(self.clock.now),
                "frequency": self.freq, "coreVoltage": self.volt, "power": power,
                "voltage": model.volts_in - model.sag * power,
                "temp": round((self.temp + self.random.gauss(0, 0.15)) * 8) / 8,
                "vrTemp": round(self.vr), "hashRate": hashrate * self.noise(0.03),
                "hashRate_1m": hashrate * self.noise(0.004),
                "expectedHashrate": self.freq * model.cores / 1000}
        if self.signal is not None:
            info["wifiRSSI"] = self.signal
        if self.started is not None:
            info["uptimeSeconds"] = self.clock.now - self.started(self.clock.now)
        if not model.nerd and model.reports_errors:
            info["errorPercentage"] = model.errors(self.freq, self.volt) * self.noise(0.3)
            info["hashrateMonitor"] = {"asics": [{"errorCount": int(self.errors)}]}
        return info

    def dashboard(self):
        if not self.model.reports_errors:
            return Answer(status=404)
        every, good = self.model.hashing(self.freq, self.volt)
        return Answer({"performance": {"hashRateTimestamp": self.clock.now // 5, "chips": [
            {"errorHashRate": (every - good) * self.noise(0.05), "hashRate": good}]}})

    def request(self, method, url, json=None, **_):
        self.advance()
        if self.unreachable():
            self.clock.now += 5
            raise requests.exceptions.ConnectTimeout("offline")
        path = "/" + url.split("/", 3)[3]
        if method == "patch":
            self.change(json.get("frequency"), json.get("coreVoltage"))
            return Answer({})
        if path == "/api/system/restart":
            self.restarts += 1
            return Answer({})
        if path == "/api/v2/dashboard":
            return self.dashboard()
        return Answer(self.info() if path == "/api/system/info" else self.model.asic)

    def change(self, freq, volt):
        self.changes += 1
        self.freq, self.volt = freq or self.freq, volt or self.volt


class Nano(Miner):
    """A Nano 3S with Mujina. Its hashrate and errors are averages over 131 seconds."""
    MODEL = Model(14660, (-27.5, 0.0255, 0), [(2.3, 398, 3678, 91)], 1.36, (40.4, 0.31), (0, 0),
                  errors_included=False, info={"ASICModel": "A3197S"})

    def __init__(self, clock, freq, volt, **options):
        super().__init__(self.MODEL, clock, freq, volt, **options)
        self.power_target, self.profile = None, None

    def request(self, method, url, json=None, **_):
        self.advance()
        if self.unreachable():
            self.clock.now += 5
            raise requests.exceptions.ConnectTimeout("offline")
        path = url.rsplit("/", 1)[1]
        if path == "nano3s-detail":
            every, good, _ = (self.averages(131) if self.history
                              else (*self.model.hashing(self.freq, self.volt), 0))
            return Answer({"ipc_connected": True, "temp_max": self.temp + self.random.gauss(0, 0.3),
                           "pll_freq_commanded": [self.freq + o for o in (-30, -10, 10, 30)],
                           "ghsspd": good * self.noise(0.006), "ghsmm": self.freq * 14.66,
                           "ina_power_w": self.model.power(self.freq, self.volt) * self.noise(0.005),
                           "spd_dh": (1 - good / every) * 100 * self.noise(0.05),
                           "voltage_mv_commanded": self.volt})
        if path == "tuning":
            clocks = json.get("pll_freq_mhz")
            if json.get("voltage_mv") == 3600 or not 3300 <= (json.get("voltage_mv") or 3400) <= 3912:
                return Answer(status=400)
            self.change(clocks and sum(clocks) // 4, json.get("voltage_mv"))
        if path == "psu":
            return Answer({"detected_ceiling_w": 140.0})
        return Answer({"enabled": False})


class Clock:
    """Stands in for the time module and for a monitor's stop event."""
    def __init__(self, hours):
        self.now = 1_000_000.0
        self.end = self.now + hours * 3600

    def time(self):
        return self.now

    def wait(self, seconds):
        self.now += max(0.05, seconds)
        return self.is_set()

    def is_set(self):
        return self.now >= self.end


def load_tuner(folder=PROJECT):
    """autotune.py and what it uses, from this folder."""
    for name in ("autotune", "config", "mujina", "chips", "discover", "outages"):
        sys.modules.pop(name, None)
    sys.path.insert(0, folder)
    try:
        return importlib.import_module("autotune")
    finally:
        sys.path.remove(folder)


def run(tuner, miner_type, entry, hours=24, settings=None, folder=PROJECT, events=(), **options):
    """Tune a made-up miner. Returns it, with everything it did in .history and .log.

    entry: its limits. settings: other options of the config. events: (hour, what to
    change in the entry), as if the user did that then.
    """
    clock = Clock(hours)
    start = options.pop("start", None) or (entry["start_freq"], entry["start_volt"])
    model = options.pop("model", None)
    if miner_type == "Avalon Nano 3S":
        miner = Nano(clock, *start, **options)
    else:
        miner = Miner(model or MODELS[miner_type], clock, *start, **options)
    ip = "192.0.2.1"                     # reserved for examples; nothing is sent there
    config_module = sys.modules["config"]
    config = {**config_module.get_default_config(), "data_log_enabled": False,
              "message_log_enabled": False, **(settings or {})}
    chip = miner.model.info["ASICModel"]
    config["miners"] = [{"ip": ip, "type": f"{miner_type} ({chip})", "enabled": True, **entry}]
    waiting = sorted((clock.now + hour * 3600, change) for hour, change in events)

    def current():
        while waiting and clock.now >= waiting[0][0]:
            config["miners"][0].update(waiting.pop(0)[1])
        return json.loads(json.dumps(config))

    class Session:
        def get(self, url, **more):
            return miner.request("get", url, **more)

        def patch(self, url, **more):
            return miner.request("patch", url, **more)

        def post(self, url, **more):
            return miner.request("post", url, **more)

    changed = {(tuner, "time"): clock, (tuner, "load_config"): current,
               (config_module, "load_config"): current,
               (tuner, "_session_for"): lambda _: Session(),
               (tuner, "_stop_event_for"): lambda _: clock}
    before = {key: getattr(*key) for key in changed}
    tuner._error_windows.clear()
    tuner._info_cache.clear()
    where = os.getcwd()
    os.chdir(folder)                     # the voltage table is read from the current folder
    try:
        for (module, name), value in changed.items():
            setattr(module, name, value)
        limits = config["miners"][0]
        tuner.monitor_and_adjust(
            ip, limits["type"], 5,
            lambda text, level="info": level == "status" or miner.log.append(
                (round((clock.now - 1_000_000) / 60, 1), level, text)),
            *(limits.get(key, "") for key in ("min_freq", "max_freq", "min_volt", "max_volt",
                                              "max_temp", "max_watts", "start_freq", "start_volt",
                                              "max_vr_temp")))
    finally:
        for (module, name), value in before.items():
            setattr(module, name, value)
        os.chdir(where)
    miner.advance()
    return miner


def summary(miner, entry, skip_hours=0):
    """How a run went: averages over time, leaving out the first hours.

    over: percent of the time above a limit, by more than the sensors round.
    """
    rows = [row for row in miner.history if row[0] >= 1_000_000 + skip_hours * 3600]
    seconds = sum(row[1] for row in rows)

    def mean(index):
        return sum(row[index] * row[1] for row in rows) / seconds

    limits = [(4, entry.get("max_watts") or 1e9), (5, entry["max_temp"]),
              (6, entry.get("max_vr_temp") or 1e9)]
    over = sum(row[1] for row in rows if any(row[i] > limit + 0.5 for i, limit in limits))
    settings = [row[7:9] for row in rows]
    moves = sum(a != b for a, b in zip(settings, settings[1:]))
    good, power = mean(3), mean(4)
    return {"good": good, "jth": power / good * 1000, "errors": (1 - good / mean(2)) * 100,
            "over": over / seconds * 100, "moves": moves / (seconds / 3600),
            "freq": mean(7), "volt": mean(8), "last": settings[-1]}
