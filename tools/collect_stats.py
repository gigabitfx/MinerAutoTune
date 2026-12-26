#!/usr/bin/env python3
"""Read-only stats collector for Bitaxe / NerdQAxe miners.

Polls /api/system/info and appends one CSV row per miner per poll. It never
writes to a miner, so it is safe to run alongside another autotuner - and in
fact that is the point: while another tuner moves the miners around, this
captures the resulting frequency/voltage/temp/power/hashrate/error points for
free, which is exactly the data needed to calibrate a tuning algorithm.

Usage:
    python tools/collect_stats.py                          # miners from config.json, 10s, forever
    python tools/collect_stats.py --interval 15            # poll every 15 seconds
    python tools/collect_stats.py --duration 7200          # stop after 2 hours
    python tools/collect_stats.py --ips 192.168.1.50 192.168.1.51
    python tools/collect_stats.py --out somewhere/else.csv

Stop it any time with Ctrl+C; the CSV is flushed after every poll, so a partial
run is still usable.
"""
import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime

import requests

COLUMNS = [
    "timestamp", "unix", "ip", "hostname", "model", "firmware",
    "frequency", "actual_frequency", "core_voltage", "core_voltage_actual",
    "temp", "temp2", "vr_temp", "power", "input_voltage", "current",
    "hashrate", "hashrate_1m", "hashrate_10m", "hashrate_1h",
    "expected_hashrate", "hashrate_ratio", "jth",
    "error_percentage", "error_count", "duplicate_hw_nonces",
    "shares_accepted", "shares_rejected", "reject_reasons",
    "fanspeed", "fanrpm", "autofanspeed", "overheat_mode",
    "asic_count", "small_core_count", "uptime_s", "error",
]


def load_miner_ips(config_path):
    """Miner IPs from config.json, preferring enabled ones."""
    try:
        with open(config_path, "r") as handle:
            config = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read {config_path}: {exc}")
        return []

    # Mujina miners don't serve the Bitaxe API this script reads.
    miners = [m for m in config.get("miners", []) if m.get("api") != "mujina"]
    enabled = [m["ip"] for m in miners if m.get("enabled") and m.get("ip")]
    return enabled or [m["ip"] for m in miners if m.get("ip")]


def _number(value):
    return value if isinstance(value, (int, float)) else None


def _error_count(info):
    """Cumulative hardware error count, wherever this firmware keeps it."""
    monitor = info.get("hashrateMonitor")
    if isinstance(monitor, dict):
        asics = monitor.get("asics")
        if isinstance(asics, list) and asics:
            total = 0
            found = False
            for asic in asics:
                count = _number(asic.get("errorCount")) if isinstance(asic, dict) else None
                if count is not None:
                    total += count
                    found = True
            if found:
                return total
    return None


def _reject_reasons(info):
    reasons = info.get("sharesRejectedReasons")
    if isinstance(reasons, list) and reasons:
        return "; ".join(
            f"{r.get('message', '?')}={r.get('count', '?')}"
            for r in reasons if isinstance(r, dict)
        )
    return ""


def _expected_hashrate(info, frequency):
    """Mirrors autotune.read_expected_hashrate so the log matches tuner logic."""
    reported = _number(info.get("expectedHashrate"))
    if reported and reported > 0:
        return float(reported)
    small_core_count = info.get("smallCoreCount") or 0
    asic_count = info.get("asicCount") or 1  # axeOS omits this on single-ASIC boards
    if small_core_count and frequency:
        return frequency * ((small_core_count * asic_count) / 1000.0)
    return None


