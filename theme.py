"""Light and dark colors for the desktop window.

The window is written in its light colors. For dark, every widget's own colors
are swapped through the table below, and the originals are kept so that light
can be put back exactly.
"""
import ctypes
import sys
import tkinter as tk
from tkinter import ttk

SYSTEM, LIGHT, DARK = "system", "light", "dark"
CHOICES = (("System Default", SYSTEM), ("Light", LIGHT), ("Dark", DARK))

POLL_MS = 2000          # how often to look whether Windows changed its own setting

BACKGROUND, FIELD, RAISED, LINE = "#1e1e1e", "#2b2b2b", "#383838", "#4a4a4a"
TEXT, FAINT, BLUE = "#e4e4e4", "#8c8c8c", "#6cb2ff"
WARNING = "#ffc069"     # behind a box whose value is out of range

_DARK = {
    "white": BACKGROUND, "SystemWindow": BACKGROUND, "SystemMenu": FIELD,
    "SystemButtonFace": RAISED, "SystemWindowFrame": LINE,
    "black": TEXT, "SystemWindowText": TEXT, "SystemButtonText": TEXT, "SystemMenuText": TEXT,
    "SystemDisabledText": FAINT, "gray": FAINT,
    "#c8c8c8": LINE, "#b8b8b8": LINE,
    "#0055cc": BLUE, "red": "#ff7373", "green": "#66d17f", "orange": "#ffb14a",
    WARNING: "#8a4b12",
}
# The colors a widget has by itself have names on Windows. Linux doesn't know those names.
if sys.platform == "win32":
    BUTTON, LIST, LIST_TEXT = "SystemButtonFace", "SystemWindow", "SystemWindowText"
else:
    BUTTON, LIST, LIST_TEXT = "#ececec", "white", "black"
    _DARK.update({BUTTON: RAISED, "#d9d9d9": RAISED, "#c3c3c3": LINE, "#a3a3a3": FAINT,
                  "#ffffff": BACKGROUND, "#000000": TEXT})
# Heat map colors: degrees below the temperature that turns red, light color, dark
# color. Values in between are blended.
_HEAT = ((30, "#8ec5f0", "#1f5686"), (20, "#93d6a0", "#2b6b3d"), (10, "#f5dc6b", "#80690f"),
         (5, "#f7ac5c", "#a8541a"), (0, "#ee6a62", "#b3261e"))
PERCENT_STEPS = (40, 30, 20, 10, 0)     # the same colors, for a percentage below red
EVEN_STEPS = (100, 75, 50, 25, 0)       # spread over a whole range, from its bottom to red
DEGREE_STEPS = tuple(row[0] for row in _HEAT)
HEAT_COLORS = {LIGHT: tuple(row[1] for row in _HEAT), DARK: tuple(row[2] for row in _HEAT)}
GREEN, ORANGE = _HEAT[1][0], _HEAT[3][0]        # for heat(), to get exactly that color
_OPTIONS = ("background", "foreground", "activebackground", "activeforeground",
            "disabledforeground", "disabledbackground", "readonlybackground",
            "highlightbackground", "highlightcolor", "insertbackground", "selectcolor",
            "proxybackground")


def _windows_is_dark():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows"
                            r"\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except (ImportError, OSError):
        return False


def readable_on(color):
    """The text color, black or white, that stands out more on this background."""
    channels = [value / 255 for value in bytes.fromhex(color[1:])]
    red, green, blue = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                        for c in channels)
    brightness = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return "black" if (brightness + 0.05) ** 2 > 1.05 * 0.05 else "white"


