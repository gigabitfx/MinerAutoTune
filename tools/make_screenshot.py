"""Makes docs/screenshot.png, the picture in the readme. Run it after changing the window.

    pip install pillow
    python tools/make_screenshot.py

Windows only. The window has the layout and theme of your own program, as it saved them
when it was last closed, and shows a day of temperatures in the graph. Nothing else of your
settings and logs is used: the miners are made up, and nothing is sent to a real one. The
window is on top for a few seconds; leave it alone.
"""
import csv
import ctypes
import json
import math
import os
import random
import sys
import tempfile
from ctypes import wintypes
from datetime import datetime, timedelta

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SQUARE_CORNERS = 33, 1      # DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND
FRAME_BOUNDS = 9            # DWMWA_EXTENDED_FRAME_BOUNDS

# nickname, type, address, goal, clock, voltage, chip and VR temperature, watts, GH/s, error %,
# firmware and the newest one
MINERS = (
    ("desk-1", "Gamma 602 (BM1370)", "192.168.50.21", "efficiency",
     625, 1060, 54.8, 54, 17.9, 1268, 0.9, "2.15.3", "2.15.4"),
    ("garage-1", "NerdQAxe++ (BM1370)", "192.168.50.23", "efficiency",
     600, 1100, 53.3, 48, 82.7, 4866, 0.8, "1.1.4", "1.1.4"),
    ("desk-2", "Gamma 601 (BM1370)", "192.168.50.22", "max_hash",
     660, 1144, 59.6, 69, 20.5, 1337, 1.61, "2.15.4", "2.15.4"),
    ("garage-2", "NerdQAxe++ Rev 7 (BM1370)", "192.168.50.24", "max_hash",
     755, 1142, 66.3, 54, 92.3, 6031, 2.09, "1.1.4", "1.1.4"),
    ("shelf", "Avalon Nano 3S (A3197S)", "192.168.50.25", "max_hash",
     398, 3678, 72.5, None, 108.2, 5618, 2.5, "6.0.0", "6.0.0"),
)
SHUT_OFF = {"192.168.50.23": (80, 80), "192.168.50.24": (72, 70)}      # chip, VR
RANGES = {"192.168.50.23": ((500, 800), (1050, 1400)),
          "192.168.50.24": ((500, 1000), (1050, 1400))}                # clock, voltage
# Highest clock, voltage, chip and VR temperature, and watts set for each miner
LIMITS = {"192.168.50.21": (750, 1200, 70, 75, 30), "192.168.50.22": (750, 1200, 70, 75, 30),
          "192.168.50.23": (800, 1200, 68, 70, 130), "192.168.50.24": (800, 1250, 68, 70, 130),
          "192.168.50.25": (428, 3756, 80, "", 112)}
GRAPH = "temp"              # the value in the graph, see graphs.VALUES
# Minutes ago, text and level, as the tuner writes them
CONSOLE = (
    (31, "192.168.50.23 -> Holding best efficiency: 600 MHz / 1100 mV at 16.98 J/TH.", "success"),
    (28, "192.168.50.24 -> 65.1\u00b0C, 2.9\u00b0C headroom. Climbing -> 755 MHz / 1142 mV",
     "success"),
    (28, "192.168.50.24 -> Applied settings: Voltage = 1142mV, Frequency = 755MHz", "adjust"),
    (24, "192.168.50.21 -> Frequency search done at 625 MHz (14.21 J/TH). Trimming voltage.",
     "info"),
    (24, "192.168.50.21 -> Trimming voltage -> 625 MHz / 1070 mV", "info"),
    (24, "192.168.50.21 -> Applied settings: Voltage = 1070mV, Frequency = 625MHz", "adjust"),
    (19, "192.168.50.22 -> Holding at 660 MHz / 1144 mV \u2014 59.2\u00b0C, 1341 GH/s (next step "
         "failed recently, trying again in 52 min).", "success"),
    (17, "192.168.50.21 -> Trimming voltage -> 625 MHz / 1060 mV", "info"),
    (17, "192.168.50.21 -> Applied settings: Voltage = 1060mV, Frequency = 625MHz", "adjust"),
    (12, "192.168.50.25 -> Holding at 398 MHz / 3678 mV: 5618 GH/s, 72\u00b0C, 108.2 W of 112 W, "
         "2.5% errors (next step failed recently).", "success"),
    (8, "192.168.50.21 -> Holding best efficiency: 625 MHz / 1060 mV at 14.12 J/TH.", "success"),
    (5, "192.168.50.24 -> Holding at 755 MHz / 1142 mV \u2014 66.3\u00b0C, 6031 GH/s, 15.3 J/TH "
        "(temp-limited).", "success"),
    (2, "192.168.50.23 -> Holding best efficiency: 600 MHz / 1100 mV at 16.99 J/TH.", "success"),
)


