"""Live graph of every miner's clock speed or another value, beside the adjustments list.

One smooth line per miner over the last hour, day, week or month. Pointing at it
shows the values at that moment, and clicking a name hides that miner. A line is dashed
while the miner's goal is Best Efficiency, and solid otherwise. Past
readings come from the tuner's data log. Its daily files are deleted after two
weeks, so each finished day is also boiled down to ten-minute averages in
clock_history.csv, which is what the longer views are drawn from.
"""
import bisect
import csv
import glob
import os
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import namedtuple
from datetime import datetime, timedelta

import theme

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
DASH = (5, 3)

GAP = 150               # no reading for longer than this leaves a hole in the line
KEEP = 25 * HOUR        # exact readings are kept this long; older ones are averages
HISTORY_FILE = "clock_history.csv"
HISTORY_DAYS = 40
BUCKET = 600            # seconds averaged into one row of the history
THIN = 15               # seconds between live readings kept while no setting changes

# One color per miner, light and dark. Chosen to stay apart for color-blind
# viewers too, the first five especially. Any miner after the eighth is gray.
COLORS = (("#1f6fd0", "#338ced"), ("#5c9a00", "#99c400"), ("#9c3a10", "#7fd4ff"),
          ("#d0408a", "#e24d8b"), ("#e0a800", "#ffe93b"), ("#00a08c", "#e76624"),
          ("#6a4ce2", "#9887ef"), ("#777777", "#c9c9c9"))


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


def smooth(points, spacing=5):
    """A curve through `points` that never swings past the values it joins.

    Ordinary smoothing overshoots, which would show values that never were.
    """
    if len(points) < 3:
        return points
    slopes = [(b[1] - a[1]) / (b[0] - a[0]) for a, b in zip(points, points[1:])]
    tangents = [slopes[0]]
    for before, after in zip(slopes, slopes[1:]):
        flat = before * after <= 0
        tangents.append(0 if flat else 2 * before * after / (before + after))
    tangents.append(slopes[-1])
    curve = [points[0]]
    for (x0, y0), (x1, y1), m0, m1 in zip(points, points[1:], tangents, tangents[1:]):
        width = x1 - x0
        steps = max(1, int(width / spacing))
        for step in range(1, steps + 1):
            t = step / steps
            curve.append((x0 + t * width,
                          (2 * t ** 3 - 3 * t ** 2 + 1) * y0 + (3 * t ** 2 - 2 * t ** 3) * y1
                          + ((t ** 3 - 2 * t ** 2 + t) * m0 + (t ** 3 - t ** 2) * m1) * width))
    return curve