def sample(ip, timeout=10):
    """One row for one miner. Never raises."""
    row = {column: "" for column in COLUMNS}
    row["unix"] = round(time.time(), 3)
    row["timestamp"] = datetime.now().isoformat(timespec="seconds")
    row["ip"] = ip

    try:
        response = requests.get(f"http://{ip}/api/system/info", timeout=timeout)
        response.raise_for_status()
        info = response.json()
    except (requests.exceptions.RequestException, ValueError) as exc:
        row["error"] = str(exc)[:200]
        return row

    if not isinstance(info, dict):
        row["error"] = "unexpected response shape"
        return row

    frequency = _number(info.get("frequency"))
    hashrate_1m = _number(info.get("hashRate_1m"))
    hashrate = _number(info.get("hashRate"))
    power = _number(info.get("power"))
    expected = _expected_hashrate(info, frequency)
    decide_on = hashrate_1m or hashrate

    row.update({
        "hostname": info.get("hostname", ""),
        "model": info.get("deviceModel") or info.get("ASICModel", ""),
        "firmware": info.get("version", ""),
        "frequency": frequency,
        "actual_frequency": _number(info.get("actualFrequency")),
        "core_voltage": _number(info.get("coreVoltage")),
        "core_voltage_actual": _number(info.get("coreVoltageActual")),
        "temp": _number(info.get("temp")),
        "temp2": _number(info.get("temp2")),
        "vr_temp": _number(info.get("vrTemp")),
        "power": power,
        "input_voltage": _number(info.get("voltage")),
        "current": _number(info.get("current")),
        "hashrate": hashrate,
        "hashrate_1m": hashrate_1m,
        "hashrate_10m": _number(info.get("hashRate_10m")),
        "hashrate_1h": _number(info.get("hashRate_1h")),
        "expected_hashrate": round(expected, 1) if expected else "",
        "error_percentage": _number(info.get("errorPercentage")),
        "error_count": _error_count(info),
        "duplicate_hw_nonces": _number(info.get("duplicateHWNonces")),
        "shares_accepted": _number(info.get("sharesAccepted")),
        "shares_rejected": _number(info.get("sharesRejected")),
        "reject_reasons": _reject_reasons(info),
        "fanspeed": _number(info.get("fanspeed")),
        "fanrpm": _number(info.get("fanrpm")),
        "autofanspeed": info.get("autofanspeed", ""),
        "overheat_mode": info.get("overheat_mode", ""),
        "asic_count": info.get("asicCount", ""),  # blank on Gamma - that's the bug
        "small_core_count": info.get("smallCoreCount", ""),
        "uptime_s": _number(info.get("uptimeSeconds")),
    })

    if expected and decide_on:
        row["hashrate_ratio"] = round(decide_on / expected, 4)
    if power and decide_on:
        row["jth"] = round(power / (decide_on / 1000.0), 3)

    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ips", nargs="+", help="Miner IPs (default: read config.json)")
    parser.add_argument("--config", default="config.json", help="Config file to read miner IPs from")
    parser.add_argument("--interval", type=float, default=10, help="Seconds between polls (default 10)")
    parser.add_argument("--duration", type=float, default=0, help="Stop after N seconds (0 = run until Ctrl+C)")
    parser.add_argument("--out", default=None, help="CSV path (default: miner_stats_<date>.csv)")
    args = parser.parse_args()

    ips = args.ips or load_miner_ips(args.config)
    if not ips:
        print("No miners found. Pass --ips, or run this next to a config.json that lists them.")
        return 1

    out_path = args.out or f"miner_stats_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    is_new = not os.path.exists(out_path)

    print(f"Polling {len(ips)} miner(s) every {args.interval}s -> {out_path}")
    print(f"Miners: {', '.join(ips)}")
    print("Read-only: this never changes a miner setting. Ctrl+C to stop.\n")

    polls = 0
    started = time.time()
    try:
        with open(out_path, "a", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=COLUMNS)
            if is_new:
                writer.writeheader()

            while True:
                for ip in ips:
                    row = sample(ip)
                    writer.writerow(row)
                    if row["error"]:
                        print(f"  {ip}: {row['error']}")
                handle.flush()
                polls += 1

                if polls % 30 == 0:
                    elapsed = (time.time() - started) / 60
                    print(f"  {polls} polls, {elapsed:.1f} min, {polls * len(ips)} rows")

                if args.duration and time.time() - started >= args.duration:
                    break
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped.")

    elapsed = (time.time() - started) / 60
    print(f"Wrote {polls * len(ips)} rows over {elapsed:.1f} minutes to {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
