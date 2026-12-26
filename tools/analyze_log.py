"""Digest the autotuner's CSV logs into something you can act on.

    python tools/analyze_log.py                  # every file in the log folder
    python tools/analyze_log.py logs/miner_log_20260916.csv
    python tools/analyze_log.py --days 2         # only the last 2 days of rows
    python tools/analyze_log.py --ip 192.168.1.50

Reads miner_log_*.csv and reports, per miner: which limit was actually
binding and for how long, the measured V/F operating points with their J/TH and
error rates, how long settling really took, the noise floor on J/TH, and a
suggested config diff. Read-only - it never changes config.json or a miner.

Files written before the limit columns existed still work; the limit-binding
section is simply skipped for rows that lack them.
"""

import argparse
import csv
import glob
import json
import math
import os
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta

# How close to a ceiling counts as "up against it". Sensor noise on these
# boards is a few tenths of a degree, so 0.5 C is snug without being jittery.
TEMP_MARGIN = 0.5
VR_MARGIN = 1.0
POWER_MARGIN = 0.97


def _f(value):
    """CSV cell -> float, or None. Blank, '', and junk all become None."""
    if value is None:
        return None
    value = str(value).strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _t(value):
    try:
        return datetime.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        return None


def load_rows(paths, since=None, only_ip=None):
    rows = []
    for path in paths:
        try:
            with open(path, "r", newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    if only_ip and row.get("ip") != only_ip:
                        continue
                    stamp = _t(row.get("timestamp"))
                    if stamp is None or (since and stamp < since):
                        continue
                    row["_t"] = stamp
                    rows.append(row)
        except OSError as exc:
            print(f"  (skipping {path}: {exc})")
    rows.sort(key=lambda r: r["_t"])
    return rows


def pct(count, total):
    return (100.0 * count / total) if total else 0.0


def fmt(value, spec="6.2f"):
    return format(value, spec) if isinstance(value, (int, float)) else "   -  "


def limit_binding(rows):
    """How often each ceiling was the thing stopping the miner climbing."""
    counts = defaultdict(int)
    considered = 0
    for row in rows:
        temp, max_temp = _f(row.get("temp")), _f(row.get("max_temp"))
        vr, max_vr = _f(row.get("vr_temp")), _f(row.get("max_vr_temp"))
        freq, max_freq = _f(row.get("frequency")), _f(row.get("max_freq"))
        power, max_watts = _f(row.get("power")), _f(row.get("max_watts"))
        err = _f(row.get("error_percentage"))
        ratio = _f(row.get("hashrate_ratio"))
        if max_temp is None and max_vr is None and max_freq is None:
            continue                      # pre-limit-columns file
        considered += 1
        hit = False
        if temp is not None and max_temp and temp >= max_temp - TEMP_MARGIN:
            counts["temperature"] += 1; hit = True
        if vr is not None and max_vr and vr >= max_vr - VR_MARGIN:
            counts["VR temperature"] += 1; hit = True
        if freq is not None and max_freq and freq >= max_freq:
            counts["max frequency"] += 1; hit = True
        if power is not None and max_watts and power >= max_watts * POWER_MARGIN:
            counts["power"] += 1; hit = True
        if err is not None and err >= 3.0:
            counts["error rate"] += 1; hit = True
        if ratio is not None and ratio < 0.95:
            counts["underperforming"] += 1; hit = True
        if not hit:
            counts["nothing (free to climb)"] += 1
    return counts, considered


def operating_points(rows):
    """Group steady-state samples by (frequency, voltage).

    Rows written while the miner was still settling after a change are the
    interesting ones for dynamics but poison an average, so they're dropped:
    a point only counts once its own setting has been held for a while.
    """
    buckets = defaultdict(list)
    held_since = None
    last_setting = None
    for row in rows:
        freq, volt = _f(row.get("frequency")), _f(row.get("core_voltage"))
        if freq is None or volt is None:
            continue
        setting = (freq, volt)
        if setting != last_setting:
            last_setting, held_since = setting, row["_t"]
            continue
        if held_since is None or (row["_t"] - held_since).total_seconds() < 180:
            continue                      # still settling
        buckets[setting].append(row)
    return buckets


def settle_times(rows):
    """Seconds from each setting change until temp and hashrate stop moving."""
    measured = []
    pending = None
    for row in rows:
        freq, volt = _f(row.get("frequency")), _f(row.get("core_voltage"))
        if freq is None or volt is None:
            continue
        setting = (freq, volt)
        if pending is None or setting != pending["setting"]:
            pending = {"setting": setting, "start": row["_t"], "samples": []}
            continue
        temp, hashrate = _f(row.get("temp")), _f(row.get("hashrate_1m"))
        if temp is None or hashrate is None:
            continue
        pending["samples"].append((row["_t"], temp, hashrate))
        window = pending["samples"][-4:]
        if len(window) < 4 or pending.get("done"):
            continue
        temps = [s[1] for s in window]
        hashes = [s[2] for s in window]
        mean_hash = statistics.fmean(hashes) or 1.0
        if (max(temps) - min(temps) <= 1.0
                and (max(hashes) - min(hashes)) / mean_hash <= 0.015):
            measured.append((window[-1][0] - pending["start"]).total_seconds())
            pending["done"] = True
    return measured


def jth_noise(buckets):
    """Relative spread of J/TH at a fixed setting - the real deadband floor."""
    spreads = []
    for rows in buckets.values():
        values = [v for v in (_f(r.get("jth")) for r in rows) if v]
        if len(values) < 6:
            continue
        mean = statistics.fmean(values)
        if mean:
            spreads.append(statistics.pstdev(values) / mean)
    return spreads


def outages(rows):
    """Group unreachable_N rows into outages: start, length, failed reads.

    A run ends at the recovered_after_N row, or at the last unreachable row we
    have if the miner never came back before the log ended.
    """
    runs = []
    current = None
    for row in rows:
        event = (row.get("event") or "")
        if event.startswith("unreachable_"):
            if current is None:
                current = {"start": row["_t"], "end": row["_t"], "reads": 0}
            current["end"] = row["_t"]
            current["reads"] += 1
        elif event.startswith("recovered_after_") and current is not None:
            current["end"] = row["_t"]
            current["recovered"] = True
            runs.append(current)
            current = None
    if current is not None:
        runs.append(current)
    for run in runs:
        run["seconds"] = (run["end"] - run["start"]).total_seconds()
    return runs


def correlated_outages(by_ip, window=30):
    """Outages on different miners that began inside the same window.

    Two boards on independent poll clocks don't fail together by chance, so
    this separates "that miner is unwell" from "the network blinked".
    """
    starts = []
    for ip, rows in by_ip.items():
        for run in outages(rows):
            starts.append((run["start"], ip))
    starts.sort()
    groups = []
    used = set()
    for i, (stamp, ip) in enumerate(starts):
        if i in used:
            continue
        group = [(stamp, ip)]
        used.add(i)
        for j in range(i + 1, len(starts)):
            other_stamp, other_ip = starts[j]
            if (other_stamp - stamp).total_seconds() > window:
                break
            if j not in used and other_ip != ip:
                group.append((other_stamp, other_ip))
                used.add(j)
        if len(group) > 1:
            groups.append(group)
    return groups, len(starts)


def report_outages(by_ip):
    groups, total = correlated_outages(by_ip)
    if not total:
        return []
    print("\n" + "=" * 78)
    print("Connectivity")
    print("=" * 78)
    for ip in sorted(by_ip):
        runs = outages(by_ip[ip])
        if not runs:
            print(f"  {ip:<16} no dropped reads")
            continue
        seconds = [r["seconds"] for r in runs]
        unrecovered = sum(1 for r in runs if not r.get("recovered"))
        span_hours = ((by_ip[ip][-1]["_t"] - by_ip[ip][0]["_t"]).total_seconds() / 3600.0) or 1
        single = sum(1 for r in runs if r["reads"] == 1)
        print(f"  {ip:<16} {len(runs)} outage(s), {len(runs) / span_hours:.1f}/hour, "
              f"longest {max(seconds):.0f}s, {single} of them a single missed read"
              + (f", {unrecovered} never recovered" if unrecovered else ""))

    if groups:
        print(f"\n  {len(groups)} outage(s) began on more than one miner within 30s:")
        for group in groups[:12]:
            stamp = group[0][0].strftime("%m-%d %H:%M:%S")
            names = ", ".join(sorted(ip for _, ip in group))
            print(f"    {stamp}  {names}")
        if len(groups) > 12:
            print(f"    ... and {len(groups) - 12} more")
        share = pct(sum(len(g) for g in groups), total)
        return [f"{share:.0f}% of all dropped reads happened on two or more miners "
                f"at once. Independent devices don't fail together by chance - look "
                f"at the shared network path (AP, band, DHCP), not at the miners or "
                f"the poll rate."]
    if total:
        return [f"All {total} outages were isolated to a single miner, so the cause "
                f"is per-board: check that miner's WiFi signal, or lower its "
                f"monitor_interval to see if polling load is involved."]
    return []


def miners_with_errors_included():
    """The addresses of the Bitaxes. Their hashrate includes the failed hashes."""
    return {miner.get("ip") for miner in _config().get("miners", [])
            if miner.get("type") and not miner["type"].startswith(("Nerd", "Avalon"))}


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(math.ceil(fraction * len(ordered))) - 1)
    return ordered[max(0, index)]