class AdjustGraph(tk.Canvas):
    def __init__(self, parent, colors, miners):
        """`colors` is the window's Theme; `miners()` lists (ip, nickname) in order."""
        super().__init__(parent, bg="white", width=1, height=1, borderwidth=0,
                         highlightthickness=1, highlightbackground="#c8c8c8")
        self._colors, self._miners = colors, miners
        self.view = VIEWS[0]
        self.value = VALUES[0]
        self._runs = {}         # ip -> its runs
        self._history = ({}, 0)     # the same as averages, and how far they reach
        self._history_day = None    # the day that was last brought up to date
        self._directory = None
        self.history_lock = threading.Lock()    # held while its file is used or moved
        self._drawn = []        # (ip, points) of the lines on screen
        self._order = {}        # ip -> its color, kept when other miners are removed
        self._hidden = set()
        self._legend = []       # (left, top, right, bottom, ip) of each name
        self._plot = None       # (left, top, right, bottom)
        self._pointer = None
        self._now = time.time()
        self._font = tkfont.Font(font=("Arial", 8))
        self._line = self._font.metrics("linespace")
        # Belongs to the window, so it isn't cut off when this section is short.
        self._tip = tk.Canvas(self.winfo_toplevel(), bg="white", width=1, height=1,
                              highlightthickness=1, highlightbackground="#c8c8c8")
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<<ThemeChanged>>", lambda e: self.draw())
        self.bind("<Motion>", self._point_at)
        self.bind("<Leave>", self._point_at)
        self.bind("<Button-1>", self._click)

    def load(self, directory):
        """Read back the last day now, and the rest in the background."""
        self._directory = directory
        for when, ip, *values in read_log(directory, time.time(), KEEP):
            add_reading(self._runs.setdefault(ip, []), when, values)
        self._refresh_history()

    def moved(self, directory):
        """The logs are in another folder now, which may have had some already."""
        self._directory = directory
        self._history_day = None
        self._refresh_history()

    def _refresh_history(self):
        """Once a day: add the day that just ended to the history."""
        today = datetime.now().date()
        if not self._directory or today == self._history_day:
            return
        self._history_day = today

        def work():     # touches no part of the window, so any thread may do it
            with self.history_lock:
                self._history = update_history(self._directory, time.time())

        threading.Thread(target=work, daemon=True).start()

    def show(self, name):
        """Switch to the view with this name; unknown names are ignored."""
        self.view = next((view for view in VIEWS if view.name == name), self.view)
        self.draw()

    def show_value(self, name):
        """Switch to the value with this name; unknown names are ignored."""
        self.value = next((value for value in VALUES if value.name == name), self.value)
        self.draw()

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

    # -- drawing ----------------------------------------------------------

    def draw(self):
        self.delete("all")
        self._refresh_history()
        self._legend, self._plot, self._drawn = [], None, []
        width, height = self.winfo_width(), self.winfo_height()
        miners = self._miners()
        for ip, _ in miners:
            self._order.setdefault(ip, len(self._order))
        if miners and width >= 120 and height >= 30:
            self._now = time.time()
            self._draw_chart(miners, width, height)
        self._show_tip()

    def _draw_chart(self, miners, width, height):
        dark = self._colors.dark
        faint = theme.FAINT if dark else "#666666"
        shown = [(ip, self._lines(ip)) for ip, _ in miners if ip not in self._hidden]
        changes = {ip: self._style_changes(ip, lines) for ip, lines in shown}
        dashes = any(dashed for found in changes.values() for _, dashed in found)
        top = self._draw_legend(miners, width, dashes) + 6
        bottom = height - self._line - 10
        values = [point[1] for _, lines in shown for line in lines for point in line]
        if self.view.span == HOUR and self._exact():    # room for those between two points
            column = self._columns()[0]
            values += [run[column] for ip, _ in shown for run in self._recent(ip)]
        if bottom - top < 12:
            return
        if not values:
            self.create_text(width / 2, (top + bottom) / 2, text="No readings yet",
                             font=self._font, fill=faint)
            return

        # Lines at round numbers, as many as fit.
        lowest, highest = min(values), max(values)
        spare = max(0, self.value.spread - (highest - lowest)) / 2
        low, high = lowest - spare, highest + spare
        if lowest >= 0 > low:
            low, high = 0, high - low
        room = max(1, (bottom - top) // 24)
        steps = [size * 10 ** power for power in range(-1, 5) for size in (1, 2, 5)]
        step = next((step for step in steps if (high - low) / step <= room
                     and (step >= 1 or self.value.decimals)), steps[-1])
        first, last = int(low // step), int(-(-high // step))
        low, high = first * step, last * step
        ticks = [(number * step, f"{number * step:.{0 if step >= 1 else 1}f}")
                 for number in range(first, last + 1)]
        left = max(self._font.measure(text) for _, text in ticks) + 14
        right = width - 14
        self._plot = (left, top, right, bottom)

        def y_of(value):
            return bottom - (value - low) / (high - low) * (bottom - top)

        for value, text in ticks:
            y = y_of(value)
            self.create_line(left, y, right, y, fill="#3d3d3d" if dark else "#e4e4e4")
            self.create_text(left - 6, y, text=text, anchor="e", font=self._font, fill=faint)

        view = self.view
        marks = self._moments(view.mark, view.offset)
        texts = [datetime.fromtimestamp(when).strftime(view.label).lstrip("0")
                 for when, _ in marks]
        room = (right - left) * view.mark / view.span
        every = 1
        while room * every < max(map(self._font.measure, texts), default=0) + 12:
            every += 1
        for (when, number), text in zip(marks, texts):
            if number % every == 0:
                x, half = self._x(when), self._font.measure(text) / 2
                self.create_line(x, bottom, x, bottom + 4, fill=faint)
                self.create_text(max(half + 2, min(width - half - 2, x)), bottom + 7,
                                 text=text, anchor="n", font=self._font, fill=faint)

        circles = {when for when, _ in marks}
        for ip, lines in shown:
            self._draw_miner(lines, changes[ip], circles, self._color(ip), y_of)
        self._drawn = [(ip, [point for line in lines for point in line]) for ip, lines in shown]

    def _draw_legend(self, miners, width, dashes):
        """The miners' names in centered rows. Returns where the rows end.

        With dashed lines in view, what the two line styles mean comes last.
        """
        text = theme.TEXT if self._colors.dark else "black"
        faint = "#5c5c5c" if self._colors.dark else "#b0b0b0"
        muted = theme.FAINT if self._colors.dark else "#666666"
        items = [(ip, name, *((faint, faint) if ip in self._hidden else (self._color(ip), text)),
                  ()) for ip, name in miners]
        if dashes:
            items += [(None, label, muted, muted, DASH if goal == DASHED else ())
                      for goal, label in GOALS.items()]
        rows, used = [[]], 0
        for item in items:
            size = 18 + self._font.measure(item[1])
            if rows[-1] and used + 14 + size > width - 16:
                rows.append([])
            used = size if not rows[-1] else used + 14 + size
            rows[-1].append((*item, size))
        top = 5
        for row in rows:
            x = (width - sum(item[-1] for item in row) - 14 * (len(row) - 1)) / 2
            for ip, name, color, ink, dash, size in row:
                middle = top + self._line / 2
                self.create_line(x, middle, x + 14, middle, fill=color, dash=dash,
                                 width=3 if ip else 2)
                self.create_text(x + 18, top, text=name, anchor="nw", font=self._font, fill=ink)
                if ip:
                    self._legend.append((x, top - 2, x + size, top + self._line + 2, ip))
                x += size + 14
            top += self._line + 3
        return top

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

    def _draw_miner(self, lines, changes, circles, color, y_of):
        dots = []
        for line in lines:
            points = [(self._x(when), y_of(value)) for when, value, _ in line]
            if len(points) > 1:
                self._draw_curve(smooth(points), changes, color)
            dots += [point for point, (when, *_) in zip(points, line) if when in circles]
            dots.append(points[-1])
        for x, y in dots:
            self.create_oval(x - 3.5, y - 3.5, x + 3.5, y + 3.5, outline=color, width=2,
                             fill=theme.BACKGROUND if self._colors.dark else "white")

    def _draw_curve(self, curve, changes, color):
        """Draw a curve in solid and dashed pieces, cut exactly where the goal changed."""
        cuts = [(self._x(when), dashed) for when, dashed in changes]
        dashed = next((style for x, style in reversed(cuts) if x <= curve[0][0]), cuts[0][1])
        cuts = [cut for cut in cuts if curve[0][0] < cut[0] < curve[-1][0]]
        piece = [curve[0]]

        def finish():
            if len(piece) > 1:
                self.create_line([value for point in piece for value in point],
                                 fill=color, width=2, dash=DASH if dashed else ())

        for before, after in zip(curve, curve[1:]):
            while cuts and cuts[0][0] <= after[0]:
                x, style = cuts.pop(0)
                share = (x - before[0]) / (after[0] - before[0])
                piece.append((x, before[1] + share * (after[1] - before[1])))
                finish()
                piece, dashed = [piece[-1]], style
            piece.append(after)
        finish()

    def _color(self, ip):
        return COLORS[min(self._order[ip], len(COLORS) - 1)][self._colors.dark]

    def _recent(self, ip):
        runs = self._runs.get(ip, [])
        return runs[bisect.bisect_left(runs, self._now - HOUR, key=lambda run: run[1]):]

    def _x(self, when):
        left, _, right, _ = self._plot
        return left + (1 - (self._now - when) / self.view.span) * (right - left)

    @staticmethod
    def _run_at(runs, when):
        """The run a moment falls in, or None where there were no readings."""
        index = bisect.bisect_right(runs, when, key=lambda run: run[0]) - 1
        return runs[index] if index >= 0 and when <= runs[index][1] else None

    # -- pointing and clicking --------------------------------------------

    def _period(self, when):
        """The stretch of time a point in the longer views is the average of."""
        first, last = (datetime.fromtimestamp(when + side * self.view.step / 2)
                       for side in (-1, 1))
        if self.view.step >= DAY:
            return f"{first:%a %b %d}, average"
        first_text, last_text = (at.strftime("%I:%M %p").lstrip("0") for at in (first, last))
        return f"{first:%a} {first_text} \u2013 {last_text}, average"

    def _name_at(self, x, y):
        return next((ip for left, top, right, bottom, ip in self._legend
                     if left <= x <= right and top <= y <= bottom), None)

    def _click(self, event):
        ip = self._name_at(event.x, event.y)
        if ip:
            self._hidden ^= {ip}
            self.draw()

    def _point_at(self, event):
        self._pointer = None if event.type == tk.EventType.Leave else (event.x, event.y)
        self.config(cursor="hand2" if self._pointer and self._name_at(*self._pointer) else "")
        self._show_tip()

    def _show_tip(self):
        """Every miner's value at the time under the pointer, its clock and its goal.

        The longer views show averages, so there it's for the nearest point.
        """
        self.delete("pointer")
        inside = False
        if self._pointer and self._plot:
            x, y = self._pointer
            left, top, right, bottom = self._plot
            inside = left <= x <= right and top <= y <= bottom
        if not inside:
            self._tip.place_forget()
            return
        dark = self._colors.dark
        text = theme.TEXT if dark else "black"
        faint = theme.FAINT if dark else "#666666"
        when = self._now - self.view.span * (right - x) / (right - left)
        title = datetime.fromtimestamp(when).strftime("%I:%M %p").lstrip("0")
        values, line_x = {}, x
        if self.view.span == HOUR:
            for ip, _ in self._drawn:
                run = self._run_at(self._recent(ip), when)
                values[ip] = run and [run[column] for column in self._columns()]
        else:
            when = min((at for at, _ in self._moments(self.view.step,
                                                      self.view.offset % self.view.step)),
                       key=lambda at: abs(at - when))
            line_x = self._x(when)
            title = self._period(when)
            for ip, points in self._drawn:
                values[ip] = next((point[1:] for point in points if point[0] == when), None)
        self.create_line(line_x, top, line_x, bottom, fill=faint, dash=(2, 2), tags="pointer")
        names = dict(self._miners())
        units = [VALUES[column - FIRST] for column in self._columns()]
        rows = []
        for ip, found in values.items():
            cells = [f"{number:.{unit.decimals}f} {unit.unit}" if number is not None else ""
                     for number, unit in zip(found or (None, None), units)]
            goal = GOALS.get(self._goal_at(ip, when), "") if found else ""
            rows.append((ip, names.get(ip, ip), cells[0] or "no reading", cells[1], goal))
        widths = [max((self._font.measure(row[column]) for row in rows), default=0)
                  for column in (1, 2, 3, 4)]
        goal_room = widths[3] + 12 if widths[3] else 0
        widths[0] = max(widths[0], self._font.measure(title) - 15 - 24 - goal_room
                        - widths[1] - widths[2])
        edges = [22, 22 + widths[0] + 12 + widths[1], 22 + sum(widths[:3]) + 24]
        edges.append(edges[2] + 12)
        tip, line = self._tip, self._line + 2
        tip.delete("all")
        width, height = edges[2] + goal_room + 8, line * (len(rows) + 1) + 8
        tip.config(width=width, height=height, bg=theme.FIELD if dark else "white",
                   highlightbackground=theme.LINE if dark else "#c8c8c8")
        tip.create_text(7, 5, text=title, anchor="nw", font=self._font, fill=faint)
        for index, (ip, *cells) in enumerate(rows, 1):
            y_row = 5 + index * line
            tip.create_line(7, y_row + line / 2 - 1, 17, y_row + line / 2 - 1, width=3,
                            fill=self._color(ip))
            for cell, edge, anchor in zip(cells, edges, ("nw", "ne", "ne", "nw")):
                tip.create_text(edge, y_row, text=cell, anchor=anchor, font=self._font, fill=text)

        window = self.winfo_toplevel()
        x += self.winfo_rootx() - window.winfo_rootx()
        y += self.winfo_rooty() - window.winfo_rooty()
        x = x + 14 if x + width + 20 < window.winfo_width() else x - width - 16
        tip.place(x=x, y=max(2, min(y - height / 2, window.winfo_height() - height - 6)))
        tip.tk.call("raise", tip)       # Canvas.lift() means something else
