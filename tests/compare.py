"""Compares two versions of the tuner on the same made-up miners.

    python tests/compare.py ../old-version        # that folder against this one
"""
import argparse
import concurrent.futures
import os
import sys

import simulator
from simulator import MODELS, PROJECT

GAMMA = dict(min_freq=625, max_freq=1100, start_freq=700, min_volt=1000, max_volt=1350,
             start_volt=1160, max_temp=70, max_watts=35, max_vr_temp=70)
NERD = dict(min_freq=600, max_freq=800, start_freq=700, min_volt=1100, max_volt=1205,
            start_volt=1160, max_temp=68, max_watts=140, max_vr_temp=70, monitor_interval=15)
NANO = dict(api="mujina", app_autotune=True, min_freq=338, max_freq=428, min_volt=3496,
            max_volt=3756, start_freq=388, start_volt=3678, max_temp=80, max_watts=112,
            max_error_percent=4, monitor_interval=15)


def cases():
    """{name: (type, limits)}: the measured miners with raised limits, then all with new ones."""
    sys.path.insert(0, PROJECT)
    from discover import STOCK, START_TEMP, START_VR_TEMP
    found = {"Gamma 602": ("Gamma 602", GAMMA), "Gamma 601": ("Gamma 601", GAMMA),
             "NerdQAxe++": ("NerdQAxe++", NERD), "NerdQAxe++ Rev 7": ("NerdQAxe++ Rev 7", NERD),
             "Avalon Nano 3S": ("Avalon Nano 3S", NANO)}
    for name, (low, high, stock, low_volt, high_volt, volt, watts) in STOCK.items():
        found[f"{name}, new"] = (name, dict(
            min_freq=low, max_freq=high, start_freq=stock, min_volt=low_volt, max_volt=high_volt,
            start_volt=volt, max_temp=START_TEMP, max_watts=watts, max_vr_temp=START_VR_TEMP,
            max_error_percent=3, monitor_interval=5))
    return {name: case for name, case in found.items()
            if case[0] in MODELS or case[0] == "Avalon Nano 3S"}


def measure(folder, kind, entry, goal, hours, seed):
    """One run, in a process that only ever loads this folder's tuner."""
    global tuner
    if tuner is None:
        tuner = simulator.load_tuner(folder)
    limits = {**entry, "tune_mode": goal, "new_tuning": True}
    return simulator.summary(simulator.run(tuner, kind, limits, hours, folder=folder, seed=seed),
                             limits)


tuner = None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("old", nargs="?")
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--only", default="")
    parser.add_argument("--seeds", type=int, default=2)
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    folders = [os.path.abspath(folder) for folder in (options.old, PROJECT) if folder]
    chosen = {f"{name}|{goal}": (kind, entry, goal) for name, (kind, entry) in cases().items()
              if options.only in name for goal in ("max_hash", "efficiency")}
    workers = max(1, (os.cpu_count() or 2) // 2 // len(folders))
    pools = [concurrent.futures.ProcessPoolExecutor(workers) for _ in folders]
    waiting = [{case: [pool.submit(measure, folder, *what, options.hours, seed)
                       for seed in range(1, options.seeds + 1)] for case, what in chosen.items()}
               for pool, folder in zip(pools, folders)]
    results = []
    for version in waiting:
        results.append({})
        for case, runs in version.items():
            runs = [run.result() for run in runs]
            results[-1][case] = {key: sum(r[key] for r in runs) / len(runs)
                                 for key in runs[0] if key != "last"}
    print(f"{'':<32}{'good GH/s':>10}{'J/TH':>8}{'err %':>7}{'over %':>8}{'moves/h':>9}"
          f"{'MHz':>6}{'mV':>6}")
    for case in results[-1]:
        name, goal = case.split("|")
        for index, version in enumerate(results):
            r = version[case]
            label = f"{name} {'max' if goal == 'max_hash' else 'eff'}" if index == 0 else "   new"
            change = ""
            if index:
                key = "good" if goal == "max_hash" else "jth"
                change = f"{(r[key] / results[0][case][key] - 1) * 100:+7.1f}%"
            print(f"{label:<32}{r['good']:10.0f}{r['jth']:8.2f}{r['errors']:7.2f}{r['over']:8.2f}"
                  f"{r['moves']:9.1f}{r['freq']:6.0f}{r['volt']:6.0f}{change}")


if __name__ == "__main__":
    main()
