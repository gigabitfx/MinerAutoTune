"""Makes docs/screenshot.png, the picture in the readme. Run it after changing the window.

    pip install pillow
    python tools/make_screenshot.py

Windows only. The window has the layout and theme of your own program, as it saved them
when it was last closed, and shows a day in the graph. Nothing else of your settings and logs
is used: the miners are made up, and nothing is sent to a real one. The window is on top for
a few seconds; leave it alone.
"""
import csv
import ctypes
import json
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
    ("desk-1", "Gamma 602 (BM1370)", "192.168.50.21", "max_hash",
     690, 1156, 63.5, 64, 24.6, 1408, 0.02, "2.15.4", "2.15.4"),
    ("desk-2", "Gamma 601 (BM1370)", "192.168.50.22", "efficiency",
     560, 1088, 55.1, 58, 16.2, 1142, 0.31, "2.15.4", "2.15.4"),
    ("garage-1", "NerdQAxe++ (BM1370)", "192.168.50.23", "max_hash",
     735, 1174, 62.2, 65, 118.0, 5998, 0.04, "1.1.3", "1.1.4"),
    ("garage-2", "NerdQAxe++ Rev 7 (BM1370)", "192.168.50.24", "max_hash",
     720, 1168, 64.8, 54, 92.4, 5875, 0.92, "1.1.4", "1.1.4"),
    ("shelf", "Avalon Nano 3S (A3197S)", "192.168.50.25", "max_hash",
     398, 3678, 73.9, None, 109.2, 5650, 2.4, "5.3.1", "5.3.1"),
)
SHUT_OFF = {"192.168.50.23": (80, 80), "192.168.50.24": (72, 70)}      # chip, VR
RANGES = {"192.168.50.23": ((500, 800), (1050, 1400)),
          "192.168.50.24": ((500, 1000), (1050, 1400))}                # clock, voltage
# Highest clock, voltage, chip and VR temperature, and watts set for each miner
LIMITS = {"192.168.50.21": (750, 1200, 66, 75, 30), "192.168.50.22": (690, 1200, 66, 75, 25),
          "192.168.50.23": (780, 1200, 66, 70, 130), "192.168.50.24": (800, 1250, 66, 70, 130),
          "192.168.50.25": (428, 3756, 80, "", 112)}
CONSOLE = (
    ("192.168.50.21 -> Tuning objective: maximum hashrate", "info"),
    ("192.168.50.21 -> Carrying on from 675 MHz / 1150 mV.", "info"),
    ("192.168.50.22 -> Tuning objective: best efficiency (J/TH)", "info"),
    ("192.168.50.25 -> App tuning. Power limit 112 W (supply: 140.0 W), max 80\u00b0C.", "info"),
    ("192.168.50.23 -> Holding at 735 MHz / 1174 mV \u2014 62.2\u00b0C, 5998 GH/s, 19.7 J/TH "
     "(power-limited).", "success"),
    ("192.168.50.21 -> 61.8\u00b0C, 4.2\u00b0C headroom. Climbing -> 690 MHz / 1156 mV", "adjust"),
    ("192.168.50.24 -> 63.0\u00b0C, 3.0\u00b0C headroom. Climbing -> 720 MHz / 1168 mV", "adjust"),
    ("192.168.50.22 -> Trimming voltage -> 560 MHz / 1088 mV", "adjust"),
)


def own_look():
    """The layout and theme your program saved, or a plain one if there is none."""
    try:
        with open(os.path.join(PROJECT, "config.json"), encoding="utf-8") as file:
            saved = json.load(file)
    except (OSError, ValueError):
        saved = {}
    return {"theme": saved.get("theme", "light"),
            "ui_layout": saved.get("ui_layout") or {"geometry": "1500x860+60+40"}}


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
        json.dump({"miners": miners, "auto_start_autotuner": False,
                   "data_log_dir": os.path.join(folder, "logs"), **own_look()}, file)


def write_logs(folder, columns):
    """A day of made-up readings, for the graph."""
    random.seed(4)
    now, days = datetime.now(), {}
    for _, kind, ip, goal, clock, volt, temp, vr, watts, hashrate, errors, *_ in MINERS:
        step = 10 if "Nano" in kind else 15
        current = clock - 4 * step
        moment = now - timedelta(hours=23)
        while moment < now:
            if random.random() < 0.012:
                current += random.choice((step, step, step, -step))
                current = max(clock - 4 * step, min(clock + 10, current))
            if now - moment < timedelta(minutes=8):
                current = clock
            share = current / clock
            rate, power = hashrate * share * random.uniform(0.99, 1.01), watts * share ** 1.6
            days.setdefault(moment.strftime("%Y%m%d"), []).append(dict(
                timestamp=moment.isoformat(timespec="seconds"), ip=ip, mode=goal,
                frequency=current, core_voltage=round(volt - (clock - current) * 0.4),
                temp=round(temp - (clock - current) * 0.05, 1), vr_temp=vr or "",
                power=round(power, 2), hashrate=round(rate, 1), hashrate_1m=round(rate, 1),
                jth=round(power / rate * 1000, 2), error_percentage=errors))
            moment += timedelta(minutes=2)
    os.makedirs(os.path.join(folder, "logs"))
    for day, rows in days.items():
        with open(os.path.join(folder, "logs", f"miner_log_{day}.csv"), "w", newline="") as file:
            writer = csv.DictWriter(file, columns)
            writer.writeheader()
            writer.writerows(sorted(rows, key=lambda row: row["timestamp"]))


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

    write_logs(folder, autotune.DATA_LOG_COLUMNS)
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
    for text, level in CONSOLE:
        app.log_message(text, level)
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
