"""The heat map's settings, kept in config.json under "heatmap". Only what differs
from the built-in values is saved.
"""
import re
from types import SimpleNamespace

import theme

# (key, title, table column)
COLUMNS = (("chip", "Temp", "Temp"), ("vr", "VR Temp", "VR Temp"),
           ("watts", "Watts", "Watts"), ("jth", "J/TH", "Efficiency J/TH"),
           ("freq", "Freq", "Frequency"), ("volt", "Volt", "Voltage mV"),
           ("errors", "Errors", "Errors"), ("firmware", "Firmware", "Firmware"))
NAMES = ("blue", "green", "yellow", "orange", "red")
# How far below red each color is, in the order of NAMES.
STEPS = {"temps": theme.DEGREE_STEPS,       # degrees
         "power": theme.PERCENT_STEPS,      # watts and J/TH: % below red
         "range": theme.EVEN_STEPS}         # clock, voltage, errors: % of the way from red to blue


def _part(settings, key):
    value = settings.get(key) if isinstance(settings, dict) else None
    return value if isinstance(value, dict) else {}


def _steps(own, built_in):
    steps = tuple(own.get(name, value) for name, value in zip(NAMES, built_in))
    usable = (all(type(step) in (int, float) for step in steps)
              and all(far > near for far, near in zip(steps, steps[1:])))
    return steps if usable and steps[-1] == 0 else built_in


def _colors(own, built_in):
    return tuple(own[name] if is_color(own.get(name)) else value
                 for name, value in zip(NAMES, built_in))


def is_color(value):
    return isinstance(value, str) and bool(re.fullmatch("#[0-9a-fA-F]{6}", value))


def load(config):
    """The settings in use:

    enabled: whether there are any colors. columns: {key: whether it is colored}.
    red and blue: {miner type: {key: the user's own value}}. steps: as STEPS.
    colors: {"light" and "dark": colors in the order of NAMES}.
    """
    entry = _part(config, "heatmap")
    return SimpleNamespace(
        enabled=entry.get("enabled", True) is not False,
        columns={key: _part(entry, "columns").get(key, True) is not False
                 for key, _, _ in COLUMNS},
        red=_part(entry, "red"), blue=_part(entry, "blue"),
        steps={kind: _steps(_part(_part(entry, "steps"), kind), steps)
               for kind, steps in STEPS.items()},
        colors={shade: _colors(_part(_part(entry, "colors"), shade), colors)
                for shade, colors in theme.HEAT_COLORS.items()})


def store(config, path, value):
    """Save one setting, such as ("red", type, "chip"), or remove it with None."""
    if not isinstance(config.get("heatmap"), dict):
        config["heatmap"] = {}
    parts = [config["heatmap"]]
    for key in path[:-1]:
        if not isinstance(parts[-1].get(key), dict):
            parts[-1][key] = {}
        parts.append(parts[-1][key])
    if value is None:
        parts[-1].pop(path[-1], None)
        if len(path) == 3 and not parts[-1]:
            del parts[-2][path[-2]]
    else:
        parts[-1][path[-1]] = value