class Clock(datetime):
    """The console's clock, which can be set back."""
    back = timedelta()

    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz) - cls.back


def own_look():
    """The layout and theme your program saved, or a plain one if there is none."""
    try:
        with open(os.path.join(PROJECT, "config.json"), encoding="utf-8") as file:
            saved = json.load(file)
    except (OSError, ValueError):
        saved = {}
    layout = saved.get("ui_layout") or {"geometry": "1500x860+60+40"}
    return {"theme": saved.get("theme", "light"), "ui_layout": {**layout, "graph_value": GRAPH}}


def write_settings(folder):
    miners = []
    for name, kind, ip, goal, *_ in MINERS:
        clock, volt, temp, vr, watts = LIMITS[ip]
        miner = dict(nickname=name, type=kind, ip=ip, tune_mode=goal, enabled=True,
                     min_freq=500, max_freq=clock, start_freq=600, min_volt=1000, max_volt=volt,
                     start_volt=1100, max_temp=temp, max_vr_temp=vr, max_watts=watts)
        if "Nano" in kind:
            miner.update(api="mujina", app_autotune=True, min_freq=338, start_freq="",
                         min_volt=3496, start_volt="", max_error_percent=4)
        miners.append(miner)
    with open(os.path.join(folder, "config.json"), "w") as file:
        json.dump({"miners": miners, "auto_start_autotuner": False, "message_log_enabled": False,
                   "data_log_dir": os.path.join(folder, "logs"), **own_look()}, file)


def write_logs(folder, columns):
    """A day of made-up readings, for the graph. Returns the changes of clock and voltage."""
    random.seed(4)
    now, days, changes = datetime.now(), {}, []
    for _, kind, ip, goal, clock, volt, temp, vr, watts, hashrate, errors, *_ in MINERS:
        step = 10 if "Nano" in kind else 15
        saving = goal == "efficiency"               # starts high and settles lower
        current = clock + 6 * step if saving else clock - 2 * step
        moment, room, before = now - timedelta(hours=23), 0, current
        while moment < now:
            left = (now - moment).total_seconds() / 3600                # hours
            if saving and left > 20:
                if random.random() < 0.06:
                    current = max(clock, current - step)
            elif random.random() < 0.012:
                current += random.choice((step, step, -step))
                current = max(clock - 2 * step, min(clock, current))
            if left < 0.7:
                current = clock
            if current != before:
                before = current
                now_volt = round(volt - (clock - current) * 0.4)
                changes.append((moment, f"{ip} -> Applied settings: Voltage = {now_volt}mV, "
                                        f"Frequency = {current}MHz"))
            # The room gets warmer and cooler, and ends where the table's reading is.
            room = room * 0.985 + random.gauss(0, 0.16)
            warmth = (1.6 * math.sin(left / 3.6) + room) * min(1, left / 2)
            share = current / clock
            rate, power = hashrate * share * random.uniform(0.99, 1.01), watts * share ** 1.6
            days.setdefault(moment.strftime("%Y%m%d"), []).append(dict(
                timestamp=moment.isoformat(timespec="seconds"), ip=ip, mode=goal,
                frequency=current, core_voltage=round(volt - (clock - current) * 0.4),
                temp=round(temp + warmth - (clock - current) * 0.08, 1),
                vr_temp=round(vr + warmth) if vr else "",
                power=round(power, 2), hashrate=round(rate, 1), hashrate_1m=round(rate, 1),
                jth=round(power / rate * 1000, 2), error_percentage=errors))
            moment += timedelta(minutes=2)
    os.makedirs(os.path.join(folder, "logs"))
    for day, rows in days.items():
        with open(os.path.join(folder, "logs", f"miner_log_{day}.csv"), "w", newline="") as file:
            writer = csv.DictWriter(file, columns)
            writer.writeheader()
            writer.writerows(sorted(rows, key=lambda row: row["timestamp"]))
    shown = {text for _, text, _ in CONSOLE}
    return [change for change in sorted(changes) if change[1] not in shown]