def report_miner(ip, rows, errors_included=False):
    print("=" * 78)
    span = rows[-1]["_t"] - rows[0]["_t"]
    hours = span.total_seconds() / 3600.0
    modes = defaultdict(int)
    for row in rows:
        modes[row.get("mode") or "?"] += 1
    mode_text = ", ".join(f"{name} {pct(n, len(rows)):.0f}%"
                          for name, n in sorted(modes.items(), key=lambda kv: -kv[1]))
    print(f"{ip}   {len(rows)} rows over {hours:.1f}h   goal: {mode_text}")
    print("=" * 78)

    counts, considered = limit_binding(rows)
    if considered:
        print(f"\n  What was limiting it ({considered} samples, "
              f"a sample can hit more than one):")
        for name, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            bar = "#" * int(round(pct(n, considered) / 4))
            print(f"    {name:<24} {pct(n, considered):5.1f}%  {bar}")
    else:
        print("\n  (no limit columns in these rows - written before that was added)")

    buckets = operating_points(rows)
    if buckets:
        print(f"\n  Steady-state operating points (>=3 min at the setting):")
        if errors_included:
            print("    (GH/s and J/TH without the failed hashes, which a Bitaxe counts too)")
        print(f"    {'MHz':>5} {'mV':>5} {'n':>4} {'GH/s':>8} {'W':>7} "
              f"{'J/TH':>7} {'err%':>6} {'temp':>6} {'VR':>5}")
        scored = []
        for (freq, volt), group in sorted(buckets.items()):
            def mean_of(key):
                values = [v for v in (_f(r.get(key)) for r in group) if v is not None]
                return statistics.fmean(values) if values else None
            entry = {"freq": freq, "volt": volt, "n": len(group),
                     "hash": mean_of("hashrate_1m"), "power": mean_of("power"),
                     "jth": mean_of("jth"), "err": mean_of("error_percentage"),
                     "temp": mean_of("temp"), "vr": mean_of("vr_temp")}
            if errors_included and entry["hash"] and entry["err"]:
                good = entry["hash"] * (1 - entry["err"] / 100)
                if entry["power"]:
                    entry["jth"] = entry["power"] / good * 1000
                entry["hash"] = good
            scored.append(entry)
            print(f"    {freq:5.0f} {volt:5.0f} {entry['n']:4d} "
                  f"{fmt(entry['hash'], '8.1f')} {fmt(entry['power'], '7.2f')} "
                  f"{fmt(entry['jth'], '7.2f')} {fmt(entry['err'], '6.2f')} "
                  f"{fmt(entry['temp'], '6.1f')} {fmt(entry['vr'], '5.1f')}")

        clean = [e for e in scored if e["err"] is None or e["err"] < 3.0]
        best_hash = max((e for e in clean if e["hash"]), key=lambda e: e["hash"], default=None)
        best_jth = min((e for e in clean if e["jth"]), key=lambda e: e["jth"], default=None)
        if best_hash:
            print(f"\n    Best hashrate (errors under 3%): {best_hash['hash']:.1f} GH/s "
                  f"at {best_hash['freq']:.0f} MHz / {best_hash['volt']:.0f} mV")
        if best_jth:
            print(f"    Best efficiency:                 {best_jth['jth']:.2f} J/TH "
                  f"at {best_jth['freq']:.0f} MHz / {best_jth['volt']:.0f} mV")
        if (best_hash and best_jth and best_hash["hash"] and best_jth["hash"]
                and (best_hash["freq"], best_hash["volt"]) != (best_jth["freq"], best_jth["volt"])):
            loss = 100.0 * (1 - best_jth["hash"] / best_hash["hash"])
            gain = (100.0 * (1 - best_jth["jth"] / best_hash["jth"])
                    if best_hash["jth"] else 0.0)
            print(f"    Efficiency mode costs {loss:.1f}% of hashrate "
                  f"to save {gain:.1f}% of J/TH.")

    measured = settle_times(rows)
    if measured:
        print(f"\n  Settling, measured over {len(measured)} setting changes:")
        print(f"    median {statistics.median(measured):.0f}s, "
              f"p90 {percentile(measured, 0.9):.0f}s, max {max(measured):.0f}s")

    spreads = jth_noise(buckets)
    if spreads:
        p90 = percentile(spreads, 0.9)
        print(f"\n  J/TH noise at a fixed setting: median "
              f"{100 * statistics.median(spreads):.2f}%, p90 {100 * p90:.2f}%")

    return {"ip": ip, "counts": counts, "considered": considered,
            "rows": rows, "settle": measured, "noise": spreads,
            "points": buckets}


