"""The readings behind the graphs, for the desktop window and for the web page.

Past readings come from the tuner's data log. Its daily files are deleted after two
weeks, so each finished day is also boiled down to ten-minute averages in
clock_history.csv, which is what the longer views are drawn from.
"""
import bisect
import csv
import glob
import os
import threading
import time
from collections import namedtuple
from datetime import datetime, timedelta

from autotune import efficiency_jth, read_hashrate, resolve_tune_mode

HOUR, DAY = 3600, 86400
# step: seconds between the points a line is drawn through; mark: between circles
# and time labels; offset: where in the day those start; label: how they're written.
View = namedtuple("View", "name span step mark offset label")
VIEWS = (View("Hour", HOUR, 120, 600, 0, "%I:%M %p"),
         View("Day", DAY, HOUR // 2, 3 * HOUR, 0, "%I %p"),
         View("Week", 7 * DAY, 3 * HOUR, DAY, 12 * HOUR, "%a %d"),
         View("Month", 30 * DAY, DAY, DAY, 12 * HOUR, "%b %d"))

# column: its name in the data log; name: its column in the history file; spread:
# the smallest range the graph is stretched over, so that noise doesn't look like news.
Value = namedtuple("Value", "label unit column name decimals spread")
VALUES = (Value("Clock Speed", "MHz", "frequency", "clock", 0, 40),
          Value("Voltage", "mV", "core_voltage", "voltage", 0, 40),
          Value("Temperature", "\u00b0C", "temp", "temp", 1, 6),
          Value("VR Temperature", "\u00b0C", "vr_temp", "vr_temp", 1, 6),
          Value("Hash Rate", "GH/s", "hashrate_1m", "hashrate", 0, 200),
          Value("Power", "W", "power", "power", 1, 6),
          Value("Efficiency", "J/TH", "jth", "efficiency", 2, 2),
          Value("Errors", "%", "error_percentage", "errors", 2, 1))
SETTINGS = 2            # the first two are what the tuner sets; the rest is measured
FIRST = 2               # where the values start in a run
# A run is [first seen, last seen, *VALUES, goal]: readings in a row that were the same.
GOALS = {"max_hash": "Max Hashrate", "efficiency": "Best Efficiency"}   # as in the log
DASHED = "efficiency"

# What the enabled miners do together. hashrate in GH/s and watts are None without readings.
Totals = namedtuple("Totals", "miners enabled hashrate watts")

GAP = 150               # no reading for longer than this leaves a hole in the line
KEEP = 25 * HOUR        # exact readings are kept this long; older ones are averages
HISTORY_FILE = "clock_history.csv"
HISTORY_DAYS = 40
BUCKET = 600            # seconds averaged into one row of the history
THIN = 15               # seconds between live readings kept while no setting changes


def totals(miners, live):
    """The row below the miner table. live: address -> (hashrate, watts) of those that answer."""
    enabled = [miner["ip"] for miner in miners if miner.get("enabled")]
    found = [live[ip] for ip in enabled if ip in live]
    return Totals(len(miners), len(enabled),
                  sum(hashrate or 0 for hashrate, _ in found) if found else None,
                  sum(watts or 0 for _, watts in found) if found else None)


def _number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None             # not every miner reports every value


def _read_day(directory, day, start, end):
    """One day's [time, ip, *VALUES, goal] from the data log, between two times."""
    rows = []
    for path in glob.glob(os.path.join(directory, f"miner_log_{day:%Y%m%d}*.csv")):
        try:
            with open(path, newline="", encoding="utf-8", errors="replace") as file:
                reader = csv.reader(file)
                header = next(reader, [])
                when, ip = header.index("timestamp"), header.index("ip")
                needed = [header.index(value.column) for value in VALUES[:SETTINGS]]
                # Logs from older versions can lack some of the measured values.
                columns = needed + [header.index(value.column) if value.column in header
                                    else None for value in VALUES[SETTINGS:]]
                goal = header.index("mode") if "mode" in header else None
                for row in reader:
                    try:
                        at = datetime.fromisoformat(row[when]).timestamp()
                        if start <= at <= end:
                            values = [None if column is None else _number(row[column])
                                      for column in columns]
                            if None not in values[:SETTINGS]:
                                mode = None if goal is None else row[goal]
                                rows.append([at, row[ip], *values,
                                             mode if mode in GOALS else None])
                    except (IndexError, ValueError):
                        continue    # a line cut in half
        except (OSError, ValueError, csv.Error):
            continue                # unreadable, or without these columns
    return rows


def read_log(directory, now, span=HOUR):
    """The last `span` seconds of [time, ip, *VALUES, goal] from the data log, in order."""
    day, rows = datetime.fromtimestamp(now - span).date(), []
    while day <= datetime.fromtimestamp(now).date():
        rows += _read_day(directory, day, now - span, now)
        day += timedelta(days=1)
    return sorted(rows, key=lambda row: row[:2])


def add_reading(runs, when, values):
    """Add [*VALUES, goal] to a miner's runs.

    Unchanged readings only lengthen the last run.
    """
    if runs and when < runs[-1][1]:
        return
    if runs and when - runs[-1][1] <= GAP:
        runs[-1][1] = when          # the old values held until these were seen
        if runs[-1][FIRST:] == values:
            return
    runs.append([when, when, *values])


def total(runs, start, end, columns):
    """Sums for averaging some columns between two times.

    Returns the seconds with readings, then [seconds, sum] for each column,
    because a value can be missing while others are there.
    """
    seconds, sums = 0, [[0, 0] for _ in columns]
    index = max(0, bisect.bisect_right(runs, start, key=lambda run: run[0]) - 1)
    while index < len(runs) and runs[index][0] < end:
        run = runs[index]
        held = min(run[1], end) - max(run[0], start)
        if held > 0:
            seconds += held
            for column, entry in zip(columns, sums):
                if run[column] is not None:
                    entry[0] += held
                    entry[1] += held * run[column]
        index += 1
    return seconds, sums


def main_goal(runs, start, end):
    """The goal a miner had for most of the time between two times."""
    held = dict.fromkeys(GOALS, 0)
    index = max(0, bisect.bisect_right(runs, start, key=lambda run: run[0]) - 1)
    while index < len(runs) and runs[index][0] < end:
        first, last, *_, goal = runs[index]
        if goal:
            held[goal] += max(0, min(last, end) - max(first, start))
        index += 1
    goal = max(held, key=held.get)
    return goal if held[goal] else None


def update_history(directory, now):
    """Average any finished days that aren't in the history yet, and return it all.

    The result is (runs by ip, the time up to which it is complete).
    """
    path = os.path.join(directory, HISTORY_FILE)
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    oldest = (today - timedelta(days=HISTORY_DAYS)).timestamp()
    header = ["start", "ip", "seconds", *(value.name for value in VALUES), "goal"]
    days, changed, complete = {}, False, True
    try:
        with open(path, newline="", encoding="utf-8") as file:
            reader = csv.DictReader(file)
            complete = reader.fieldnames == header      # else it's from an older version
            for row in reader:
                try:
                    start = datetime.fromisoformat(row["start"])
                    values = [_number(row.get(value.name)) for value in VALUES]
                    goal = row.get("goal")
                    if start.timestamp() < oldest:
                        changed = True
                    elif None not in values[:SETTINGS]:
                        days.setdefault(start.date(), []).append(
                            [start.timestamp(), row["ip"], int(row["seconds"]), *values,
                             goal if goal in GOALS else None])
                except (KeyError, TypeError, ValueError):
                    continue
    except OSError:
        pass

    columns = range(FIRST, FIRST + len(VALUES))
    for age in range(HISTORY_DAYS, 0, -1):
        start = today - timedelta(days=age)
        if start.date() in days and complete:
            continue
        end = (start + timedelta(days=1)).timestamp()
        miners, rows = {}, []
        for at, ip, *values in sorted(_read_day(directory, start.date(), start.timestamp(), end),
                                      key=lambda row: row[:2]):
            add_reading(miners.setdefault(ip, []), at, values)
        for ip, runs in miners.items():
            at = start.timestamp()
            while at < end:
                seconds, sums = total(runs, at, at + BUCKET, columns)
                if seconds >= 1:
                    rows.append([at, ip, round(seconds),
                                 *(round(entry[1] / entry[0], value.decimals + 1)
                                   if entry[0] else None
                                   for entry, value in zip(sums, VALUES)),
                                 main_goal(runs, at, at + BUCKET)])
                at += BUCKET
        if rows:            # without a log, what an older version saved is kept
            days[start.date()] = rows
            changed = True

    rows = sorted((row for day in days.values() for row in day), key=lambda row: row[:2])
    if rows and (changed or not complete):
        temporary = f"{path}.{os.getpid()}.tmp"
        try:
            with open(temporary, "w", newline="", encoding="utf-8") as file:
                writer = csv.writer(file)
                writer.writerow(header)
                writer.writerows((datetime.fromtimestamp(row[0]).isoformat(), *row[1:])
                                 for row in rows)
            os.replace(temporary, path)
        except OSError as error:
            print(f"Could not save the graph history: {error}")
    history = {}
    for start, ip, seconds, *values in rows:
        history.setdefault(ip, []).append([start, start + seconds, *values])
    return history, today.timestamp()


def from_miner(info, config, ip):
    """A miner's answer as a reading for Readings.add."""
    entry = next((miner for miner in config.get("miners", []) if miner.get("ip") == ip), {})
    only_watched = not entry.get("firmware_autotune", True) and not entry.get("app_autotune")
    hashrate = read_hashrate(info, config)
    return {"frequency": info.get("frequency"), "core_voltage": info.get("coreVoltage"),
            "temp": info.get("temp"), "vr_temp": info.get("vrTemp"),
            "hashrate_1m": hashrate, "power": info.get("power"),
            "jth": efficiency_jth(info.get("power", 0) or 0, hashrate),
            "error_percentage": info.get("errorPercentage"),
            "mode": None if only_watched else resolve_tune_mode(config, ip)}


class Readings:
    """Every miner's readings, and what a graph of one value over one view shows of them."""

    def __init__(self):
        self.view = VIEWS[0]
        self.value = VALUES[0]
        self._runs = {}         # ip -> its runs
        self._history = ({}, 0)     # the same as averages, and how far they reach
        self._history_day = None    # the day that was last brought up to date
        self._directory = None
        self.history_lock = threading.Lock()    # held while its file is used or moved
        self._now = time.time()

    def load(self, directory):
        """Read back the last day now, and the rest in the background."""
        self._directory = directory
        for when, ip, *values in read_log(directory, time.time(), KEEP):
            add_reading(self._runs.setdefault(ip, []), when, values)
        self.refresh_history()

    def moved(self, directory):
        """The logs are in another folder now, which may have had some already."""
        self._directory = directory
        self._history_day = None
        self.refresh_history()

    def refresh_history(self):
        """Once a day: add the day that just ended to the history."""
        today = datetime.now().date()
        if not self._directory or today == self._history_day:
            return
        self._history_day = today

        def work():     # touches no part of the window, so any thread may do it
            with self.history_lock:
                self._history = update_history(self._directory, time.time())

        threading.Thread(target=work, daemon=True).start()

    def chart(self, view, value):
        """These readings now, for another view and value. Any thread may ask for them."""
        other = Readings()
        other.view = next((each for each in VIEWS if each.name == view), other.view)
        other.value = next((each for each in VALUES if each.name == value), other.value)
        other._runs = {ip: list(runs) for ip, runs in list(self._runs.items())}
        other._history = self._history
        return other

    def drawing(self, ips):
        """All that a page needs to draw this graph of these miners. Times are in seconds."""
        columns = self._columns()
        units = [VALUES[column - FIRST] for column in columns]

        def rounded(values):
            return [None if value is None else round(value, unit.decimals)
                    for value, unit in zip(values, units)]

        miners = {}
        for ip in ips:
            lines = self._lines(ip)
            hour = self.view.span == HOUR
            miners[ip] = {
                "lines": [[[when, value] for when, value, _ in line] for line in lines],
                # Where the line turns dashed or solid.
                "styles": self._style_changes(ip, lines),
                # What to show at the pointer: [from, to, value, value beside it, goal].
                "values": [[run[0], run[1], *rounded(run[column] for column in columns), run[-1]]
                           for run in self._recent(ip)] if hour else
                          [[when, when, *rounded(found), self._goal_at(ip, when)]
                           for line in lines for when, *found in line]}
        view = self.view
        steps = [] if view.span == HOUR else [
            [when, self._period(when)] for when, _ in self._moments(view.step,
                                                                    view.offset % view.step)]
        return {"now": self._now, "span": view.span, "exact": self._exact(),
                "spread": self.value.spread, "decimals": self.value.decimals,
                "units": [[unit.unit, unit.decimals] for unit in units],
                "marks": [[when, number, datetime.fromtimestamp(when).strftime(view.label)
                           .lstrip("0")] for when, number in self._moments(view.mark, view.offset)],
                "steps": steps, "miners": miners}

    def add(self, ip, readings, when=None):
        """Record one reading: a dictionary with the data log's column names."""
        goal = readings.get("mode")
        when = when or time.time()
        values = [_number(readings.get(value.column)) for value in VALUES]
        if None in values[:SETTINGS]:
            return
        values.append(goal if goal in GOALS else None)
        runs = self._runs.setdefault(ip, [])
        if (runs and 0 <= when - runs[-1][0] < THIN
                and runs[-1][FIRST:FIRST + SETTINGS] == values[:SETTINGS]
                and runs[-1][-1] == values[-1]):
            runs[-1][1] = max(when, runs[-1][1])
            return
        add_reading(runs, when, values)
        while runs[0][1] < when - KEEP:
            runs.pop(0)

    def _moments(self, step, offset=0):
        """Every (time, running number) at a round local time that is in view."""
        start = datetime.fromtimestamp(self._now - self.view.span)
        at = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(seconds=offset)
        if at > start:
            at -= timedelta(days=1)
        number = int((at - datetime(2000, 1, 1)).total_seconds()) // step
        found = []
        while (when := at.timestamp()) <= self._now:
            if when >= self._now - self.view.span:
                found.append((when, number))
            at += timedelta(seconds=step)
            number += 1
        return found

    def _exact(self):
        """Whether the hour is drawn from single readings; measurements are too jumpy."""
        return VALUES.index(self.value) < SETTINGS

    def _columns(self):
        """Where the chosen value and the one shown beside it are in a run."""
        chosen = VALUES.index(self.value)
        return FIRST + chosen, FIRST + (0 if chosen else 1)

    def _lines(self, ip):
        """The (time, value, value beside it) points to join up, split at any holes."""
        step = self.view.step
        lines = []
        if self.view.span > HOUR:       # averages of the time around each point
            moments = [when for when, _ in self._moments(step, self.view.offset % step)]
            self._join(lines, ((when, self._average(ip, when - step / 2, when + step / 2))
                               for when in moments))
            return lines

        pieces = []
        for run in self._recent(ip):
            if not pieces or run[0] > pieces[-1][-1][1]:
                pieces.append([])
            pieces[-1].append(run)
        columns = self._columns()
        for piece in pieces:
            start, end = max(piece[0][0], self._now - HOUR), piece[-1][1]
            times = dict.fromkeys((start, *(when for when, _ in self._moments(step)
                                            if start + step / 3 < when < end - step / 3), end))
            if self._exact():
                lines.append([(when, *(self._run_at(piece, when)[column] for column in columns))
                              for when in times])
            else:
                self._join(lines, ((when, self._mean([total(piece, when - step / 2,
                                                            when + step / 2, columns)], 0))
                                   for when in times))
        return lines

    @staticmethod
    def _join(lines, points):
        """Add these (time, values or None) to the lines, with a new one after each hole."""
        line = []
        for when, values in points:
            if values:
                line.append((when, *values))
            elif line:
                lines.append(line)
                line = []
        if line:
            lines.append(line)

    @staticmethod
    def _mean(parts, least):
        """Averages out of total()'s sums, or None with too little of the first value."""
        means = []
        for sums in zip(*(sums for _, sums in parts)):
            seconds = sum(entry[0] for entry in sums)
            if not means and seconds <= least:
                return None
            means.append(sum(entry[1] for entry in sums) / seconds if seconds else None)
        return means

    def _sources(self, ip):
        """A miner's history, and the time from which its exact readings take over."""
        history, reach = self._history
        runs = self._runs.get(ip)
        return history.get(ip, []), min(reach, runs[0][0]) if runs else reach

    def _average(self, ip, start, end):
        """Averages from the exact readings, and from the history before those."""
        history, reach = self._sources(ip)
        columns = self._columns()
        # Leave out a ten-minute average that includes some of the exact readings.
        index = bisect.bisect_right(history, reach - BUCKET, key=lambda run: run[0])
        until = min(reach, history[index][0]) if index < len(history) else reach
        return self._mean([total(history, start, min(end, until), columns),
                           total(self._runs.get(ip, []), max(start, reach), end, columns)], 60)

    def _goal_at(self, ip, when):
        """A miner's goal at a time, or the last one seen before it."""
        history, reach = self._sources(ip)
        runs = history if when < reach else self._runs.get(ip, [])
        index = bisect.bisect_right(runs, when, key=lambda run: run[0]) - 1
        return runs[index][-1] if index >= 0 else None

    def _style_changes(self, ip, lines):
        """[(time, whether the line is dashed from there on), ...] for a miner's lines."""
        if not lines:
            return []
        start, end = lines[0][0][0], lines[-1][-1][0]
        history, reach = self._sources(ip)
        found = [(start, self._goal_at(ip, start) == DASHED)]
        for runs, first, last in ((history, start, min(end, reach)),
                                  (self._runs.get(ip, []), max(start, reach), end)):
            index = bisect.bisect_left(runs, first, key=lambda run: run[0])
            while index < len(runs) and runs[index][0] <= last:
                dashed = runs[index][-1] == DASHED
                if dashed != found[-1][1]:
                    found.append((runs[index][0], dashed))
                index += 1
        return found

    def _recent(self, ip):
        runs = self._runs.get(ip, [])
        return runs[bisect.bisect_left(runs, self._now - HOUR, key=lambda run: run[1]):]

    @staticmethod
    def _run_at(runs, when):
        """The run a moment falls in, or None where there were no readings."""
        index = bisect.bisect_right(runs, when, key=lambda run: run[0]) - 1
        return runs[index] if index >= 0 and when <= runs[index][1] else None

    def _period(self, when):
        """The stretch of time a point in the longer views is the average of."""
        first, last = (datetime.fromtimestamp(when + side * self.view.step / 2)
                       for side in (-1, 1))
        if self.view.step >= DAY:
            return f"{first:%a %b %d}, average"
        first_text, last_text = (at.strftime("%I:%M %p").lstrip("0") for at in (first, last))
        return f"{first:%a} {first_text} \u2013 {last_text}, average"