def reading(miner):
    _, _, ip, _, clock, volt, temp, vr, watts, hashrate, errors, *_ = miner
    found = dict(temp=temp, vrTemp=vr or "-", power=watts, hashRate=hashrate,
                 hashRate_1m=hashrate, expectedHashrate=hashrate, frequency=clock,
                 coreVoltage=volt, errorPercentage=errors)
    if ip in SHUT_OFF:
        chip, regulator = SHUT_OFF[ip]
        found.update(overheat_temp=chip, fans=[{}, {"overheatTemp": regulator}])
    return found


def window_edges(root):
    """The window's exact edges, with square corners so that nothing behind it shows."""
    handle = wintypes.HWND(int(root.wm_frame(), 16))
    attribute, value = SQUARE_CORNERS
    ctypes.windll.dwmapi.DwmSetWindowAttribute(
        handle, attribute, ctypes.byref(ctypes.c_int(value)), ctypes.sizeof(ctypes.c_int))
    edges = wintypes.RECT()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(handle, FRAME_BOUNDS, ctypes.byref(edges),
                                                  ctypes.sizeof(edges)):
        sys.exit("Windows didn't say where the window is. No picture was made.")
    # Without the thin border, which can be see-through.
    return edges.left + 1, edges.top + 1, edges.right - 1, edges.bottom - 1


def main(folder):
    write_settings(folder)
    os.environ["MINER_CONFIG"] = os.path.join(folder, "config.json")
    os.chdir(PROJECT)
    sys.path.insert(0, PROJECT)

    import requests
    from PIL import ImageGrab

    def offline(*args, **kwargs):
        raise requests.exceptions.ConnectionError("The screenshot uses no network.")

    requests.Session.request = offline

    import autotune
    import firmware
    import gui
    import ranges

    changes = write_logs(folder, autotune.DATA_LOG_COLUMNS)
    readings = {miner[2]: reading(miner) for miner in MINERS}
    gui.get_cached_info = lambda ip, **kwargs: readings[ip]
    gui.get_system_info = readings.get
    firmware.start = lambda *arguments: None
    newest = {miner[2]: (miner[-2], miner[-1]) for miner in MINERS}
    for ip, (installed, latest) in newest.items():
        firmware._installed[ip] = (ip, installed)
        firmware._latest[ip] = latest
    for _, kind, ip, *_ in MINERS:
        if ip in RANGES:
            clock, volt = RANGES[ip]
            ranges._last[ip] = kind, {"freq": ranges.Range(*clock), "volt": ranges.Range(*volt)}

    app = gui.BitaxeAutotuningApp()
    root = app.root
    root.attributes("-topmost", True)

    def wait(seconds):
        root.after(int(seconds * 1000), root.quit)
        root.mainloop()

    wait(1)
    app._show_graph_view("Day")
    app.running = True
    app.update_miner_display(60)
    app._refresh_links()
    app.clear_adjustments()
    gui.datetime = Clock
    now = datetime.now()
    for moment, text, level in [(moment, text, "adjust") for moment, text in changes] + \
            [(now - timedelta(minutes=ago, seconds=ago * 7 % 60), text, level)
             for ago, text, level in CONSOLE]:
        Clock.back = datetime.now() - moment
        app.log_message(text, level)
        root.update()
    Clock.back = timedelta()
    edges = window_edges(root)
    wait(2.5)
    target = os.path.join(PROJECT, "docs", "screenshot.png")
    ImageGrab.grab(edges, all_screens=True).save(target, optimize=True)
    app.running = False
    root.destroy()
    print(f"Saved {target}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        main(temporary)