def suggest(summary):
    """Config changes the data actually supports. Suggestions, not edits."""
    out = []
    ip, counts, considered = summary["ip"], summary["counts"], summary["considered"]
    rows = summary["rows"]

    def share(name):
        return pct(counts.get(name, 0), considered)

    if considered:
        if share("VR temperature") > 20 and share("temperature") < 20:
            out.append(f"{ip}: VR temperature is the binding limit "
                       f"{share('VR temperature'):.0f}% of the time while the core "
                       f"temp ceiling is barely touched. Raise max_vr_temp - at a "
                       f"setting the board already idles at, it can only ratchet down.")
        if share("max frequency") > 40:
            freqs = [_f(r.get("max_freq")) for r in rows]
            top = max([f for f in freqs if f], default=None)
            out.append(f"{ip}: pinned at max_freq {share('max frequency'):.0f}% of the "
                       f"time with headroom elsewhere - raise max_freq"
                       + (f" above {top:.0f}." if top else "."))
        # Sitting below every ceiling is the whole point in efficiency mode, so
        # this is only a finding for a miner that was told to chase hashrate.
        max_hash_share = pct(sum(1 for r in rows if r.get("mode") == "max_hash"), len(rows))
        if share("nothing (free to climb)") > 60 and max_hash_share > 50:
            out.append(f"{ip}: on Max Hashrate but nothing was limiting it "
                       f"{share('nothing (free to climb)'):.0f}% of the time, so it is "
                       f"leaving performance on the table. Check min_freq/max_freq and "
                       f"min_volt/max_volt aren't boxing it in.")
        if share("error rate") > 10:
            out.append(f"{ip}: over the error ceiling {share('error rate'):.0f}% of the "
                       f"time - this chip wants more voltage or less frequency.")
        if share("power") > 20:
            out.append(f"{ip}: the power ceiling bound {share('power'):.0f}% of the time. "
                       f"If you are not power constrained, clear max_watts and let "
                       f"temperature decide.")

    if summary["settle"]:
        p90 = percentile(summary["settle"], 0.9)
        out.append(f"{ip}: settle_interval {p90:.0f} would cover 90% of measured "
                   f"settling (median {statistics.median(summary['settle']):.0f}s).")
    if summary["noise"]:
        floor = percentile(summary["noise"], 0.9)
        out.append(f"{ip}: efficiency_deadband {max(0.01, round(floor * 2, 3))} "
                   f"sits clear of the {100 * floor:.2f}% J/TH noise floor.")

    errors = [v for v in (_f(r.get("error_percentage")) for r in rows) if v is not None]
    if len(errors) > 20:
        p95 = percentile(errors, 0.95)
        # Three times the observed p95, so normal operation never trips it, but
        # only worth saying when that lands well under the global 3.0.
        if p95 is not None and p95 * 3 < 2.0:
            ceiling = max(0.2, round(p95 * 3, 1))
            out.append(f"{ip}: errors stayed under {p95:.2f}% (p95), so a per-miner "
                       f"max_error_percent of {ceiling} would catch trouble far "
                       f"earlier than the global 3.0.")
    return out


PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _config():
    try:
        with open(os.path.join(PROJECT, os.environ.get("MINER_CONFIG") or "config.json"),
                  encoding="utf-8") as file:
            config = json.load(file)
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def log_directory():
    """The folder set in the program's settings."""
    return os.path.join(PROJECT, _config().get("data_log_dir") or "logs")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="CSV files (default: all in the log folder)")
    parser.add_argument("--days", type=float, default=None,
                        help="only rows from the last N days")
    parser.add_argument("--ip", default=None, help="limit to one miner")
    parser.add_argument("--dir", default=log_directory(),
                        help="log folder (default: the one chosen in Settings)")
    args = parser.parse_args()

    paths = args.paths or sorted(glob.glob(os.path.join(args.dir, "miner_log_*.csv")))
    if not paths:
        print(f"No logs found in {args.dir}. Is data_log_enabled on?")
        return 1

    since = datetime.now() - timedelta(days=args.days) if args.days else None
    rows = load_rows(paths, since=since, only_ip=args.ip)
    if not rows:
        print("No rows matched.")
        return 1

    print(f"\nRead {len(rows)} rows from {len(paths)} file(s).")
    by_ip = defaultdict(list)
    for row in rows:
        by_ip[row.get("ip") or "?"].append(row)

    suggestions = []
    bitaxes = miners_with_errors_included()
    for ip in sorted(by_ip):
        print()
        suggestions += suggest(report_miner(ip, by_ip[ip], ip in bitaxes))
    suggestions += report_outages(by_ip)

    print("\n" + "=" * 78)
    print("Suggested config changes")
    print("=" * 78)
    if suggestions:
        for line in suggestions:
            print(f"  - {line}")
    else:
        print("  Nothing stands out. Either everything is well tuned or there "
              "isn't enough data yet - a full day is about right.")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
