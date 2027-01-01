"""Live graph of every miner's clock speed or another value, beside the adjustments list.

One smooth line per miner over the last hour, day, week or month. Pointing at it
shows the values at that moment, and clicking a name hides that miner. A line is dashed
while the miner's goal is Best Efficiency, and solid otherwise. The readings are
kept by readings.py.
"""
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime

import theme
from autotune import hashrate_text
from readings import DASHED, FIRST, GOALS, HOUR, VALUES, VIEWS, Readings

DASH = (5, 3)

# One color per miner, light and dark. Chosen to stay apart for color-blind
# viewers too, the first five especially. Any miner after the eighth is gray.
COLORS = (("#1f6fd0", "#338ced"), ("#5c9a00", "#99c400"), ("#9c3a10", "#7fd4ff"),
          ("#d0408a", "#e24d8b"), ("#e0a800", "#ffe93b"), ("#00a08c", "#e76624"),
          ("#6a4ce2", "#9887ef"), ("#777777", "#c9c9c9"))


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


def title(value, unit=""):
    """What a graph shows. A hashrate's unit is only known once it is drawn."""
    unit = unit or ("" if value.unit == "GH/s" else value.unit)
    return f"{value.label} ({unit})" if unit else value.label


def _value_text(number, value):
    if value.unit == "GH/s":
        return hashrate_text(number, value.decimals)
    return f"{number:.{value.decimals}f} {value.unit}"


class AdjustGraph(Readings, tk.Canvas):
    def __init__(self, parent, colors, miners):
        """`colors` is the window's Theme; `miners()` lists (ip, nickname) in order."""
        Readings.__init__(self)
        tk.Canvas.__init__(self, parent, bg="white", width=1, height=1, borderwidth=0,
                           highlightthickness=1, highlightbackground="#c8c8c8")
        self._colors, self._miners = colors, miners
        self.unit = ""          # of a hashrate's scale; the other values have only one
        self._drawn = []        # (ip, points) of the lines on screen
        self._order = {}        # ip -> its color, kept when other miners are removed
        self._hidden = set()
        self._legend = []       # (left, top, right, bottom, ip) of each name
        self._plot = None       # (left, top, right, bottom)
        self._pointer = None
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

    def show(self, name):
        """Switch to the view with this name; unknown names are ignored."""
        self.view = next((view for view in VIEWS if view.name == name), self.view)
        self.draw()

    def show_value(self, name):
        """Switch to the value with this name; unknown names are ignored."""
        self.value = next((value for value in VALUES if value.name == name), self.value)
        self.unit = ""
        self.draw()

    # -- drawing ----------------------------------------------------------

    def draw(self):
        self.delete("all")
        self.refresh_history()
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
        size, decimals = 1, 0 if step >= 1 else 1
        if self.value.unit == "GH/s":
            unit = "TH/s" if highest >= 1000 else "GH/s"
            if unit == "TH/s":
                size, decimals = 1000, len(f"{step / 1000:g}".partition(".")[2])
            if unit != self.unit:
                self.unit = unit
                self.event_generate("<<UnitChanged>>")
        ticks = [(number * step, f"{number * step / size:.{decimals}f}")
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

    def _x(self, when):
        left, _, right, _ = self._plot
        return left + (1 - (self._now - when) / self.view.span) * (right - left)

    # -- pointing and clicking --------------------------------------------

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
            cells = [_value_text(number, unit) if number is not None else ""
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