class Theme:
    def __init__(self, root, choice):
        self.root = root
        self.choice = choice if choice in (LIGHT, DARK) else SYSTEM
        self.dark = self._wanted()
        self.heat_colors = HEAT_COLORS          # the user's own, once they are loaded
        self._ttk_light = ttk.Style(root).theme_use()
        button = tk.Button(root)
        self._button_text = button.cget("foreground")
        button.destroy()
        self._style_ttk()
        root.after(POLL_MS, self._poll)

    def set(self, choice):
        self.choice = choice if choice in (LIGHT, DARK) else SYSTEM
        self._update()

    def _wanted(self):
        return _windows_is_dark() if self.choice == SYSTEM else self.choice == DARK

    def _poll(self):
        self._update()
        self.root.after(POLL_MS, self._poll)

    def _update(self):
        if self._wanted() != self.dark:
            self.root.event_generate("<<ThemeChanging>>")
            self.dark = not self.dark
            self._style_ttk()
            self.paint(self.root)

    def paint(self, widget):
        """Color this widget and everything inside it. Call once a window is built."""
        self._paint_one(widget)
        for child in widget.winfo_children():
            self.paint(child)

    def _paint_one(self, widget):
        if isinstance(widget, (tk.Tk, tk.Toplevel)):
            self._title_bar(widget)
        if isinstance(widget, ttk.Combobox):
            self._combobox_list(widget)
        if isinstance(widget, ttk.Widget):
            return                              # these follow the style instead
        original = getattr(widget, "_light_colors", None)
        if original is None:
            available = widget.keys()
            original = {o: str(widget.cget(o)) for o in _OPTIONS if o in available}
            widget._light_colors = original
        if original.get("background") != "gold":       # gold buttons suit both
            widget.configure({o: self._color(widget, o, c) for o, c in original.items()})
        if isinstance(widget, tk.Text):
            tags = getattr(widget, "_light_tags", None)
            if tags is None:
                tags = widget._light_tags = {
                    t: str(widget.tag_cget(t, "foreground")) for t in widget.tag_names()}
            for tag, color in tags.items():
                if color:
                    widget.tag_configure(tag, foreground=self._color(widget, "foreground", color))
        if isinstance(widget, tk.Scrollbar):
            self._native(widget, "DarkMode_Explorer" if self.dark else "Explorer")

    def _color(self, widget, option, color):
        if sys.platform == "darwin" and isinstance(widget, tk.Button) and \
                option in ("foreground", "activeforeground"):
            return self._button_text            # macOS draws the button in its own colors
        if not self.dark:
            return color
        if isinstance(widget, tk.Entry) and option == "background" and color != WARNING:
            return FIELD
        if isinstance(widget, tk.Checkbutton) and option == "selectcolor":
            return FIELD
        return _DARK.get(color, color)

    def mark(self, entry, marked):
        """Give a white entry box the warning color, or its own color back."""
        self._paint_one(entry)
        entry._light_colors["background"] = WARNING if marked else "white"
        self._paint_one(entry)

    def heat(self, below_limit, steps=DEGREE_STEPS):
        """Background and text color for a value this far below the one that turns red.

        steps: how far below red each color is, from blue to red.
        """
        colors = self.heat_colors[DARK if self.dark else LIGHT]
        found = colors[-1]
        for far, near, cooler, hotter in zip(steps, steps[1:], colors, colors[1:]):
            if below_limit >= near:
                share = max(0, min(1, (far - below_limit) / (far - near)))
                start, end = bytes.fromhex(cooler[1:]), bytes.fromhex(hotter[1:])
                found = "#" + bytes(round(a + (b - a) * share) for a, b in zip(start, end)).hex()
                break
        return found, readable_on(found)

    def _style_ttk(self):
        style = ttk.Style(self.root)
        style.theme_use("clam" if self.dark else self._ttk_light)
        if self.dark:
            edges = dict(bordercolor=LINE, lightcolor=BACKGROUND, darkcolor=BACKGROUND)
            style.configure("Treeview", background=BACKGROUND, fieldbackground=BACKGROUND,
                            foreground=TEXT, **edges)
            style.configure("Treeview.Heading", background=FIELD, foreground=TEXT,
                            relief="flat", **edges)
            style.map("Treeview.Heading", background=[("active", RAISED)])
            style.configure("TCombobox", background=RAISED, foreground=TEXT, arrowcolor=TEXT,
                            bordercolor=LINE, lightcolor=FIELD, darkcolor=FIELD)
            style.map("TCombobox", fieldbackground=[("", FIELD)],
                      foreground=[("disabled", FAINT)], background=[("active", LINE)],
                      selectbackground=[("", FIELD)], selectforeground=[("", TEXT)])
            style.configure("TProgressbar", troughcolor=FIELD, background=BLUE,
                            bordercolor=LINE, lightcolor=BLUE, darkcolor=BLUE)
        style.configure("Treeview.Heading", font=("Arial", 10, "bold"))
        style.configure("Treeview", rowheight=25)
        # No highlight on the selected row; it gets an outline instead. Selection
        # still works - the right-click menu, Remove, Edit and Restart all read it.
        # Empty, rather than the normal colors: those would hide the heat colors.
        style.map("Treeview", background=[], foreground=[])

    def _combobox_list(self, box):
        """A combobox's drop-down list is a plain Tk list that styles don't reach."""
        call = box.tk.call
        try:
            listbox = f"{call('ttk::combobox::PopdownWindow', box)}.f.l"
            call(listbox, "configure",
                 "-background", FIELD if self.dark else LIST,
                 "-foreground", TEXT if self.dark else LIST_TEXT)
        except tk.TclError:
            pass

    def _title_bar(self, window):
        if sys.platform == "darwin":
            # Also for buttons, scrollbars and default text, which macOS draws itself.
            look = DARK if self.dark else LIGHT
            older = "darkaqua" if self.dark else "aqua"
            for command in (("wm", "attributes", window, "-appearance", look),      # Tk 9.1
                            ("wm", "attributes", window, "-appearance", older),     # Tk 9.0
                            ("::tk::unsupported::MacWindowStyle", "appearance", window, older)):
                try:
                    window.tk.call(*command)
                    break
                except tk.TclError:
                    pass
        if sys.platform != "win32":
            return
        if not getattr(window, "_title_bar_bound", False):
            window._title_bar_bound = True      # it can only be colored once it exists
            window.bind("<Map>", lambda e: e.widget is window and self._title_bar(window),
                        add="+")
        if window.winfo_ismapped():
            try:
                value = ctypes.c_int(self.dark)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(   # 20 = dark title bar
                    ctypes.c_void_p(int(window.frame(), 16)), 20,
                    ctypes.byref(value), ctypes.sizeof(value))
            except (OSError, AttributeError, ValueError):
                pass

    @staticmethod
    def _native(widget, name):
        if sys.platform == "win32":
            try:
                ctypes.windll.uxtheme.SetWindowTheme(
                    ctypes.c_void_p(widget.winfo_id()), ctypes.c_wchar_p(name), None)
            except (OSError, AttributeError):
                pass
