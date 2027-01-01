import tkinter as tk
import tkinter.font as tkfont
from tkinter import colorchooser, filedialog, scrolledtext, ttk, messagebox
import queue
import threading
from datetime import datetime
from types import SimpleNamespace
from config import (get_miner_defaults, add_miner, remove_miner, get_miners, load_config,
                    save_config, log_directory, local_range, scan_range, DEFAULT_LOG_DIR)
from discover import add_miners, advice, find_miners, recognize
from autotune import (monitor_and_adjust, stop_autotuning, announce_stopped,
                      get_system_info, restart_bitaxe,
                      efficiency_jth, hashrate_text, read_hashrate, get_cached_info,
                      read_expected_hashrate, resolve_tune_mode, move_logs,
                      MODE_EFFICIENCY)
import firmware
import graphs
import heatmap
import maintenance
import miner_type
import program_update
import ranges
import readings
import minerautotune
import theme
import webserver
import headless
import os
import re
import sys
import time
import webbrowser
import platform


def resource_path(relative_path):
    """Get absolute path to resource (for PyInstaller compatibility)"""
    try:
        base_path = sys._MEIPASS  # When running from PyInstaller bundle
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)


def on_right_click(widget, action):
    """Bind a right-click. On a Mac that can also be Ctrl and a click."""
    widget.bind("<Button-3>", action)
    if sys.platform == "darwin":
        widget.bind("<Control-Button-1>", action)
        if tk.TkVersion < 8.7:                  # where the right button is number 2
            widget.bind("<Button-2>", action)


def on_wheel(widget, action):
    """Bind the mouse wheel. Older versions of Tk on Linux report it as buttons 4 and 5."""
    widget.bind("<MouseWheel>", action, add="+")
    if tk.TkVersion < 8.7 and widget.tk.call("tk", "windowingsystem") == "x11":
        widget.bind("<Button-4>", action, add="+")
        widget.bind("<Button-5>", action, add="+")


def wheel_step(event):
    return -1 if event.delta > 0 or event.num == 4 else 1


# Heights of things that used to be in the window, for layouts saved with them.
OLD_TITLE_HEIGHT = 55
OLD_BUTTONS_HEIGHT = 101
OLD_BOTTOM_BORDER = 5
OLD_DIVIDER = 6
LAYOUT_VERSION = 5
GROUPS_HEIGHT = 20           # the titles above the table's split columns
TABLE_MIN_HEIGHT = 80
CONSOLE_MIN_HEIGHT = 70


# The table's columns that are split into the current value and the miner's own limit.
SPLIT_COLUMNS = ("Frequency", "Voltage mV", "Temp", "VR Temp", "Watts", "Errors")


# Columns that can be changed from the right-click menu: (setting, its name, unit).
EDITABLE_COLUMNS = {"Nickname": ("nickname", "Nickname", ""),
                    "IP": ("ip", "IP Address", ""),
                    "Frequency Max": ("max_freq", "Max Frequency", " MHz"),
                    "Voltage mV Max": ("max_volt", "Max Voltage", " mV"),
                    "Temp Max": ("max_temp", "Max Temp", "\u00b0C"),
                    "VR Temp Max": ("max_vr_temp", "Max VR Temp", "\u00b0C"),
                    "Watts Max": ("max_watts", "Max Watts", " W"),
                    "Errors Max": ("max_error_percent", "Max Errors", "%")}
# Blank has a meaning for these: no limit, the same as Max Temp, and the Tuner page's.
OPTIONAL_LIMITS = {"max_watts", "max_vr_temp", "max_error_percent"}


def address_problem(address, others):
    """Why a miner can't have this address, or None. others: those of the other miners."""
    if not address or " " in address:
        return "Each miner needs an IP address, such as 192.168.1.50."
    if address in others:
        return f"Two miners have the address {address}."
    return None


def limit_column(column):
    """The column beside a split one, which shows the limit."""
    return f"{column} Max"


class BitaxeAutotuningApp:
    def __init__(self):
        self.root = tk.Tk()
        # The exe of older versions and maintenance.py look for this title, with or without a version.
        self.root.title(f"Miner AutoTune {maintenance.shown_version()}".strip())
        # The stacked panes (table, status, console, adjustments, errors) need
        # real vertical room. Size to the screen rather than a fixed guess, so
        # it fits on load without being dragged bigger.
        left, top, room_w, room_h = self._screen_room()
        win_w, win_h = min(1400, room_w - 40), min(980, room_h)
        self.root.geometry(f"{win_w}x{win_h}+{left + (room_w - win_w) // 2}"
                           f"+{top + (room_h - win_h) // 2}")
        self.root.minsize(900, 600)
        # On a short screen the console gives up rows first, so the fixed panes
        # below it (adjustments, errors) stay on screen without resizing.
        self._console_rows = 12 if win_h >= 900 else (9 if win_h >= 780 else 6)
        # Below ~780px every pane has to give up a row or the bottom is clipped.
        compact = win_h < 780
        self._table_rows = 4 if compact else 5
        self._pane_rows = 4 if compact else 5

        if platform.system() == "Windows":
            try:
                self.root.iconbitmap(resource_path("bitaxe_icon.ico"))
            except:
                pass # Icon loading can silently fail if not found or invalid

        self.root.report_callback_exception = headless.crashed
        self.root.config(bg="white")
        self.root.resizable(True, True)

        self.running = False
        self.scanning = False
        self._scan_progress = 0, 1, 0       # addresses checked, all of them, miners found
        self._reading = set()               # miners being read in the background
        self._unreachable = set()           # miners whose last reading failed
        self.exiting = False
        self.stopping = []             # monitors told to stop that may still be finishing
        self._normal_geometry = None   # size and place when not maximized or full screen
        self._maximized = False
        self._window_check = None
        self.threads = []

        # Enable Full-Screen Toggle
        self.root.bind("<F11>", self.toggle_fullscreen)
        self.root.bind("<Escape>", self.exit_fullscreen)

        self.settings_window = None
        self._update_miners_page = None     # set while the settings window is open
        self._found_window = None           # the list after a scan
        self._rows_before = None            # miners in the table when it was last sized
        self._moving_logs = False
        self._page_update_due = False

        # Colors below are the light ones; the theme swaps them when it's dark.
        self.theme = theme.Theme(self.root, load_config().get("theme"))
        self._use_heatmap(load_config())
        self._range_retry = {}              # ip -> when it may be asked for its ranges again
        self._build_menu_bar()

        # Everything stacks inside one vertical paned window so every section
        # can be dragged, including the miner table.
        # The gap between sections is what you drag. It blends in, so all that shows
        # is the thin edge of the section above; the gray line appears while dragging.
        self.log_panes = tk.PanedWindow(self.root, orient=tk.VERTICAL, bg="white",
                                        proxybackground="#b8b8b8",
                                        sashwidth=4, sashrelief=tk.FLAT,
                                        sashpad=0, borderwidth=0, opaqueresize=False)
        self.log_panes.pack(fill=tk.BOTH, expand=True)

        top_frame = tk.Frame(self.log_panes, bg="white")

        # Miner Configuration Table. Parented to top_frame, not root: packing a
        # root-owned widget into another container with in_= leaves it drawn in
        # the wrong place, which renders the pane as an empty black box.
        columns = []
        for column in ("Nickname", "Type", "IP", "Goal", "Hash Rate", "Frequency",
                       "Voltage mV", "Temp", "VR Temp", "Watts", "Errors",
                       "Efficiency J/TH", "Firmware"):
            columns.append(column)
            if column in SPLIT_COLUMNS:
                columns.append(limit_column(column))
        self.tree = ttk.Treeview(top_frame, columns=columns, show="headings",
                                 height=self._table_rows, style="Treeview")

        # A Treeview has one row of titles, so the title over each split column
        # is a label in a strip above it.
        self._groups = tk.Frame(top_frame, bg="white", height=GROUPS_HEIGHT)
        self._group_labels = {}
        for column in SPLIT_COLUMNS:
            label = tk.Label(self._groups, text=column, font=("Arial", 10, "bold"),
                             bg="white", fg="black", bd=0, padx=0, pady=0)
            label.bind("<Button-1>", lambda e, c=column: self._sort_column(c))
            self._group_labels[column] = label
        self._live = {}                # address -> its last (hashrate, watts), while it answers
        # Nor can it have a last row that stays in sight and out of the sorting.
        self._totals = tk.Frame(top_frame, bg="white")
        tk.Frame(self._totals, bg="#c8c8c8", height=1).pack(fill=tk.X)
        self._totals_font = tkfont.nametofont("TkDefaultFont").copy()
        self._totals_font.configure(weight="bold")
        self._totals.configure(height=self._totals_font.metrics("linespace") + 7)
        self._total_labels = {column: tk.Label(self._totals, font=self._totals_font, bg="white",
                                               fg="black", bd=0, padx=0, pady=0)
                              for column in ("Nickname", "Type", "Hash Rate", "Watts")}
        self._cell_edit = None         # the box over a cell that is being changed

        # Add Column Headings. Widths are fitted to content below rather than a
        # flat 120px, which clipped the wide columns and wasted space on narrow ones.
        self._sort_state = {}          # column -> descending?
        self._sort_column_active = None
        self._own_widths = set()       # columns the user dragged; the others fit their content
        self._widths_before = {}       # while one is being dragged
        for col in self.tree["columns"]:
            self.tree.heading(col, text=self._heading(col), anchor="center",
                              command=lambda c=col: self._sort_column(c))
            self.tree.column(col, width=80, anchor="center", stretch=False)
        self._fit_table_columns(grow_only=False)

        self._groups.pack(fill=tk.X)
        self._totals.pack_propagate(False)
        self._totals.pack(side=tk.BOTTOM, fill=tk.X)      # before the table, which gives up room first
        self.tree.pack(fill=tk.BOTH, expand=True)

        # Nor can it have a box around columns: thin frames around each title and
        # its two columns. The upper half is in the strip, the lower in the table.
        self._group_boxes = {column: [self._new_box_line(parent)
                                      for parent in (self._groups, self.tree) for _ in range(3)]
                             for column in SPLIT_COLUMNS}

        # Treeview can't give a row a border, so the selection outline is four
        # thin frames placed around the row - hollow, so the row's own values
        # stay readable instead of sitting on a coloured fill.
        self._outline_thickness = 2
        self._outline_parts = [tk.Frame(self.tree, bg="#0055cc", bd=0,
                                        highlightthickness=0) for _ in range(4)]

        # A single cell can't be styled either, so a cell that links somewhere
        # gets a link label placed over it: every IP (the miner's dashboard)
        # and any available firmware update.
        self._cell_links = {}          # (ip, column) -> label
        self._link_font = tkfont.nametofont("TkDefaultFont").copy()
        self._link_font.configure(underline=True)
        self.tree.configure(yscrollcommand=self._queue_cell_links,
                            xscrollcommand=self._queue_cell_links)
        self.tree.bind("<ButtonPress-1>", self._note_widths, add="+")
        self.tree.bind("<ButtonRelease-1>", self._keep_dragged_widths, add="+")
        for sequence in ("<Configure>", "<B1-Motion>", "<ButtonRelease-1>"):
            self.tree.bind(sequence, self._queue_cell_links, add="+")
        # Rows shift a little between light and dark; wait until they have.
        self.tree.bind("<<ThemeChanged>>", lambda e: self.root.after(50, self._on_new_theme))
        self._showed_every_row = False
        self.root.bind("<<ThemeChanging>>", self._note_table_fits, add="+")

        # Clicking a Goal cell offers the objective choices for that miner.
        self.tree.bind("<Button-1>", self._on_tree_click, add="+")
        self.tree.bind("<<TreeviewSelect>>", self._update_selection_outline, add="+")
        self.tree.bind("<Configure>", self._update_selection_outline, add="+")
        on_wheel(self.tree, self._update_selection_outline)
        # Escape is bound on the window, not the tree: the tree usually doesn't
        # hold keyboard focus, so a tree-level binding would never fire.
        self.root.bind("<Escape>", lambda e: self._clear_selection(), add="+")
        self.root.bind("<Button>", self._click_beside_edit, add="+")

        # Row Striping
        self.tree.tag_configure("evenrow", background="#f0f0f0")
        self.tree.tag_configure("oddrow", background="white")

        # Create a right-click menu for interacting with a miner
        self.tree_menu = tk.Menu(self.root, tearoff=0)
        self._menu_has_change = False       # a first item for the cell it was opened on
        self.tree_menu.add_command(label="Edit Miner Settings", command=self.edit_miner_settings)
        self.tree_menu.add_command(label="Refresh", command=self.refresh_selected_miner)
        self.tree_menu.add_command(label="Restart Miner", command=self.restart_selected_miner)
        self.tree_menu.add_separator()
        self.tree_menu.add_command(label="Open Miner Web UI", command=self.open_miner_webpage)
        self.tree_menu.add_separator()
        self.tree_menu.add_command(label="Check for Firmware Updates", command=self.check_firmware)
        self.tree_menu.add_command(label="Open Firmware Release Page", command=self.open_firmware_page)
        self.tree_menu.add_separator()
        self.tree_menu.add_command(label="Remove Miner", command=self.remove_selected_miner)

        # Bind right-click event to the miner table
        on_right_click(self.tree, self.show_tree_menu)

        self.log_panes.add(top_frame, stretch="never", minsize=TABLE_MIN_HEIGHT)

        # Log Output
        console_frame = tk.Frame(self.log_panes, bg="white")
        tk.Label(console_frame, text="Console", font=("Arial", 10, "bold"),
                 bg="white", fg="black").pack(anchor="w")
        self.log_output = scrolledtext.ScrolledText(console_frame, width=100, wrap=tk.WORD,
                                                    height=self._console_rows, bg="white",
                                                    font=("Consolas", 9),
                                                    borderwidth=0, relief=tk.FLAT,
                                                    highlightthickness=1,
                                                    highlightbackground="#c8c8c8",
                                                    highlightcolor="#c8c8c8")
        self.log_output.pack(fill=tk.BOTH, expand=True)
        for level, color in (("success", "green"), ("warning", "orange"), ("error", "red"),
                             ("info", "black"), ("adjust", "#0055cc")):
            self.log_output.tag_config(level, foreground=color)
        self.log_output.tag_config("link", underline=True)
        self.log_output.tag_bind("link", "<Button-1>", self._open_console_link)
        self.log_output.tag_bind("link", "<Enter>",
                                 lambda e: self.log_output.config(cursor="hand2"))
        self.log_output.tag_bind("link", "<Leave>",
                                 lambda e: self.log_output.config(cursor=""))
        self.log_panes.add(console_frame, stretch="always", minsize=CONSOLE_MIN_HEIGHT)

        # Adjustments pane: every setting actually pushed to a miner on the left,
        # and what that did to every miner's clock speed on the right.
        self.adjust_panes = tk.PanedWindow(self.log_panes, orient=tk.HORIZONTAL, bg="white",
                                           proxybackground="#b8b8b8",
                                           sashwidth=4, sashrelief=tk.FLAT,
                                           sashpad=0, borderwidth=0, opaqueresize=False)
        adjust_frame = tk.Frame(self.adjust_panes, bg="white")

        adjust_header = tk.Frame(adjust_frame, bg="white")
        adjust_header.pack(fill=tk.X)
        tk.Label(adjust_header, text="Miner Adjustments", font=("Arial", 10, "bold"),
                 bg="white", fg="#0055cc").pack(side=tk.LEFT)
        self.adjust_count = 0
        self.adjust_count_label = tk.Label(adjust_header, text="(none)", font=("Arial", 9),
                                           bg="white", fg="gray")
        self.adjust_count_label.pack(side=tk.LEFT, padx=6)
        tk.Button(adjust_header, text="Clear", font=("Arial", 8), width=8,
                  command=self.clear_adjustments).pack(side=tk.RIGHT)

        self.adjust_output = scrolledtext.ScrolledText(adjust_frame, width=100, wrap=tk.WORD,
                                                       height=self._pane_rows,
                                                       bg="white", fg="#0055cc",
                                                       font=("Consolas", 9),
                                                       borderwidth=0, relief=tk.FLAT,
                                                       highlightthickness=1,
                                                       highlightbackground="#c8c8c8",
                                                       highlightcolor="#c8c8c8")
        self.adjust_output.pack(fill=tk.BOTH, expand=True)
        self.adjust_panes.add(adjust_frame, stretch="never", minsize=200)

        graph_frame = tk.Frame(self.adjust_panes, bg="white")
        graph_header = tk.Frame(graph_frame, bg="white")
        graph_header.pack(fill=tk.X)
        self.graph_title = tk.Menubutton(graph_header, font=("Arial", 10, "bold"),
                                         bg="white", fg="#0055cc", activebackground="white",
                                         activeforeground="#0055cc", cursor="hand2",
                                         bd=0, padx=0, pady=0, highlightthickness=0)
        self.graph_title.pack(side=tk.LEFT)
        self.graph_menu = tk.Menu(self.graph_title, tearoff=0)
        self.graph_title.config(menu=self.graph_menu)
        self.graph_value = tk.StringVar(self.root)
        for value in graphs.VALUES:
            self.graph_menu.add_radiobutton(
                label=graphs.title(value), value=value.name,
                variable=self.graph_value,
                command=lambda: self._show_graph_value(self.graph_value.get()))
        self.adjust_graph = graphs.AdjustGraph(
            graph_frame, self.theme,
            lambda: [(ip, self.tree.set(item, "Nickname"))
                     for ip, item in self.tree_items_by_ip.items() if self.tree.exists(item)])
        self.adjust_graph.bind("<<UnitChanged>>", lambda e: self._show_graph_title())
        self.adjust_graph.pack(fill=tk.BOTH, expand=True)
        self.adjust_graph.load(log_directory(load_config()))
        self._view_buttons = {}
        for view in reversed(graphs.VIEWS):
            button = tk.Button(graph_header, text=view.name, width=7, bg="white", bd=0,
                               relief=tk.FLAT, highlightthickness=0, cursor="hand2",
                               command=lambda name=view.name: self._show_graph_view(name))
            button.pack(side=tk.RIGHT)
            self._view_buttons[view.name] = button
        self.adjust_panes.add(graph_frame, stretch="always", minsize=200)
        self.log_panes.add(self.adjust_panes, stretch="never", minsize=55)

        # The list's share of the width, kept when the window changes size.
        self._adjust_split = 0.5
        self.adjust_panes.bind("<Configure>", self._place_adjust_split)
        self.adjust_panes.bind("<ButtonRelease-1>", lambda e: self.root.after_idle(
            self._note_adjust_split))

        # Error pane: errors only, so a crash isn't lost in the scrolling console.
        error_frame = tk.Frame(self.log_panes, bg="white")

        error_header = tk.Frame(error_frame, bg="white")
        error_header.pack(fill=tk.X)
        tk.Label(error_header, text="Errors", font=("Arial", 10, "bold"),
                 bg="white", fg="red").pack(side=tk.LEFT)
        self.error_count = 0
        self.error_count_label = tk.Label(error_header, text="(none)", font=("Arial", 9),
                                          bg="white", fg="gray")
        self.error_count_label.pack(side=tk.LEFT, padx=6)
        tk.Button(error_header, text="Clear", font=("Arial", 8), width=8,
                  command=self.clear_errors).pack(side=tk.RIGHT)

        self.error_output = scrolledtext.ScrolledText(error_frame, width=100, wrap=tk.WORD,
                                                      height=self._pane_rows,
                                                      bg="white", fg="red",
                                                      font=("Consolas", 9),
                                                      borderwidth=0, relief=tk.FLAT,
                                                      highlightthickness=1,
                                                      highlightbackground="#c8c8c8",
                                                      highlightcolor="#c8c8c8")
        self.error_output.pack(fill=tk.BOTH, expand=True)
        self.log_panes.add(error_frame, stretch="never", minsize=55)

        # A paned divider normally resizes only its two neighbours, so dragging
        # the Errors divider would eat the Adjustments pane. Intercept that one
        # and take the space from the console instead, which is the pane with
        # room to give.
        self._sash_index = None
        self._pane_heights_before = None
        self.log_panes.bind("<ButtonPress-1>", self._on_sash_press)
        self.log_panes.bind("<ButtonRelease-1>", self._on_sash_release)

        self.theme.paint(self.root)

        self.tree_items_by_ip = {}  # map IP to Treeview row ID

        # Load miners from config.json on startup
        self.load_miners_from_config()

        # Re-apply a saved window layout, and save it again on exit.
        self._restore_layout()
        self.root.protocol("WM_DELETE_WINDOW", self.exit_program)
        self.root.protocol("WM_SAVE_YOURSELF", self._save_layout)    # Windows shutting down
        self.root.bind("<Configure>", self._on_window_change, add="+")

        # Looks for firmware updates in the background; it never installs any.
        self.root.after(500, firmware.start, self.log_message, program_update.check)
        self.root.after(1000, self._list_in_windows)
        self.root.after(1000, self._show_update)
        self.root.after(1000, self._update_firmware_cells)

        # The web page uses this window's tuner and miner list.
        headless.window = self
        if webserver.settings(load_config()).enabled:
            self.root.after(100, self._run_web_server)

        # Auto-start autotuning if Auto Start is on
        if load_config().get("auto_start_autotuner", False):
            self.root.after(200, self.start_autotuning)

    def open_miner_webpage(self):
        """Opens the selected miner's IP address in the default web browser."""
        selected_item = self.tree.selection()
        if not selected_item:
            messagebox.showwarning("No Selection", "Please select a miner to open.")
            return

        values = self.tree.item(selected_item, "values")
        ip = values[2]
        url = f"http://{ip}"
        self.log_message(f"Opening web UI for miner at {ip}", "info")
        webbrowser.open(url)

    def check_firmware(self):
        """Look for firmware updates now instead of waiting for the next check."""
        self.log_message("Checking for firmware updates...", "info")
        firmware.check_now()

    def open_firmware_page(self):
        """Opens the release page for the selected miner's firmware."""
        selected_item = self.tree.selection()
        if not selected_item:
            messagebox.showwarning("No Selection", "Please select a miner first.")
            return
        ip = self.tree.set(selected_item[0], "IP")
        url = firmware.release_page(ip)
        if not url:
            self.log_message(f"{ip} -> Firmware version not read yet; try again shortly.", "warning")
            return
        self._open_link(url)

    def _update_firmware_cells(self):
        """Keep the Firmware column current. Makes no requests of its own."""
        self._refresh_links()
        self.root.after(5000, self._update_firmware_cells)

    def _refresh_links(self):
        """Fill the Firmware column and bring the table's links up to date."""
        links = {}

        def add_link(ip, column, text, url):
            key = (ip, column)
            link = self._cell_links.pop(key, None) or self._new_cell_link()
            link.config(text=text)
            link.url = url
            links[key] = link

        for ip, item in self.tree_items_by_ip.items():
            if not self.tree.exists(item):
                continue
            text, url = firmware.label(ip), firmware.update_page(ip)
            self.tree.set(item, "Firmware", text)
            reported = miner_type.known(ip)
            if reported and reported != self.tree.set(item, "Type"):
                self.tree.set(item, "Type", reported)
                self._miners_changed()          # a Nano 3S gets its limits along with it
            if url:
                add_link(ip, "Firmware", text.split()[-1], url)     # just the new version
            add_link(ip, "IP", ip, f"http://{ip}")
        for link in self._cell_links.values():      # updated or removed miners
            link.destroy()
        self._cell_links = links
        for ip in self.tree_items_by_ip:
            self._color_firmware(ip)
        self._place_cell_links()
        self.adjust_graph.draw()

    def _note_table_fits(self, event=None):
        """Before the theme changes: remember whether the table has all the room it needs."""
        table = self._pane_widgets()[0]
        self._showed_every_row = table.winfo_height() >= table.winfo_reqheight()

    def _on_new_theme(self):
        """The table can need more room now. One the user made smaller stays as it is."""
        if self._showed_every_row:
            self._showed_every_row = False
            self._grow_table()
        self._realign_overlays()

    def _realign_overlays(self):
        self._queue_cell_links()
        self._update_selection_outline()
        for ip in self.tree_items_by_ip:
            self._color_values(ip)
            self._color_firmware(ip)

    def _use_heatmap(self, config):
        self.heatmap = heatmap.load(config)
        self.theme.heat_colors = self.heatmap.colors
        shared = config.get("max_error_percent")
        self.max_errors = (shared if isinstance(shared, (int, float)) and shared > 0
                           else ranges.DEFAULT_MAX_ERRORS)

    def _color_values(self, ip, settings=None):
        """Color a miner's readings by how close they are to the value that turns red.

        Where that isn't known for its type, the temperature limits set for the
        tuner are used, and the other columns stay plain.
        """
        settings = settings or get_miner_defaults(ip)
        steps = self.heatmap.steps
        red = ranges.red_values(settings, get_cached_info(ip, max_age=float("inf")),
                                self.heatmap.red, self.max_errors)
        blue = ranges.blue_values(settings, self.heatmap.blue)
        max_temp = settings.get("max_temp")

        def degrees(value, limit):
            return self.theme.heat(float(limit) - value, steps["temps"])

        def percent(value, limit):
            return self.theme.heat(100 - 100 * value / limit, steps["power"])

        def spread(low):
            def color(value, limit):
                start = low if low < limit else 0       # red was set below the range
                return self.theme.heat(100 * (limit - value) / (limit - start),
                                       steps["range"])
            return color

        red["chip"] = red["chip"] or max_temp or 70
        red["vr"] = red["vr"] or settings.get("max_vr_temp") or max_temp or 70
        color_by = {"chip": degrees, "vr": degrees, "watts": percent, "jth": percent,
                    "freq": spread(blue["freq"]), "volt": spread(blue["volt"]),
                    "errors": spread(0)}
        for key, _, column in heatmap.COLUMNS:
            if key not in color_by:
                continue
            colors = "", ""
            try:
                # The table gives back plain numbers as numbers.
                shown = str(self.tree.set(self.tree_items_by_ip[ip], column))
                value = float(shown.rstrip("°C W%"))
                if self._colored(key) and red[key]:
                    colors = color_by[key](value, red[key])
            except ValueError:
                pass                                # no reading, or not an error rate
            self._color_cell(ip, column, *colors)

    def _colored(self, key):
        return self.heatmap.enabled and self.heatmap.columns[key]

    def _color_cell(self, ip, column, background, foreground):
        """Color one cell of the table; "" for the normal colors."""
        item = self.tree_items_by_ip[ip]
        tag = f"heat {item} {column}"
        try:
            self.tree.tk.call(self.tree, "tag", "cell", "add", tag, [(item, column)])
        except tk.TclError:
            return False                            # Tk before 9.0 can't color single cells
        self.tree.tag_configure(tag, background=background, foreground=foreground)
        return True

    def _color_firmware(self, ip):
        """Green when up to date, orange when there is a newer version."""
        current = firmware.up_to_date(ip) if self._colored("firmware") else None
        colors = "", ""
        if current is not None:
            colors = self.theme.heat(theme.GREEN if current else theme.ORANGE)
        done = self._color_cell(ip, "Firmware", *colors)
        link = self._cell_links.get((ip, "Firmware"))
        if link:                                    # it covers part of the cell
            self.theme.paint(link)
            if done and colors[0]:
                link.config(bg=colors[0], fg=colors[1])

    def _ask_range(self, ip, settings):
        """Read a miner's clock and voltage range once, which the colors need."""
        now = time.monotonic()
        if (not settings or not ranges.must_ask(settings)
                or now < self._range_retry.get(ip, 0)):
            return
        self._range_retry[ip] = now + 300

        def done(found):
            if isinstance(found, dict) and ip in self.tree_items_by_ip:
                self._color_values(ip)

        self._in_background(lambda: ranges.read(settings), done)

    def _new_cell_link(self):
        link = tk.Label(self.tree, font=self._link_font, fg="#0055cc", cursor="hand2",
                        bg="white", bd=0, padx=0, pady=0)
        self.theme.paint(link)

        def show_menu(event):
            event.x += link.winfo_x()       # the menu looks the cell up by table position
            event.y += link.winfo_y()
            self.show_tree_menu(event)

        link.bind("<Button-1>", lambda e: self._open_link(link.url))
        on_right_click(link, show_menu)
        on_wheel(link, lambda e: self.tree.yview_scroll(wheel_step(e), "units"))
        return link

    @staticmethod
    def _heading(column):
        """The title in the table itself; a split column's name is in the strip above."""
        if column in SPLIT_COLUMNS:
            return "Now"
        return "Max" if column.removesuffix(" Max") in SPLIT_COLUMNS else column

    def _new_box_line(self, parent):
        line = tk.Frame(parent, bg="#b8b8b8", bd=0, highlightthickness=0)
        if parent is self.tree:                 # it is in the way of the table's own mouse work
            for sequence in ("<Motion>", "<ButtonPress-1>", "<B1-Motion>", "<ButtonRelease-1>",
                             "<ButtonPress-3>"):
                line.bind(sequence, lambda e, name=sequence: self._pass_to_table(name, e))
        return line

    def _pass_to_table(self, sequence, event):
        self.tree.event_generate(sequence, x=event.x + event.widget.winfo_x(),
                                 y=event.y + event.widget.winfo_y(),
                                 rootx=event.x_root, rooty=event.y_root)
        return "break"

    def _table_bottom(self):
        """Where the last visible row ends, or the titles when there are no miners."""
        rows = [box for box in map(self.tree.bbox, self.tree.get_children()) if box]
        if rows:
            bottom = max(y + height for _, y, _, height in rows)
        else:
            bottom = max((y for y in range(100) if self.tree.identify_region(5, y) == "heading"),
                         default=0)
        return min(bottom, self.tree.winfo_height() - 1)

    def _place_groups(self):
        """Center each title over its two columns, and draw the box around them."""
        widths = {col: self.tree.column(col, "width") for col in self.tree["columns"]}
        left = -round(self.tree.xview()[0] * sum(widths.values()))
        bottom = self._table_bottom()
        for col, width in widths.items():
            if col in SPLIT_COLUMNS:
                both = width + widths[limit_column(col)]
                self._group_labels[col].place(x=left + 1, y=1, height=GROUPS_HEIGHT - 1,
                                              width=max(1, both - 1))
                lines = self._group_boxes[col]
                lines[0].place(x=left, y=0, width=both + 1, height=1)
                lines[1].place(x=left, y=0, width=1, height=GROUPS_HEIGHT)
                lines[2].place(x=left + both, y=0, width=1, height=GROUPS_HEIGHT)
                lines[3].place(x=left, y=0, width=1, height=bottom)
                lines[4].place(x=left + both, y=0, width=1, height=bottom)
                lines[5].place(x=left, y=bottom, width=both + 1, height=1)
            if col in self._total_labels:
                self._total_labels[col].place(x=left + 1, y=1, width=max(1, width - 2),
                                              relheight=1, height=-1)
            left += width

    def _update_totals(self):
        """Add up what the enabled miners do now."""
        sums = readings.totals(get_miners(), self._live)
        for column, text in (
                ("Nickname", f"{sums.miners} miner{'' if sums.miners == 1 else 's'}"),
                ("Type", f"{sums.enabled} enabled"),
                ("Hash Rate", hashrate_text(sums.hashrate)),
                ("Watts", "-" if sums.watts is None else f"{sums.watts:.2f} W")):
            self._total_labels[column].config(text=text)

    def _show_limits(self, ip, settings=None):
        """Fill in the limits set for a miner, which the tuner keeps to."""
        settings = settings or get_miner_defaults(ip)

        def shown(value, unit=""):
            usable = isinstance(value, (int, float)) and value > 0
            return f"{value:g}{unit}" if usable else "-"

        vr_temp = settings.get("max_vr_temp")
        if settings.get("api") != "mujina":         # a Nano 3S doesn't report it
            vr_temp = vr_temp or settings.get("max_temp")
        item = self.tree_items_by_ip[ip]
        for column, text in (
                ("Frequency", shown(settings.get("max_freq"))),
                ("Voltage mV", shown(settings.get("max_volt"))),
                ("Temp", shown(settings.get("max_temp"), "°C")),
                ("VR Temp", shown(vr_temp, "°C")),
                ("Watts", shown(settings.get("max_watts"), " W")),
                ("Errors", shown(settings.get("max_error_percent") or self.max_errors, "%"))):
            self.tree.set(item, limit_column(column), text)

    def _queue_cell_links(self, *_):
        """Reposition the links and titles once the table has finished moving."""
        self.root.after_idle(self._place_cell_links)

    def _place_cell_links(self):
        self._place_groups()
        for (ip, column), link in self._cell_links.items():
            item = self.tree_items_by_ip.get(ip)
            bbox = self.tree.bbox(item, column) if item and self.tree.exists(item) else None
            if bbox:
                x, y, width, height = bbox
                # Inset, so the selected row's outline stays visible around it.
                x, width = x + 2, max(1, width - 4)
                text, linked = self.tree.set(item, column), link.cget("text")
                if text != linked:
                    # Cover only the end of the centered text. In a column too
                    # narrow for all of it, keep to the right edge instead.
                    end = x + min(width, (width + self._link_font.measure(text)) // 2)
                    width = min(width, self._link_font.measure(linked))
                    x = end - width
                link.place(x=x, y=y + 2, width=width, height=height - 4)
            else:
                link.place_forget()         # scrolled out of view, or removed
        self._place_cell_edit()

    def _edit_cell(self, ip, column):
        """Put a box over a cell of the table to change its value."""
        self._end_cell_edit()
        miner = get_miner_defaults(ip)
        if not miner or ip not in self.tree_items_by_ip:
            return
        value = miner.get(EDITABLE_COLUMNS[column][0])
        entry = tk.Entry(self.tree, bg="white", fg="black", insertbackground="black",
                         justify=tk.CENTER, font="TkDefaultFont", bd=0, highlightthickness=1,
                         highlightbackground="#0055cc", highlightcolor="#0055cc")
        entry.insert(0, "" if value is None else value)
        self.theme.paint(entry)
        entry.bind("<Return>", lambda e: self._save_cell_edit())
        entry.bind("<KP_Enter>", lambda e: self._save_cell_edit())
        entry.bind("<Escape>", lambda e: self._end_cell_edit())
        entry.bind("<KeyRelease>", lambda e: self._mark_cell_edit())
        entry.bind("<FocusOut>", lambda e: self.root.after_idle(self._focus_beside_edit))
        self._cell_edit = SimpleNamespace(ip=ip, column=column, entry=entry, before=entry.get())
        self.tree.see(self.tree_items_by_ip[ip])
        self._place_cell_edit()
        self._mark_cell_edit()
        entry.selection_range(0, tk.END)
        entry.icursor(tk.END)
        entry.focus_set()

    def _place_cell_edit(self):
        """Keep the box over its cell when the table moves."""
        edit = self._cell_edit
        if not edit:
            return
        item = self.tree_items_by_ip.get(edit.ip)
        if not item or not self.tree.exists(item):
            self._end_cell_edit()               # the miner was removed
            return
        box = self.tree.bbox(item, edit.column)
        if box:
            x, y, width, height = box
            wide = max(width, 60 if edit.column.endswith(" Max") else 130)
            edit.entry.place(x=max(0, x - (wide - width) // 2), y=y, width=wide, height=height)
            edit.entry.lift()
        else:
            edit.entry.place_forget()           # scrolled out of view

    def _mark_cell_edit(self):
        """Orange for a value outside the suggested range, as on the Miners page."""
        edit = self._cell_edit
        if edit:
            miner = get_miner_defaults(edit.ip)
            limits = ranges.last(miner) or ranges.fixed(miner)
            field = EDITABLE_COLUMNS[edit.column][0]
            self.theme.mark(edit.entry, any(
                field in fields and ranges.outside(limits.get(key), edit.entry.get())
                for key, _, fields in ranges.SETTINGS))

    def _end_cell_edit(self):
        """Close the box without saving."""
        edit, self._cell_edit = self._cell_edit, None
        if edit:
            edit.entry.destroy()
        return "break"                          # Escape does nothing else then

    def _click_beside_edit(self, event):
        if self._cell_edit and event.widget is not self._cell_edit.entry:
            self._end_cell_edit()

    def _focus_beside_edit(self):
        """Close the box when something else here is used, but not for another program."""
        focus = self.root.focus_displayof()
        if self._cell_edit and focus and focus is not self._cell_edit.entry:
            self._end_cell_edit()

    def _save_cell_edit(self):
        edit = self._cell_edit
        if not edit:
            return "break"
        text = edit.entry.get().strip()
        if text == edit.before:
            return self._end_cell_edit()
        problem = self._change_setting(edit.ip, edit.column, text)
        if problem:
            messagebox.showerror("Error", problem, parent=self.root)
            if self._cell_edit is edit:
                edit.entry.focus_set()
        elif self._cell_edit is edit:
            self._end_cell_edit()
        return "break"

    def _change_setting(self, ip, column, text):
        """Save one value typed in the table. Returns why it can't be, or None."""
        field, name, unit = EDITABLE_COLUMNS[column]
        config = load_config()
        miners = config.get("miners", [])
        miner = next((miner for miner in miners if miner["ip"] == ip), None)
        if miner is None:
            return "This miner was removed in the meantime."
        value = text
        if field == "ip":
            problem = address_problem(text, [each["ip"] for each in miners if each is not miner])
            if problem:
                return problem
        elif field != "nickname":
            try:
                value = self._number(text) if text or field not in OPTIONAL_LIMITS else ""
            except ValueError:
                return f"{name} must be a number."
            if value != "" and not 0 < value < float("inf"):
                return f"{name} must be above 0."
            lowest = miner.get(field.replace("max_", "min_"))
            if value != "" and isinstance(lowest, (int, float)) and value < lowest:
                return (f"{name} can't be below {name.replace('Max', 'Min')}, "
                        f"which is {lowest:g}{unit}.")
        before = miner.get(field)
        miner[field] = value
        save_config(config)

        def shown(value):
            return "blank" if value in ("", None) else f"{value}{unit}"

        self.log_message(f"{ip} -> {name} changed from {shown(before)} to {shown(value)}.",
                         "success")
        if field == "ip":
            self._end_cell_edit()
            self.load_miners_from_config()
            self._apply_sort()
            if self.running and miner.get("enabled"):
                self.log_message(f"Choose Stop, then Start to tune {shown(miner['nickname'])} "
                                 f"at its new address.", "warning")
            return None
        item = self.tree_items_by_ip[ip]
        if field == "nickname":
            self.tree.set(item, "Nickname", value)
        else:
            self._show_limits(ip, miner)
            self._color_values(ip, miner)
        self._apply_sort()
        self._fit_table_columns()
        self.adjust_graph.draw()
        self._miners_changed()
        return None

    def _open_link(self, url):
        self.log_message(f"Opening {url}", "info")
        webbrowser.open(url)

    def _open_console_link(self, event):
        found = self.log_output.tag_prevrange(
            "link", self.log_output.index(f"@{event.x},{event.y}") + "+1c")
        if found:
            webbrowser.open(self.log_output.get(*found))
        return "break"

    def scan_network(self):
        """Opens a window to scan the local network or a custom range of addresses."""
        scan_window = self._new_window("Scan Network")
        local = local_range()

        def scan(start_ip, end_ip):
            try:
                scan_range(start_ip, end_ip)
            except ValueError as error:
                messagebox.showerror("Error", str(error), parent=scan_window)
                return
            scan_window.destroy()
            self._back_to_settings()
            if not self.scanning:           # a second scan window can be open
                self._start_scan(start_ip, end_ip)

        def show_custom():
            custom_form.grid(row=2, column=0, columnspan=2, pady=(10, 0))
            start_ip_entry.focus_set()

        choices = tk.Frame(scan_window, bg="white")
        choices.pack(padx=20, pady=15, anchor="w")
        for row, (name, text, command) in enumerate((
                ("Local", "{} to {}".format(*local) if local else "No network connection found",
                 lambda: scan(*local)),
                ("Custom", "A range you enter", show_custom))):
            button = tk.Button(choices, text=name, font=("Arial", 10), width=10, bg="gold",
                               command=command)
            button.grid(row=row, column=0, pady=4)
            tk.Label(choices, text=text, bg="white", fg="gray", font=("Arial", 10)).grid(
                row=row, column=1, padx=12, sticky="w")
            if name == "Local" and not local:
                button.config(state=tk.DISABLED)

        custom_form = tk.Frame(choices, bg="white")
        entries = []
        for row, (text, value) in enumerate(zip(("Starting IP:", "Ending IP:"),
                                                local or ("", ""))):
            tk.Label(custom_form, text=text, bg="white", font=("Arial", 10)).grid(
                row=row, column=0, sticky="w", pady=2)
            entry = tk.Entry(custom_form, width=20)
            entry.insert(0, value)
            entry.grid(row=row, column=1, padx=10, pady=2)
            entries.append(entry)
        start_ip_entry, end_ip_entry = entries

        def scan_custom(event=None):
            scan(start_ip_entry.get().strip(), end_ip_entry.get().strip())

        for entry in entries:
            entry.bind("<Return>", scan_custom)
        tk.Button(custom_form, text="Start Scan", font=("Arial", 10), command=scan_custom,
                  bg="gold").grid(row=2, column=0, columnspan=2, pady=10)
        self.theme.paint(scan_window)
        self._show_centered(scan_window, 400, 270)

    def _start_scan(self, start_ip, end_ip):
        self.log_message(f"Scanning network from {start_ip} to {end_ip}...", "info")
        self.scanning = True            # greys out Scan Network in the settings
        self._scan_progress = 0, 1, 0

        def progress(*counts):
            self._scan_progress = counts

        def done(found):
            self.scanning = False
            if isinstance(found, str):
                self.log_message(f"Scan failed: {found}", "error")
                return
            if found:
                self.log_message(f"Scan complete. New miners found: {len(found)}.", "success")
                self._choose_found(found)
            else:
                self.log_message("Scan complete. No new miners found.", "info")

        self._in_background(lambda: find_miners(start_ip, end_ip, progress), done)

    def _choose_found(self, found):
        """List the miners a scan found, to name them and choose which ones to add."""
        if self._found_window and self._found_window.winfo_exists():
            self._found_window.destroy()        # from an earlier scan
        window = self._found_window = self._new_window("New Miners")
        tk.Label(window, text="Choose the miners to add. Their starting limits are filled in: "
                              "check them on the Miners page,\nthen tick Enable there.",
                 bg="white", font=("Arial", 10), justify=tk.LEFT).pack(
            anchor="w", padx=15, pady=(12, 5))
        # Before the list, so that it stays visible when there are many miners.
        footer = tk.Frame(window, bg="white")
        footer.pack(side=tk.BOTTOM, pady=10)

        middle = tk.Frame(window, bg="white")
        middle.pack(fill=tk.BOTH, expand=True, padx=10)
        canvas = tk.Canvas(middle, bg="white", highlightthickness=0)
        scrollbar = tk.Scrollbar(middle, orient="vertical", command=canvas.yview)
        table = tk.Frame(canvas, bg="white")
        canvas.create_window((0, 0), window=table, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        for column, text in enumerate(("Add", "Type", "IP", "Nickname")):
            tk.Label(table, text=text, font=("Arial", 10, "bold"), bg="white").grid(
                row=0, column=column, sticky="w", padx=5, pady=5)
        rows = []
        for row, miner in enumerate(found, start=1):
            chosen = tk.BooleanVar(value=True)
            tk.Checkbutton(table, variable=chosen, bg="white", fg="black", selectcolor="white",
                           activebackground="white", activeforeground="black",
                           command=lambda: update_button()).grid(row=row, column=0, padx=5)
            for column, key in enumerate(("type", "ip"), start=1):
                tk.Label(table, text=miner[key], bg="white", font=("Arial", 10)).grid(
                    row=row, column=column, sticky="w", padx=5)
            entry = tk.Entry(table, width=28)
            entry.insert(0, miner["nickname"])
            entry.grid(row=row, column=3, padx=5, pady=4)
            entry.bind("<Return>", lambda event: add_button.invoke())
            entry.bind("<FocusIn>", lambda event: show(event.widget))
            rows.append((miner, chosen, entry))

        def show(entry):
            """Scroll to a box reached with the Tab key."""
            top, height = canvas.canvasy(0), canvas.winfo_height()
            if entry.winfo_y() < top or entry.winfo_y() + entry.winfo_height() > top + height:
                canvas.yview_moveto((entry.winfo_y() - 5) / max(table.winfo_height(), 1))

        def update_button():
            ticked = any(chosen.get() for _, chosen, _ in rows)
            add_button.config(state=tk.NORMAL if ticked else tk.DISABLED)

        def add():
            picked = [{**miner, "nickname": entry.get().strip()}
                      for miner, chosen, entry in rows if chosen.get()]
            window.destroy()
            added = add_miners(picked)
            if added:
                self.load_miners_from_config()
            for miner in added:
                self.log_message(
                    f"Added {miner['nickname'] or miner['ip']}: {miner['type']} at {miner['ip']}. "
                    f"{advice(miner)}", "success")
            if len(added) < len(picked):
                self.log_message("Miners that were already in the list were left as they are.",
                                 "info")
            self._back_to_settings()

        def cancel():
            window.destroy()
            self.log_message("No miners were added.", "info")
            self._back_to_settings()

        add_button = tk.Button(footer, text="Add", font=("Arial", 10), width=10, bg="gold",
                               command=add)
        add_button.pack(side=tk.LEFT, padx=5)
        tk.Button(footer, text="Cancel", font=("Arial", 10), width=10, command=cancel).pack(
            side=tk.LEFT, padx=5)
        window.protocol("WM_DELETE_WINDOW", cancel)
        self.theme.paint(window)

        window.update_idletasks()
        height = table.winfo_reqheight()
        most = min(400, window.winfo_screenheight() - 300)
        canvas.config(width=table.winfo_reqwidth(), height=min(height, most),
                      scrollregion=(0, 0, table.winfo_reqwidth(), height))
        if height > most:
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y, before=canvas)
            on_wheel(window, lambda event: canvas.yview_scroll(wheel_step(event), "units"))
        window.update_idletasks()
        self._show_centered(window, window.winfo_reqwidth(), window.winfo_reqheight())
        rows[0][2].focus_set()
        rows[0][2].select_range(0, tk.END)

    def load_miners_from_config(self):
        """Loads miners from config.json into the UI."""
        self.tree.delete(*self.tree.get_children())  # Clear existing entries
        self.tree_items_by_ip.clear()     # an edited IP would leave a dead row here
        miners = get_miners()

        for miner in miners:
            values = (
            miner.get("nickname", f"Miner-{miner['ip']}"), miner["type"], miner["ip"],
            *self._no_readings())
            item_id = self.tree.insert("", "end", values=values)
            self.tree_items_by_ip[miner["ip"]] = item_id
            self._show_limits(miner["ip"], miner)

        self._miners_changed()            # before the columns, which make room for the totals
        self._fit_table_rows()
        self._fit_table_columns(grow_only=False)
        self._refresh_links()

        self.log_message(f"Loaded {len(miners)} miners.", "success")

    def _no_readings(self):
        """A dash for every column after Nickname, Type and IP."""
        return ("-",) * (len(self.tree["columns"]) - 3)

    def _fit_table_rows(self):
        """Show every miner without scrolling, within reason.

        The table's height is the user's to set, so it only changes when miners
        were added, and the console gives up the room.
        """
        count, before = len(self.tree.get_children()), self._rows_before
        self._rows_before = count
        self.tree.config(height=max(3, min(count, 10)))
        if before is not None and count > before:
            self._grow_table()

    def _grow_table(self):
        """Give the table the height it needs, taken from the console."""
        self.root.update_idletasks()
        table, console = self._pane_widgets()[:2]
        grow = min(table.winfo_reqheight() - table.winfo_height(),
                   console.winfo_height() - CONSOLE_MIN_HEIGHT)
        if grow > 0:
            console_height = console.winfo_height() - grow
            self.log_panes.paneconfigure(table, height=table.winfo_height() + grow)
            self.log_panes.paneconfigure(console, height=console_height)

    def _miners_changed(self):
        """Bring the totals, and the list in an open settings window, up to date."""
        self._update_totals()

        def update():
            self._page_update_due = False
            if self._update_miners_page:
                self._update_miners_page()

        # Not right away: this can be running from a button on that page. And only
        # once: a second update would start in the middle of the first.
        if self._update_miners_page and not self._page_update_due:
            self._page_update_due = True
            self.root.after_idle(update)

    def _back_to_settings(self):
        """After a dialog, Windows can bring the main window to the front instead."""
        if self.settings_window and self.settings_window.winfo_exists():
            self.settings_window.lift()
            self.settings_window.focus_set()

    def add_miner(self):
        """Opens a window to manually add a miner."""
        add_window = self._new_window("Add Miner")
        tk.Label(add_window, text="Nickname:", bg="white", font=("Arial", 10)).grid(row=0, column=0, sticky="w",
                                                                                    padx=10)
        nickname_entry = tk.Entry(add_window, width=20)
        nickname_entry.grid(row=0, column=1, padx=10, pady=2)

        tk.Label(add_window, text="IP Address:", bg="white", font=("Arial", 10)).grid(row=1, column=0, sticky="w",
                                                                                      padx=10)
        ip_entry = tk.Entry(add_window, width=20)
        ip_entry.grid(row=1, column=1, padx=10, pady=2)

        def add_entry():
            nickname = nickname_entry.get().strip()
            ip = ip_entry.get().strip()
            if not ip:
                messagebox.showerror("Error", "IP Address is required.", parent=add_window)
                return
            if any(miner["ip"] == ip for miner in get_miners()):
                messagebox.showerror("Error", f"{ip} is already in the list.", parent=add_window)
                return

            add_button.config(state=tk.DISABLED, text="Checking\u2026")
            self._in_background(lambda: recognize(ip), lambda found: finish(nickname, ip, found))

        def finish(nickname, ip, found):
            """Add the miner, now that it has said what it is or hasn't answered."""
            if not add_window.winfo_exists():
                return                      # closed while waiting, so not wanted after all
            add_button.config(state=tk.NORMAL, text="Add")
            if any(miner["ip"] == ip for miner in get_miners()):    # found by a scan just now
                messagebox.showerror("Error", f"{ip} is already in the list.", parent=add_window)
                return
            # None if nothing answered; a string if something went wrong.
            model, settings = found[:2] if isinstance(found, tuple) else ("Unknown", {})
            item_id = self.tree.insert("", "end",
                                       values=(nickname, model, ip, *self._no_readings()))
            self.tree_items_by_ip[ip] = item_id  # ✅ Track the new item
            add_miner(model, ip, nickname, settings)
            self._show_limits(ip)
            self._fit_table_rows()
            self._refresh_links()
            self._miners_changed()
            text = f"Miner {nickname or ip} added successfully."
            if isinstance(found, tuple):
                text += f"\n\nIt was recognized as {model}. {advice(settings)}"
            messagebox.showinfo("Success", text, parent=add_window)
            add_window.destroy()
            self._back_to_settings()

        add_button = tk.Button(add_window, text="Add", font=("Arial", 10), width=10,
                               command=add_entry, bg="white")
        add_button.grid(row=2, column=0, columnspan=2, pady=10)
        self.theme.paint(add_window)
        self._show_centered(add_window, 400, 200)
        nickname_entry.focus_set()

    def remove_selected_miner(self):
        """From the right-click menu, which selects the row it was opened on."""
        selected = self.tree.selection()
        if selected:
            self.delete_miner(self.tree.set(selected[0], "IP"), self.root)

    def delete_miner(self, ip, parent):
        """Ask first, then remove a miner from the table and config.json."""
        miner = next((miner for miner in get_miners() if miner["ip"] == ip), {})
        name = f"{miner['nickname']} ({ip})" if miner.get("nickname") else ip
        if not messagebox.askyesno("Remove Miner", f"Are you sure you want to remove {name}?",
                                   parent=parent):
            return

        remove_miner(ip)
        self._unreachable.discard(ip)
        item = self.tree_items_by_ip.pop(ip, None)
        if item and self.tree.exists(item):
            self.tree.delete(item)
        self._refresh_links()
        self._update_selection_outline()
        self.log_message(f"Removed {name}.", "success")
        self._miners_changed()

    def refresh_selected_miner(self):
        """Fetches and updates real-time data for the selected miner."""
        selected_item = self.tree.selection()

        if not selected_item:
            messagebox.showwarning("No Selection", "Please select a miner to refresh.")
            return

        values = self.tree.item(selected_item, "values")
        ip = values[2]  # Extract miner's IP address

        self.log_message(f"Refreshing data for miner at {ip}...", "info")

        self._in_background(lambda: get_system_info(ip),
                            lambda miner_data: self._show_refreshed(ip, miner_data))

    def _show_refreshed(self, ip, miner_data):
        if not isinstance(miner_data, dict):
            self.log_message(f"Error fetching miner data from {ip}: {miner_data}", "error")
            return
        item = self.tree_items_by_ip.get(ip)
        if not item:
            return                          # removed in the meantime

        # Extract real-time values
        new_frequency = miner_data.get("frequency", "-")
        new_voltage = miner_data.get("coreVoltage", "-")
        new_temp = f"{miner_data.get('temp', '-')}°C"
        new_vr_temp = f"{miner_data.get('vrTemp', '-')}°C"
        new_hashrate = hashrate_text(float(miner_data.get('hashRate', 0)))
        new_power = f"{float(miner_data.get('power', 0)):.2f} W"

        for column, value in (("Frequency", new_frequency),
                              ("Voltage mV", new_voltage),
                              ("Temp", new_temp),
                              ("VR Temp", new_vr_temp),
                              ("Hash Rate", new_hashrate),
                              ("Watts", new_power)):
            self.tree.set(item, column, value)
        self._note_live(ip, miner_data)
        self._update_totals()
        self._fit_table_columns()
        self._color_values(ip)

        self.log_message(f"Refreshed data for miner at {ip}.", "success")

    def edit_miner_settings(self):
        """Opens the settings window at the selected miner."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a miner first.")
            return
        self.open_settings(self.tree.set(selected[0], "IP"))

    def open_settings(self, ip=None):
        """The settings window, with tabs for the miners, tuner, display and web server.

        With an ip it shows that miner, ready to edit.
        """
        if self.settings_window and tk.Toplevel.winfo_exists(self.settings_window):
            if self.settings_window.state() == "iconic":
                self.settings_window.deiconify()
            self.settings_window.lift()
            if ip:
                self._show_in_settings(ip)
            return

        window = self.settings_window = self._new_window("Settings")

        def close():
            window.destroy()
            self.settings_window = self._update_miners_page = None

        window.protocol("WM_DELETE_WINDOW", close)

        header = tk.Frame(window, bg="white")
        header.pack(fill=tk.X, padx=10, pady=(10, 0))
        # Before the tabs, so that it stays visible when they don't fit.
        footer = tk.Frame(window, bg="white")
        footer.pack(side=tk.BOTTOM, pady=10)
        save_button = tk.Button(footer, text="Save", font=("Arial", 10), width=10, bg="gold")
        save_button.pack(side=tk.LEFT, padx=5)
        tk.Button(footer, text="Cancel", font=("Arial", 10), width=10, command=close).pack(
            side=tk.LEFT, padx=5)
        body = tk.Frame(window, bg="white")
        body.pack(fill=tk.BOTH, expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)

        tabs, buttons = {}, {}

        def show_tab(name):
            for each, tab in tabs.items():
                chosen = each == name
                tab.grid() if chosen else tab.grid_remove()
                buttons[each].config(font=("Arial", 11, "bold underline" if chosen else "normal"))

        for name in ("Miners", "Tuner", "Display", "Web Server"):
            buttons[name] = tk.Button(header, text=name, width=max(9, len(name) + 1), bg="white", bd=0,
                                      relief=tk.FLAT, highlightthickness=0, cursor="hand2",
                                      font=("Arial", 11),
                                      command=lambda name=name: show_tab(name))
            buttons[name].pack(side=tk.LEFT)
            tabs[name] = tk.Frame(body, bg="white")
            tabs[name].grid(row=0, column=0, sticky="nsew")

        config = load_config()
        page = self._build_miner_settings(tabs["Miners"], config, {})
        readers = {"Tuner": self._build_tuner_settings(tabs["Tuner"], config),
                   "Display": self._build_display_settings(tabs["Display"], config),
                   "Web Server": self._build_web_settings(tabs["Web Server"], config)}

        def update_miners_page():
            """Rebuild the Miners tab if the list changed, keeping what wasn't saved yet."""
            nonlocal page
            config, tab = load_config(), tabs["Miners"]
            if self._listed(config) == page.listed:
                return
            unsaved = page.unsaved()
            for child in tab.winfo_children():
                child.destroy()
            page = self._build_miner_settings(tab, config, unsaved)
            self.theme.paint(tab)
            window.update_idletasks()
            if window.state() == "normal":          # grow if needed, but never shrink
                self._place(window, max(window.winfo_width(),
                                        page.content.winfo_reqwidth() + 48),
                            max(window.winfo_height(), window.winfo_height()
                                - body.winfo_height() + tab.winfo_reqheight()))

        self._update_miners_page = update_miners_page

        def show_miner(ip):
            show_tab("Miners")
            window.update_idletasks()
            page.show(ip)

        self._show_in_settings = show_miner

        def save():
            changes = [page.apply]
            name = "Miners"
            try:
                page.check()
                for name, read in readers.items():
                    changes.append(read())
            except ValueError as error:
                show_tab(name)
                messagebox.showerror("Error", str(error), parent=window)
                return
            # Fresh copy: the theme, a miner's goal or the list of miners may
            # have changed since this window opened.
            config = load_config()
            before = [(miner["ip"], miner["type"]) for miner in config.get("miners", [])]
            for apply in changes:
                apply(config)
            save_config(config)
            self.theme.set(config.get("theme"))
            self._use_heatmap(config)
            for miner in config.get("miners", []):
                item = self.tree_items_by_ip.get(miner["ip"])
                if item and self.tree.exists(item):
                    self.tree.set(item, "Nickname", miner.get("nickname") or "")
                    self._show_limits(miner["ip"], miner)
            if before != [(miner["ip"], miner["type"]) for miner in config.get("miners", [])]:
                self._update_miners_page = None         # it is about to close
                self.load_miners_from_config()
            self._update_totals()
            self._fit_table_columns()
            self._realign_overlays()
            self.log_message("Settings saved.", "success")
            for apply in changes:
                for start in getattr(apply, "afterwards", ()):
                    start()
            close()

        save_button.config(command=save)
        self.theme.paint(window)
        # Sized while all tabs are shown, so it fits the largest one.
        self._size_to_content(window, min_w=900, min_h=320, content=page.content, center=True)
        show_tab("Miners")
        window.deiconify()
        if ip:
            show_miner(ip)

    @staticmethod
    def _keep_or_set(settings, key, value, changed):
        """Store a value from the settings window.

        One that wasn't edited there is only filled in if it's missing, so that
        a change made elsewhere in the meantime isn't undone.
        """
        if changed or key not in settings:
            settings[key] = value

    def _build_tuner_settings(self, tab, config):
        """Fill the Tuner tab.

        Returns a function that reads it. That gives a function which puts what
        was edited into a config, or raises ValueError with a message for the user.
        """
        settings_entries = {}
        settings_fields = {
            "voltage_step": ("Voltage Step (mV):",
                             "Added when a miner is unstable, and removed when trimming for efficiency"),
            "frequency_step": ("Frequency Step (MHz):",
                               "Size of each clock change. Rarely used while safe tiers are on"),
            "monitor_interval": ("Monitor Interval (sec):",
                                 "How often each miner is checked. Can be set per miner"),
            "temp_tolerance": ("Temp Tolerance (°C):",
                               "Stops climbing this far below the miner's Max Temp"),
            "settle_interval": ("Settle Time After Change (sec):",
                                "Longest wait for readings to steady after a change"),
            "min_samples": ("Samples Averaged Per Decision:",
                            "Readings averaged before each decision. More is steadier but slower"),
            "underperformance_ratio": (
                "Min Hashrate vs Expected (0-1):",
                "Below this share of the expected hashrate, a miner counts as unstable"),
            "max_error_percent": (
                "Max Hardware Error (%):",
                "Above this error rate, a miner counts as unstable. Can be set per miner"),
            "power_headroom": ("Power Headroom (0-1):",
                               "Stops climbing at this share of Max Watts (0.97 = 97%)"),
            "max_undervolt_mv": ("Max Undervolt Below Paired (mV):",
                                 "How far the voltage may go below the usual one for a clock"),
            "efficiency_deadband": (
                "Efficiency Deadband (0-1):",
                "Best Efficiency only: smaller gains are ignored (0.02 = 2%)"),
            "efficiency_reprobe_interval": (
                "Efficiency Re-probe (sec):",
                "Wait before searching again, or retrying a clock that failed"),
            "step_down_cooldown": ("Min Seconds Between Back-offs:",
                                   "Shortest gap between step-downs when over a limit"),
            "hold_log_interval": ("Seconds Between 'Holding' Logs:",
                                  "How often the console repeats that a miner is holding steady"),
        }

        # Sensible fallbacks so a config saved before these settings existed
        # still populates the form (the save handler requires integers).
        settings_fallbacks = {
            "settle_interval": 180,
            "min_samples": 4,
            "underperformance_ratio": 0.95,
            "max_error_percent": 3.0,
            "power_headroom": 0.97,
            "max_undervolt_mv": 50,
            "efficiency_deadband": 0.02,
            "efficiency_reprobe_interval": 3600,
            "step_down_cooldown": 20,
            "hold_log_interval": 300,
        }

        form = tk.Frame(tab, bg="white")
        form.pack(anchor="w", padx=17, pady=10)

        def add_row(label, control, help_text):
            row = form.grid_size()[1]
            tk.Label(form, text=label, font=("Arial", 11), bg="white", fg="black").grid(
                row=row, column=0, sticky="w", pady=3)
            control.grid(row=row, column=1, padx=15)
            tk.Label(form, text=help_text, font=("Arial", 9), bg="white", fg="gray").grid(
                row=row, column=2, sticky="w")

        def new_entry(value):
            entry = tk.Entry(form, font=("Arial", 11), width=10, bg="white", fg="black",
                             insertbackground="black")
            entry.insert(0, str(value))
            return entry

        def new_checkbox(variable):
            return tk.Checkbutton(form, variable=variable, bg="white", fg="black",
                                  selectcolor="white", activebackground="white",
                                  activeforeground="black")

        for key, (label_text, help_text) in settings_fields.items():
            value = config.get(key)
            if value in (None, ""):
                value = settings_fallbacks.get(key, "")
            settings_entries[key] = new_entry(value)
            add_row(label_text, settings_entries[key], help_text)

        default_mode_box = ttk.Combobox(form, state="readonly", width=14,
                                        values=["Max Hashrate", "Best Efficiency"])
        default_mode_box.set("Best Efficiency" if config.get("default_tune_mode") == "efficiency"
                             else "Max Hashrate")
        add_row("Default Tuning Goal:", default_mode_box,
                "For miners whose own goal is set to Default")

        enforce_var = tk.BooleanVar(value=config.get("enforce_safe_pairing", False))
        add_row("Enforce Safe Frequency/Voltage Tiers:", new_checkbox(enforce_var),
                "Uses the clock and voltage pairs in cpu_voltage_scaling_safeguards.csv")

        flatline_var = tk.BooleanVar(value=config.get("flatline_detection_enabled", True))
        add_row("Flatline Hashrate Detection:", new_checkbox(flatline_var),
                "Restarts a miner whose hashrate reading is frozen")

        flatline_entry = new_entry(config.get("flatline_hashrate_repeat_count", 5))
        add_row("Flatline Repeat Count:", flatline_entry,
                "Identical readings in a row that count as frozen")

        logon_var = tk.BooleanVar(value=minerautotune.enabled())
        at_logon = logon_var.get()
        if minerautotune.supported():
            box = new_checkbox(logon_var)
            add_row("Start at Logon:", box,
                    "Opens the program when you sign in to Windows. Tuning also needs Auto Start")

        auto_start_var = tk.BooleanVar(value=bool(config.get("auto_start_autotuner", False)))
        add_row("Auto Start:", new_checkbox(auto_start_var),
                "Starts autotuning by itself when the program opens")

        message_log_var = tk.BooleanVar(value=config.get("message_log_enabled", True))
        add_row("Keep Message Logs:", new_checkbox(message_log_var),
                "Saves the console and every error to a daily file in the log folder")

        days_entry = new_entry(config.get("data_log_retention_days", 14))
        add_row("Days to Keep Logs:", days_entry,
                "Older daily files are deleted, both messages and miner readings")

        log_folder = os.path.abspath(log_directory(config))
        folder_box = tk.Frame(form, bg="white")
        folder_entry = tk.Entry(folder_box, font=("Arial", 11), width=48, bg="white", fg="black",
                                insertbackground="black")
        folder_entry.insert(0, log_folder)
        folder_entry.pack(side=tk.LEFT)

        def browse():
            chosen_folder = filedialog.askdirectory(
                parent=tab.winfo_toplevel(), title="Log Folder",
                initialdir=folder_entry.get().strip() or log_folder)
            if chosen_folder:
                folder_entry.delete(0, tk.END)
                folder_entry.insert(0, os.path.normpath(chosen_folder))

        browse_button = tk.Button(folder_box, text="Browse\u2026", font=("Arial", 10), width=9,
                                  command=browse)
        browse_button.pack(side=tk.LEFT, padx=10)
        row = form.grid_size()[1]
        tk.Label(form, text="Log Folder:", font=("Arial", 11), bg="white", fg="black").grid(
            row=row, column=0, sticky="w", pady=3)
        folder_box.grid(row=row, column=1, columnspan=2, padx=(15, 0), sticky="w")
        tk.Label(form, text="Your logs are being moved now" if self._moving_logs else
                 "Your logs move along. Blank uses the logs folder in the program's folder",
                 font=("Arial", 9), bg="white", fg="gray").grid(
            row=row + 1, column=1, columnspan=2, padx=(15, 0), sticky="w")
        if self._moving_logs:
            folder_entry.config(state=tk.DISABLED)
            browse_button.config(state=tk.DISABLED)

        entries = {key: (entry, settings_fields[key][0], self._number, "a number")
                   for key, entry in settings_entries.items()}
        entries["flatline_hashrate_repeat_count"] = (flatline_entry, "Flatline Repeat Count:",
                                                     int, "a whole number")
        entries["data_log_retention_days"] = (days_entry, "Days to Keep Logs:", self._days,
                                              "a whole number of 1 or more")
        choices = {
            "default_tune_mode": lambda: ("efficiency" if default_mode_box.get().startswith("Best")
                                          else "max_hash"),
            "enforce_safe_pairing": enforce_var.get,
            "flatline_detection_enabled": flatline_var.get,
            "auto_start_autotuner": auto_start_var.get,
            "message_log_enabled": message_log_var.get,
        }
        shown = {key: entry.get() for key, (entry, *_) in entries.items()}
        chosen = {key: choice() for key, choice in choices.items()}

        def read():
            settings = {}
            for key, (entry, label, convert, kind) in entries.items():
                text = entry.get()
                try:
                    settings[key] = convert(text.strip()), text != shown[key]
                except ValueError:
                    raise ValueError(f"{label.rstrip(':')} must be {kind}. "
                                     "Nothing was saved.") from None
            for key, choice in choices.items():
                settings[key] = choice(), choice() != chosen[key]

            def apply(config):
                for key, (value, changed) in settings.items():
                    self._keep_or_set(config, key, value, changed)

            # These take a moment, so they run once the rest is saved.
            apply.afterwards = []
            if logon_var.get() != at_logon:
                on = logon_var.get()
                apply.afterwards.append(lambda: self._set_start_at_logon(on))
            folder = os.path.abspath(os.path.expanduser(folder_entry.get().strip()
                                                        or DEFAULT_LOG_DIR))
            if folder != log_folder:
                apply.afterwards.append(lambda: self._move_logs(folder))
            return apply

        return read

    def _set_start_at_logon(self, on):
        def done(error):
            if error:
                self.log_message(f"Could not change Start at Logon: {error}", "error")
                messagebox.showerror("Start at Logon", f"Could not change it.\n\n{error}",
                                     parent=self.root)
            else:
                self.log_message("The program opens when you sign in to Windows." if on else
                                 "The program no longer opens when you sign in to Windows.",
                                 "success")

        self._in_background(lambda: minerautotune.set_enabled(on), done)

    def _move_logs(self, folder):
        """Use another folder for the logs and take the existing ones along."""
        if self._moving_logs:
            return
        self._moving_logs = True
        old = log_directory(load_config())
        new = DEFAULT_LOG_DIR if folder == os.path.abspath(DEFAULT_LOG_DIR) else folder

        def save():
            config = load_config()
            config["data_log_dir"] = new
            save_config(config)

        def work():
            with self.adjust_graph.history_lock:
                return move_logs(old, new, save)

        def done(left):
            self._moving_logs = False
            if isinstance(left, str):           # what went wrong
                self.log_message(f"The logs stay in {os.path.abspath(old)}. {left}", "error")
                messagebox.showerror("Log Folder", "The logs could not be moved, so the old "
                                     f"folder stays in use.\n\n{left}", parent=self.root)
                return
            self.adjust_graph.moved(new)
            self.log_message(f"The logs are now in {folder}.", "success")
            if left:
                self.log_message(f"Copied, but still in the old folder too, because they are in "
                                 f"use: {', '.join(left)}", "warning")

        self.log_message(f"Moving the logs to {folder}\u2026", "info")
        self._in_background(work, done)

    @staticmethod
    def _days(text):
        days = int(text)
        if days < 1:
            raise ValueError
        return days

    @staticmethod
    def _number(text):
        """A whole number stays whole; int() alone rejects fractions."""
        try:
            return int(text)
        except ValueError:
            return float(text)

    def _build_display_settings(self, tab, config):
        """Fill the Display tab. Returns the same as _build_tuner_settings."""
        form = tk.Frame(tab, bg="white")
        form.pack(anchor="w", padx=17, pady=10)
        bold, small = ("Arial", 10, "bold"), ("Arial", 9)
        now = heatmap.load(config)

        def put(text, row, column, font=("Arial", 11), fg="black", parent=form, **options):
            label = tk.Label(parent, text=text, font=font, bg="white", fg=fg, justify=tk.LEFT)
            label.grid(row=row, column=column, sticky="w", **{"pady": 3, **options})
            return label

        def new_checkbox(parent, variable, text=""):
            return tk.Checkbutton(parent, variable=variable, text=text, font=("Arial", 10),
                                  bg="white", fg="black", selectcolor="white",
                                  activebackground="white", activeforeground="black")

        def new_entry(parent, value):
            entry = tk.Entry(parent, font=("Arial", 11), width=7, bg="white", fg="black",
                             insertbackground="black")
            entry.insert(0, value if isinstance(value, (int, float)) else "")
            return entry

        names = {choice: label for label, choice in theme.CHOICES}
        put("Theme:", 0, 0)
        theme_box = ttk.Combobox(form, state="readonly", width=15, values=list(names.values()))
        theme_box.set(names[self.theme.choice])
        theme_box.grid(row=0, column=1, columnspan=11, sticky="w", padx=15)

        color_var = tk.BooleanVar(value=now.enabled)
        put("Color the Values:", 1, 0)
        new_checkbox(form, color_var).grid(row=1, column=1, columnspan=11, sticky="w", padx=10)
        put("Columns to Color:", 2, 0)
        choices = tk.Frame(form, bg="white")
        choices.grid(row=2, column=1, columnspan=11, sticky="w", padx=10)
        column_vars = {}
        for key, title, _ in heatmap.COLUMNS:
            column_vars[key] = tk.BooleanVar(value=now.columns[key])
            new_checkbox(choices, column_vars[key], title).pack(side=tk.LEFT, padx=(0, 6))

        # (key, title, lowest and highest that can be entered)
        red_fields = (("chip", "Chip (\u00b0C)", 1, 150), ("vr", "VR (\u00b0C)", 1, 150),
                      ("watts", "Watts", 1, 1000), ("jth", "J/TH", 1, 1000),
                      ("freq", "Freq (MHz)", 1, 5000), ("volt", "Volt (mV)", 1, 5000),
                      ("errors", "Err %", 0.1, 100))
        fields = ([("red", *field) for field in red_fields]
                  + [("blue", *field) for field in red_fields if field[0] in ("freq", "volt")])
        last_column = len(fields) + 1
        max_errors = config.get("max_error_percent")
        if not isinstance(max_errors, (int, float)) or max_errors <= 0:
            max_errors = ranges.DEFAULT_MAX_ERRORS
        kinds = {}                          # miner type -> the miners of that type
        for miner in config.get("miners", []):
            kinds.setdefault(miner.get("type") or "", []).append(miner)
        entries, built_in = {}, {}          # setting's path -> its box; type -> label
        if kinds:
            put("Values That Turn Red", 3, 1, bold, columnspan=len(red_fields), padx=(15, 0))
            put("Values That Turn Blue", 3, len(red_fields) + 1, bold, columnspan=2,
                padx=(15, 0))
            form.rowconfigure(3, pad=14)
            for column, title in enumerate(("Miner Type", *(field[2] for field in fields),
                                            "Built-in")):
                put(title, 4, column, bold, padx=(0 if column == 0 else 15, 0))
        for row, (kind, miners) in enumerate(kinds.items(), start=5):
            put(kind or "Unknown type", row, 0)
            for column, (part, key, *_) in enumerate(fields, start=1):
                own = getattr(now, part).get(kind)
                entry = new_entry(form, own.get(key) if isinstance(own, dict) else None)
                if key == "vr" and miners[0].get("api") == "mujina":
                    entry.config(state=tk.DISABLED)         # it reports no VR temperature
                entry.grid(row=row, column=column, padx=(15, 0), sticky="w")
                entries[part, kind, key] = entry
            built_in[kind] = put("", row, last_column, small, padx=(15, 0), pady=1)
        if kinds:
            put("Blank uses the built-in value. These only change colors, not the tuner's "
                "limits. Errors are blue at 0.\n"
                "Firmware is green when up to date and orange when a newer version is available.",
                5 + len(kinds), 0, small, "gray", columnspan=last_column + 1)

        # The colors, and how far below red each one is.
        scale = tk.Frame(tab, bg="white")
        scale.pack(anchor="w", padx=17, pady=(4, 10))
        order = tuple(reversed(heatmap.NAMES))              # red first
        put("Colors", 0, 0, bold, parent=scale)
        for column, name in enumerate(order, start=1):
            put(name.capitalize(), 0, column, bold, parent=scale, padx=(15, 0))
        picked_colors, swatches = {}, {}

        def show_color(place, color):
            picked_colors[place] = color
            swatches[place].itemconfig("color", fill=color)

        def pick(place):
            _, color = colorchooser.askcolor(
                picked_colors[place], parent=tab.winfo_toplevel(),
                title=f"{place[1].capitalize()}, {place[0]} theme")
            if color:
                show_color(place, color.lower())

        for row, shade in enumerate((theme.LIGHT, theme.DARK), start=1):
            put(f"{shade.capitalize()} Theme", row, 0, parent=scale)
            for column, name in enumerate(order, start=1):
                place = shade, name
                # Drawn, because the theme changes the colors of widgets.
                swatch = swatches[place] = tk.Canvas(scale, width=58, height=18, bg="white",
                                                     highlightthickness=0, cursor="hand2")
                swatch.create_rectangle(0, 0, 57, 17, outline="#8c8c8c", tags="color")
                swatch.bind("<Button-1>", lambda event, place=place: pick(place))
                swatch.grid(row=row, column=column, padx=(15, 0), sticky="w")
                show_color(place, now.colors[shade][heatmap.NAMES.index(name)])

        step_titles = {"temps": "Temp and VR Temp (\u00b0C)", "power": "Watts and J/TH (%)",
                       "range": "Freq, Volt and Errors (%)"}
        for row, (kind, title) in enumerate(step_titles.items(), start=3):
            put(title, row, 0, parent=scale)
            put("0", row, 1, parent=scale, padx=(17, 0))
            for column, name in enumerate(order[1:], start=2):
                entry = new_entry(scale, now.steps[kind][heatmap.NAMES.index(name)])
                entry.grid(row=row, column=column, padx=(15, 0), sticky="w")
                entries["steps", kind, name] = entry
        put("Click a color to change it. The numbers are how far below red each color is. For "
            "Freq, Volt and Errors, 100 is the value that turns blue.",
            6, 0, small, "gray", parent=scale, columnspan=9)

        def reset():
            """Put the built-in values in the boxes. Nothing changes until Save."""
            color_var.set(True)
            for variable in column_vars.values():
                variable.set(True)
            for (part, kind, key), entry in entries.items():
                entry.delete(0, tk.END)
                if part == "steps":
                    entry.insert(0, heatmap.STEPS[kind][heatmap.NAMES.index(key)])
            for shade, name in swatches:
                show_color((shade, name),
                           theme.HEAT_COLORS[shade][heatmap.NAMES.index(name)])

        tk.Button(scale, text="Built-in Colors and Values", font=("Arial", 10),
                  command=reset).grid(row=7, column=0, columnspan=9, sticky="w", pady=(8, 0))

        def show_built_in():
            """A NerdQAxe's values are known once the Miners tab has read them."""
            if form.winfo_exists():
                for kind, label in built_in.items():
                    texts = dict.fromkeys(ranges.built_in_text(miner, max_errors)
                                          for miner in kinds[kind])
                    label.config(text="\nor ".join(texts))
                self.root.after(500, show_built_in)

        show_built_in()
        shown = {place: entry.get() for place, entry in entries.items()}
        shown_colors, shown_theme = dict(picked_colors), theme_box.get()

        def number(place, title, lowest, highest, or_blank=True):
            """What is in a box, or None if it is blank."""
            text = entries[place].get().strip()
            try:
                value = self._number(text) if text or not or_blank else None
                if value is not None and not lowest <= value <= highest:
                    raise ValueError
                return value
            except ValueError:
                raise ValueError(f"{place[1] or 'Unknown type'}: {title} must be a number from "
                                 f"{lowest} to {highest}{', or blank' if or_blank else ''}. "
                                 "Nothing was saved.") from None

        def read_types(edited):
            details = {(part, key): rest for part, key, *rest in fields}
            for place in entries:
                part, kind, key = place
                if part != "steps" and entries[place].get() != shown[place]:
                    title, lowest, highest = details[part, key]
                    turns = "" if part == "red" else "the blue "
                    edited[place] = number(place, turns + title, lowest, highest)
            for part, kind, key in list(edited):
                if key not in ("freq", "volt"):
                    continue
                miner = kinds[kind][0]
                title, lowest, highest = details["red", key]
                own = {name: number((name, kind, key), title, lowest, highest)
                       for name in ("red", "blue")}
                red = own["red"] or ranges.red_values(miner, None, {})[key]
                if red and own["blue"] and own["blue"] >= red:
                    raise ValueError(f"{kind or 'Unknown type'}: the blue {title} must be lower "
                                     f"than the red one ({red:g}). Nothing was saved.")

        def read_steps(edited):
            for kind, title in step_titles.items():
                places = [("steps", kind, name) for name in order[1:]]
                if all(entries[place].get() == shown[place] for place in places):
                    continue
                values = []
                for place in places:
                    try:
                        values.append(self._number(entries[place].get().strip()))
                    except ValueError:
                        values.append(0)
                if not all(near < far <= 100 for near, far in zip([0, *values], values)):
                    raise ValueError(f"{title}: the numbers must go up from Orange to Blue, "
                                     "from above 0 to at most 100. Nothing was saved.")
                for place, value in zip(places, values):
                    built = heatmap.STEPS[kind][heatmap.NAMES.index(place[2])]
                    edited[place] = None if value == built else value

        def read():
            edited = {}                     # setting's path -> new value; None for built-in
            read_types(edited)
            read_steps(edited)
            for place, color in picked_colors.items():
                if color != shown_colors[place]:
                    shade, name = place
                    built = theme.HEAT_COLORS[shade][heatmap.NAMES.index(name)]
                    edited["colors", shade, name] = None if color == built else color
            for key, variable in column_vars.items():
                if variable.get() != now.columns[key]:
                    edited["columns", key] = None if variable.get() else False
            picked, enabled = theme_box.get(), color_var.get()

            def apply(config):
                self._keep_or_set(config, "theme",
                                  next(c for c, label in names.items() if label == picked),
                                  picked != shown_theme)
                if not isinstance(config.get("heatmap"), dict):
                    config["heatmap"] = {}
                self._keep_or_set(config["heatmap"], "enabled", enabled, enabled != now.enabled)
                for path, value in edited.items():
                    heatmap.store(config, path, value)

            return apply

        return read

    def _build_web_settings(self, tab, config):
        """Fill the Web Server tab. Returns the same as _build_tuner_settings."""
        now = webserver.settings(config)
        form = tk.Frame(tab, bg="white")
        form.pack(anchor="w", padx=17, pady=10)
        small = ("Arial", 9)

        def add_row(label, control, help_text):
            row = form.grid_size()[1]
            tk.Label(form, text=label, font=("Arial", 11), bg="white", fg="black").grid(
                row=row, column=0, sticky="w", pady=3)
            control.grid(row=row, column=1, sticky="w", padx=15)
            tk.Label(form, text=help_text, font=small, bg="white", fg="gray").grid(
                row=row, column=2, sticky="w")

        def new_entry(value, **options):
            entry = tk.Entry(form, font=("Arial", 11), width=19, bg="white", fg="black",
                             insertbackground="black", **options)
            entry.insert(0, str(value))
            return entry

        def new_checkbox(variable):
            return tk.Checkbutton(form, variable=variable, bg="white", fg="black",
                                  selectcolor="white", activebackground="white",
                                  activeforeground="black", padx=0)

        enabled_var = tk.BooleanVar(value=now.enabled)
        add_row("Web Server:", new_checkbox(enabled_var),
                "Runs the web page while this program is open")
        places = ("This computer only", "Home network")
        place_box = ttk.Combobox(form, state="readonly", width=19, values=places)
        place_box.set(places[now.network])
        add_row("Open From:", place_box,
                "Home network also lets phones and other computers open it")
        port_entry = new_entry(now.port)
        add_row("Port:", port_entry,
                "The last part of the page's address. Change it if another program uses it")
        ask_var = tk.BooleanVar(value=now.ask_password)
        add_row("Ask for Password:", new_checkbox(ask_var),
                "The browser asks for the user name and password below")
        user_entry = new_entry(now.user)
        add_row("User Name:", user_entry, "")
        password_entry = new_entry("", show="\u2022")
        add_row("Password:", password_entry,
                "Blank keeps the one you have. It can't be shown" if now.password else
                "None is set yet")
        changes_var = tk.BooleanVar(value=now.allow_changes)
        add_row("Allow Changes:", new_checkbox(changes_var),
                "Off makes the page view-only: no Start, Stop, restarts or settings")
        refresh_entry = new_entry(now.refresh)
        add_row("Refresh Every (sec):", refresh_entry, "How often the page reads the miners")
        lines_entry = new_entry(now.lines)
        add_row("Console Lines:", lines_entry, "How many console lines the page shows")

        row = form.grid_size()[1]
        warning = tk.Label(form, font=("Arial", 10), bg=theme.WARNING, fg="black", padx=6, pady=3,
                           text="Without a password, anyone on your network can change your "
                                "miners' settings.")
        warning.grid(row=row, column=0, columnspan=3, sticky="w", pady=(10, 0))
        status = tk.Label(form, font=("Arial", 11), bg="white", fg="black")
        status.grid(row=row + 1, column=0, columnspan=3, sticky="w", pady=(10, 0))
        link = tk.Label(form, font=("Arial", 11, "underline"), bg="white", fg="#0055cc",
                        cursor="hand2")
        link.grid(row=row + 2, column=0, columnspan=3, sticky="w")
        link.bind("<Button-1>", lambda event: webbrowser.open(link.cget("text")))
        tk.Label(form, font=small, bg="white", fg="gray", justify=tk.LEFT,
                 text="The page uses plain http, so your network can see the password when you "
                      "sign in.\nNever make the page reachable from the internet.").grid(
            row=row + 3, column=0, columnspan=3, sticky="w", pady=(10, 0))

        def update():
            """Show the warning for what is chosen, and how the page is doing."""
            if not form.winfo_exists():
                return
            if place_box.get() == places[1] and changes_var.get() and not ask_var.get():
                warning.grid()
            else:
                warning.grid_remove()
            url, problem = webserver.server.url, webserver.server.problem
            status.config(text="The page is running at:" if url else problem or "The page is off.")
            link.config(text=url or "")
            self.root.after(300, update)

        update()

        def whole_number(entry, label, key):
            low, high = webserver.LIMITS[key]
            try:
                value = int(entry.get().strip())
            except ValueError:
                value = None
            if value is None or not low <= value <= high:
                raise ValueError(f"{label} must be a whole number from {low} to {high}. "
                                 "Nothing was saved.")
            return value

        def read():
            password = password_entry.get()
            chosen = {
                "enabled": enabled_var.get(),
                "network": place_box.get() == places[1],
                "port": whole_number(port_entry, "Port", "port"),
                "ask_password": ask_var.get(),
                "user": user_entry.get().strip(),
                "allow_changes": changes_var.get(),
                "refresh": whole_number(refresh_entry, "Refresh Every", "refresh"),
                "lines": whole_number(lines_entry, "Console Lines", "lines"),
            }
            if chosen["ask_password"] and not (password or now.password):
                raise ValueError("Enter a password for the web page, or untick Ask for "
                                 "Password. Nothing was saved.")
            if chosen["ask_password"] and (not chosen["user"] or ":" in chosen["user"]):
                raise ValueError("The web page needs a User Name, without a colon. "
                                 "Nothing was saved.")
            changed = {key: value for key, value in chosen.items() if value != getattr(now, key)}
            if password:
                changed["password"] = webserver.hash_password(password)

            def apply(config):
                if changed:
                    old = config.get("web_server")
                    # All of them, so that the version without a window does the same.
                    config["web_server"] = {**chosen, "password": now.password,
                                            **(old if isinstance(old, dict) else {}), **changed}

            apply.afterwards = [self._run_web_server] if changed else []
            return apply

        return read

    def _run_web_server(self):
        """Start, restart or stop the web page, as the settings say."""
        chosen = webserver.settings(load_config())
        was_on = webserver.server.url is not None

        def work():
            if self.exiting:
                return None
            if chosen.enabled:
                return webserver.server.start(headless.app, chosen)
            return webserver.server.stop()

        def done(problem):
            if problem:
                self.log_message(f"The web page could not start. {problem}", "error")
            elif webserver.server.url:
                self.log_message(f"The web page is at {webserver.server.url}", "success")
            elif was_on:
                self.log_message("The web page is off.", "success")

        self._in_background(work, done)

    def _in_window(self, work):
        """Call work() in the window's own thread, from another one. Returns its result."""
        answer = queue.Queue()
        self.root.after(0, lambda: answer.put(work()))
        return answer.get(timeout=10)

    def page_start(self):
        """Start, from the web page. Returns (message, HTTP status)."""
        if self.running:
            return "Autotuner is already running.", 400
        try:
            problem = self._in_window(lambda: self.start_autotuning(from_page=True))
        except (queue.Empty, tk.TclError, RuntimeError):
            return "The program's window didn't answer.", 503
        return (problem, 400) if problem else ("Autotuning started.", 200)

    def page_stop(self):
        """Stop, from the web page."""
        self.root.after(0, lambda: self.running and self.stop_autotuning())

    def page_changed_list(self):
        """The web page added, removed or renamed a miner."""
        self.root.after(0, self.load_miners_from_config)

    def page_changed_settings(self):
        """The web page changed settings; a miner may be enabled now, or no longer."""
        self.root.after(0, self._update_totals)

    @staticmethod
    def _listed(config):
        """What the Miners tab has to be built again for when it changes elsewhere."""
        return [(miner["ip"], miner.get("nickname"), miner.get("type"), miner.get("api"),
                 miner.get("app_autotune"),
                 *(miner.get(field) for field, _, _ in EDITABLE_COLUMNS.values()))
                for miner in config.get("miners", [])]

    def _build_miner_settings(self, tab, config, edits):
        """Fill the Miners tab: a row for each miner and the table of suggested ranges.

        edits: what unsaved() gave for an earlier version of the tab, or {}.
        Returns check, which raises ValueError with a message for the user if
        something can't be saved; apply, which puts what was edited into a config;
        unsaved, which gives the edits as {ip: {field: text}}; show, which goes to a
        miner's row; content, the frame that decides how large the window should be;
        and listed, the miners it shows.
        """
        miners = config.get("miners", [])
        container = tk.Frame(tab, bg="white")
        container.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        canvas = tk.Canvas(container, bg="white")
        scrollbar = tk.Scrollbar(container, orient="vertical", command=canvas.yview)
        scrollable_frame = tk.Frame(canvas, bg="white")

        scrollable_frame.bind(
            "<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )

        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        across = tk.Scrollbar(container, orient="horizontal", command=canvas.xview)

        def scrolled_across(first, last):
            """Show the lower scrollbar only on a screen that is too narrow for all columns."""
            across.set(first, last)
            if float(first) > 0 or float(last) < 1:
                across.pack(side="bottom", fill="x", before=canvas)
            else:
                across.pack_forget()

        canvas.configure(yscrollcommand=scrollbar.set, xscrollcommand=scrolled_across)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        headers = ["Enable", "Miner", "Min Freq", "Max Freq", "Start Freq", "Min Volt", "Max Volt", "Start Volt",
                   "Max Temp", "Max Watts", "Max VR Temp", "Max Err %", "Poll Sec", "Goal", "Actions"]

        # Tuning objective: label shown in the dropdown -> value stored in config.json
        TUNE_MODE_LABELS = {
            "Default": "",
            "Max Hashrate": "max_hash",
            "Best Efficiency": "efficiency",
        }
        TUNE_MODE_VALUES = {v: k for k, v in TUNE_MODE_LABELS.items()}

        if not miners:
            tk.Label(scrollable_frame, text="No miners yet. Use Scan Network or Add Miner.",
                     font=("Arial", 10), bg="white", fg="black").grid(
                row=0, column=0, columnspan=len(headers) + 1, sticky="w", padx=5, pady=10)
        for col_idx, header in enumerate(headers if miners else ()):
            tk.Label(scrollable_frame, text=header, font=("Arial", 10, "bold"), bg="white", fg="black").grid(
                row=0, column=col_idx, padx=5, pady=5
            )

        settings_entries = {}
        # Nickname, IP and type, and the switches of a Nano 3S. Not in settings_entries:
        # Copy and Paste leave them.
        own_entries, switches = {}, {}
        selected_miners = {}
        clipboard = {}
        enable_checkboxes = {}
        mode_selectors = {}
        shown = {}                          # what the boxes held when the window opened

        def copy_row(row_idx):
            nonlocal clipboard
            clipboard = {field: settings_entries[row_idx][field].get() for field in settings_entries[row_idx]}
            clipboard["__tune_mode"] = mode_selectors[row_idx].get()

        def paste_row(row_idx):
            if not clipboard:
                messagebox.showwarning("No Data", "No row has been copied yet.")
                return

            for field, entry in settings_entries[row_idx].items():
                if field in clipboard:
                    entry.delete(0, tk.END)
                    entry.insert(0, clipboard[field])

            if "__tune_mode" in clipboard:
                mode_selectors[row_idx].set(clipboard["__tune_mode"])

            check_row(row_idx)

        # Blank in these means "inherit the global value", so they must not
        # count as missing - otherwise leaving them empty, which is the normal
        # case, would keep the miner's Enable box greyed out forever.
        OPTIONAL_FIELDS = OPTIONAL_LIMITS | {"monitor_interval"}

        def validate_miner_settings(row_idx):
            if miners[row_idx - 1].get("api") == "mujina":
                return  # blank limits are fine; the tuner checks them itself
            has_empty_values = any(entry.get() == ""
                                   for field, entry in settings_entries[row_idx].items()
                                   if field not in OPTIONAL_FIELDS)
            if has_empty_values:
                selected_miners[row_idx].set(False)
                enable_checkboxes[row_idx].config(state=tk.DISABLED)
            else:
                enable_checkboxes[row_idx].config(state=tk.NORMAL)

        found = {miner["ip"]: ranges.last(miner) or ranges.fixed(miner) for miner in miners}

        def check_row(row_idx):
            validate_miner_settings(row_idx)
            limits = found[miners[row_idx - 1]["ip"]]
            for key, _, fields in ranges.SETTINGS:
                for field in fields:
                    entry = settings_entries[row_idx][field]
                    self.theme.mark(entry, entry["state"] == tk.NORMAL
                                    and ranges.outside(limits.get(key), entry.get()))

        for row_idx, miner in enumerate(miners, start=1):
            var = tk.BooleanVar(value=miner.get("enabled", False))
            chk = tk.Checkbutton(scrollable_frame, variable=var, bg="white", fg="black", selectcolor="white",
                                 activebackground="white", activeforeground="black")
            line = 2 * row_idx - 1          # below it is room for what only some miners have
            chk.grid(row=line, column=0, padx=5, pady=5)
            selected_miners[row_idx] = var
            enable_checkboxes[row_idx] = chk

            def own_entry(parent, text, width):
                entry = tk.Entry(parent, bg="white", fg="black", insertbackground="black",
                                 width=width)
                entry.insert(0, text)
                entry.pack(side=tk.LEFT, padx=(0, 8))
                return entry

            name_cell = tk.Frame(scrollable_frame, bg="white")
            name_cell.grid(row=line, column=1, padx=5, pady=5, sticky="w")
            own_entries[row_idx] = {"nickname": own_entry(name_cell, miner.get("nickname") or "", 20),
                                    "ip": own_entry(name_cell, miner["ip"], 15)}
            extra = tk.Frame(scrollable_frame, bg="white")
            kind = miner.get("type") or ""
            # A miner that says what it is needs no box; those types end in the chip's name.
            if not miner_type.known(miner["ip"]) and not kind.endswith(")"):
                tk.Label(extra, text="Miner type:", bg="white", fg="black",
                         font=("Arial", 10)).pack(side=tk.LEFT, padx=(0, 5))
                own_entries[row_idx]["type"] = own_entry(extra, kind, 30)
            switches[row_idx] = {}
            if miner.get("api") == "mujina":
                switches[row_idx] = self._add_switches(extra, miner)
            if extra.winfo_children():
                extra.grid(row=line + 1, column=1, columnspan=len(headers), padx=5, pady=(0, 8),
                           sticky="w")

            # Both trailing fields are optional per-miner overrides: blank means
            # "use the global setting", so they must be allowed to stay empty.
            fields = ["min_freq", "max_freq", "start_freq", "min_volt", "max_volt",
                      "start_volt", "max_temp", "max_watts", "max_vr_temp",
                      "max_error_percent", "monitor_interval"]

            miner_settings = {}

            for col_idx, field in enumerate(fields, start=2):
                entry = tk.Entry(scrollable_frame, bg="white", fg="black", insertbackground="black", width=10)
                entry.insert(0, miner.get(field, ""))
                entry.grid(row=line, column=col_idx, padx=5, pady=5)
                miner_settings[field] = entry
                entry.bind("<KeyRelease>", lambda event, idx=row_idx: check_row(idx))

            settings_entries[row_idx] = miner_settings
            shown[row_idx] = {field: entry.get() for field, entry in
                              (*miner_settings.items(), *own_entries[row_idx].items())}
            shown[row_idx].update((key, switch.get()) for key, switch in switches[row_idx].items())

            mode_box = ttk.Combobox(scrollable_frame, state="readonly", width=14,
                                    values=list(TUNE_MODE_LABELS.keys()))
            mode_box.set(TUNE_MODE_VALUES.get(miner.get("tune_mode", ""), "Default"))
            mode_box.grid(row=line, column=len(fields) + 2, padx=5, pady=5)
            mode_selectors[row_idx] = mode_box
            shown[row_idx]["tune_mode"] = mode_box.get()

            copy_button = tk.Button(scrollable_frame, text="Copy", font=("Arial", 8), width=10,
                                    command=lambda idx=row_idx: copy_row(idx))
            paste_button = tk.Button(scrollable_frame, text="Paste", font=("Arial", 8), width=10,
                                     command=lambda idx=row_idx: paste_row(idx))

            copy_button.grid(row=line, column=len(fields) + 3, padx=2, pady=5)
            paste_button.grid(row=line, column=len(fields) + 4, padx=2, pady=5)

            for field, value in edits.get(miner["ip"], {}).items():
                if field == "tune_mode":
                    mode_box.set(value)
                elif field == "enabled":
                    var.set(value)
                elif field in switches[row_idx]:
                    switches[row_idx][field].set(value)
                else:
                    entry = own_entries[row_idx].get(field) or miner_settings.get(field)
                    if entry:
                        entry.delete(0, tk.END)
                        entry.insert(0, value)

            if switches[row_idx]:
                # It reports no VR temp, and the other limits only count when the
                # app does the tuning.
                def lock_limits(*_, entries=miner_settings, tuning=switches[row_idx]["app_autotune"]):
                    for field, entry in entries.items():
                        used = field == "monitor_interval" or (
                            field != "max_vr_temp" and tuning.get())
                        entry.config(state=tk.NORMAL if used else tk.DISABLED)

                switches[row_idx]["app_autotune"].trace_add("write", lock_limits)
                lock_limits()
            validate_miner_settings(row_idx)

        def unsaved():
            changed = {}
            for idx, miner in enumerate(miners, start=1):
                now = {field: entry.get() for field, entry in settings_entries[idx].items()}
                now["tune_mode"] = mode_selectors[idx].get()
                now.update((field, entry.get()) for field, entry in own_entries[idx].items())
                now.update((key, switch.get()) for key, switch in switches[idx].items())
                changed[miner["ip"]] = {field: value for field, value in now.items()
                                        if value != shown[idx][field]}
                if selected_miners[idx].get() != miner.get("enabled", False):
                    changed[miner["ip"]]["enabled"] = selected_miners[idx].get()
            return changed

        def _miner_number(text):
            """Entry text -> int, float, or "" for blank/unparseable."""
            text = (text or "").strip()
            if not text:
                return ""
            try:
                return int(text)
            except ValueError:
                pass
            try:
                return float(text)
            except ValueError:
                return ""

        def check():
            addresses = [own_entries[idx]["ip"].get().strip() for idx in own_entries]
            for miner, address in zip(miners, addresses):
                if address == miner["ip"]:
                    continue
                others = list(addresses)
                others.remove(address)
                problem = address_problem(address, others)
                if problem:
                    show(miner["ip"], "ip")
                    raise ValueError(problem)

        def show(ip, field="nickname"):
            """Go to a miner's row, ready to type in one of its boxes."""
            for idx, miner in enumerate(miners, start=1):
                if miner["ip"] == ip:
                    entry = own_entries[idx][field]
                    canvas.xview_moveto(0)
                    top, height = canvas.canvasy(0), canvas.winfo_height()
                    y = entry.master.winfo_y()
                    if not top <= y <= top + height - 60:
                        canvas.yview_moveto(max(0, y - 30) / max(1, scrollable_frame.winfo_height()))
                    entry.focus_set()
                    entry.selection_range(0, tk.END)
                    entry.icursor(tk.END)

        def apply(config):
            current = {miner["ip"]: miner for miner in config.get("miners", [])}
            for idx, miner in enumerate(miners, start=1):
                target = current.get(miner["ip"])
                if target is None:
                    continue                # removed while the window was open
                for field, entry in settings_entries[idx].items():
                    # isdigit() was rejecting anything with a decimal point,
                    # so a Max Err % of 0.5 silently saved as blank.
                    self._keep_or_set(target, field, _miner_number(entry.get()),
                                      entry.get() != shown[idx][field])
                mode = mode_selectors[idx].get()
                self._keep_or_set(target, "tune_mode", TUNE_MODE_LABELS.get(mode, ""),
                                  mode != shown[idx]["tune_mode"])
                own = (*own_entries[idx].items(), *switches[idx].items())
                for field, value in ((field, box.get()) for field, box in own):
                    if value != shown[idx][field]:
                        target[field] = value.strip() if isinstance(value, str) else value
                enabled = selected_miners[idx].get()
                self._keep_or_set(target, "enabled", enabled,
                                  enabled != miner.get("enabled", False))

        actions = tk.Frame(scrollable_frame, bg="white")
        actions.grid(row=2 * len(miners) + 1, column=0, columnspan=len(headers) + 1, sticky="w",
                     padx=5, pady=(10, 0))
        scan_button = tk.Button(actions, text="Scan Network", font=("Arial", 10), width=14,
                                command=self.scan_network)
        add_button = tk.Button(actions, text="Add Miner", font=("Arial", 10), width=14,
                               command=self.add_miner)
        remove_menu = tk.Menu(actions, tearoff=0)
        for miner in miners:
            remove_menu.add_command(
                label=f"{miner.get('nickname', '')} ({miner['ip']})",
                command=lambda ip=miner["ip"]: self.delete_miner(ip, self.settings_window))
        remove_button = tk.Button(
            actions, text="Remove Miner \u25be", font=("Arial", 10), width=14,
            state=tk.NORMAL if miners else tk.DISABLED,
            command=lambda: remove_menu.tk_popup(
                remove_button.winfo_rootx(),
                remove_button.winfo_rooty() + remove_button.winfo_height()))
        for button in (scan_button, add_button, remove_button):
            button.pack(side=tk.LEFT, padx=(0, 10))
        scan_status = tk.Frame(actions, bg="white")
        scan_bar = ttk.Progressbar(scan_status, length=200)
        scan_bar.pack(side=tk.LEFT, padx=(10, 10))
        scan_text = tk.Label(scan_status, font=("Arial", 10), bg="white", fg="black")
        scan_text.pack(side=tk.LEFT)

        def show_scanning():
            if scan_button.winfo_exists():
                scan_button.config(state=tk.DISABLED if self.scanning else tk.NORMAL,
                                   text="Scanning\u2026" if self.scanning else "Scan Network")
                if self.scanning:
                    checked, total, new = self._scan_progress
                    scan_bar.config(maximum=total, value=checked)
                    scan_text.config(text=f"{checked:,} of {total:,} addresses, {new} new "
                                          f"miner{'' if new == 1 else 's'}" if checked else "")
                    scan_status.pack(side=tk.LEFT)
                else:
                    scan_status.pack_forget()
                self.root.after(300, show_scanning)

        show_scanning()

        if miners:
            range_table = tk.Frame(scrollable_frame, bg="white")
            range_table.grid(row=2 * len(miners) + 2, column=0, columnspan=len(headers) + 1,
                             sticky="w", padx=5, pady=(15, 5))
            self._read_ranges(range_table, miners, found,
                              lambda: [check_row(idx) for idx in settings_entries])
        scrollable_frame.update_idletasks()
        canvas.config(height=scrollable_frame.winfo_reqheight())
        return SimpleNamespace(check=check, apply=apply, unsaved=unsaved, show=show,
                               content=scrollable_frame,
                               listed=self._listed(config))

    @staticmethod
    def _add_switches(parent, miner):
        """The three switches of a Nano 3S. Returns {setting: its variable}."""
        found = {}
        for column, (key, label, help_text) in enumerate((
                ("app_autotune", "App Tuning", "Otherwise the miner tunes itself, or not at all"),
                ("app_fan", "Fan Control", "Speeds up the fan when it gets warm. Needs App Tuning"),
                ("auto_restart", "Automatic Restart", "When its chips stay offline"))):
            box = tk.Frame(parent, bg="white")
            box.pack(side=tk.LEFT, padx=(0, 25))
            found[key] = tk.BooleanVar(value=miner.get(key) is True)
            check = tk.Checkbutton(box, text=label, variable=found[key], bg="white", fg="black",
                                   selectcolor="white", activebackground="white",
                                   activeforeground="black", font=("Arial", 10), pady=0)
            check.pack(anchor="w")
            tk.Label(box, text=help_text, font=("Arial", 8), bg="white", fg="gray").pack(
                anchor="w", padx=(22, 0))
            if key == "app_fan":
                fan_check = check

        def update_fan_check(*_):
            fan_check.config(state=tk.NORMAL if found["app_autotune"].get() else tk.DISABLED)

        found["app_autotune"].trace_add("write", update_fan_check)
        update_fan_check()
        return found

    def _read_ranges(self, table, miners, found, changed):
        """Ask the miners for their ranges in the background and show them in the table.

        found (ip -> ranges) is updated as they answer, and changed() called.
        """
        answers, waiting = queue.SimpleQueue(), {miner["ip"] for miner in miners}
        failed = set()

        def show():
            self._fill_range_table(table, miners, found, waiting, failed)
            changed()

        def collect():
            if not table.winfo_exists():
                return                      # the window was closed
            answered = False
            while not answers.empty():
                ip, limits = answers.get()
                waiting.discard(ip)
                if limits:
                    found[ip] = limits
                else:
                    failed.add(ip)
                answered = True
            if answered:
                show()
            if waiting:
                self.root.after(200, collect)

        for miner in miners:
            threading.Thread(target=lambda miner=miner: answers.put((miner["ip"],
                                                                     ranges.read(miner))),
                             daemon=True).start()
        show()
        self.root.after(200, collect)

    def _fill_range_table(self, table, miners, found, waiting, failed):
        """One row per miner type with the values suggested for each setting."""
        for child in table.winfo_children():
            child.destroy()

        def put(text, row, column, bold=False, **options):
            tk.Label(table, text=text, bg="white", fg="black", justify=tk.LEFT,
                     font=("Arial", 10, "bold") if bold else ("Arial", 10)).grid(
                row=row, column=column, sticky="w", pady=3, **options)

        width = len(ranges.SETTINGS) + 1
        put("Suggested ranges by miner type", 0, 0, True, columnspan=width)
        put("Miner Type", 1, 0, True)
        for column, (_, title, _) in enumerate(ranges.SETTINGS, start=1):
            put(title, 1, column, True, padx=(25, 0))

        # Until a miner has answered, it has a row of its own.
        unread = {miner["ip"]: "reading\u2026" if miner["ip"] in waiting else "not read"
                  for miner in miners if miner["ip"] in waiting | failed}
        rows = ranges.rows(miners, found, unread)
        for row, (label, limits, missing) in enumerate(rows, start=2):
            put(label, row, 0)
            for column, (key, _, _) in enumerate(ranges.SETTINGS, start=1):
                put(ranges.text(limits[key], key) if key in limits else missing or "not known",
                    row, column, padx=(25, 0))

        notes = ["Freq and Volt apply to the Min, Max and Start boxes. A box turns orange when "
                 "its value is out of range; it can still be saved.\n"
                 "Max Temp, Max VR Temp and Max Err % are the highest that public guides and tools "
                 "advise."]
        if any(ranges.is_gamma(miner) for miner in miners):
            notes.append("Gamma: values near the top of these ranges can damage the chip. "
                         "Its own dashboard only offers 400\u2013690 MHz and 1000\u20131250 mV.\n"
                         "1200 MHz and 1400 mV are the limits of a public benchmark tool. Few chips "
                         "get near them.")
        if any(ranges.is_rev7(miner) for miner in miners):
            notes.append("NerdQAxe++ Rev 7: its seller advises at most 1340 mV and tested up to "
                         "140 W. Its power may read about 10 W low.\n"
                         "Its temperature advice was written for older NerdQAxe++ boards.")
        if any(ranges.is_nerdqaxe(miner) for miner in miners):
            notes.append("NerdQAxe++: if the shutdown temperature set on the miner is lower, "
                         "that is shown.")
        if any(miner.get("api") != "mujina" for miner in miners):
            notes.append("Bitaxe and NerdQAxe: a blank Max Watts means no power limit.")
        if any(miner.get("api") == "mujina" for miner in miners):
            notes.append("Nano 3S: a blank Max Watts uses the app's default share of the power "
                         "supply. Above 112 W, use a stronger supply than the one it came with.")
        put("\n".join(notes), len(rows) + 2, 0, columnspan=width)
        self.theme.paint(table)

    def _clear_selection(self):
        self.tree.selection_remove(*self.tree.selection())
        self._update_selection_outline()

    def _update_selection_outline(self, event=None):
        """Redraw the outline around the selected row, or hide it."""
        parts = getattr(self, "_outline_parts", None)
        if not parts:
            return
        selected = self.tree.selection()
        # Only outline a single selection; a multi-select for Remove keeps the
        # outline off rather than drawing a misleading box around one row.
        if len(selected) != 1:
            for part in parts:
                part.place_forget()
            return
        try:
            bbox = self.tree.bbox(selected[0])
        except tk.TclError:
            bbox = None
        if not bbox:                       # row scrolled out of view
            for part in parts:
                part.place_forget()
            return
        x, y, width, height = bbox
        t = self._outline_thickness
        parts[0].place(x=x, y=y, width=width, height=t)                 # top
        parts[1].place(x=x, y=y + height - t, width=width, height=t)    # bottom
        parts[2].place(x=x, y=y, width=t, height=height)                # left
        parts[3].place(x=x + width - t, y=y, width=t, height=height)    # right
        for part in parts:
            part.lift()

    GOAL_CHOICES = (("Default (use global)", ""),
                    ("Max Hashrate", "max_hash"),
                    ("Best Efficiency", "efficiency"))

    def _on_tree_click(self, event):
        """Goal cells open a picker; clicking the selected row again clears it."""
        self._end_cell_edit()
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None
        row = self.tree.identify_row(event.y)
        column_name = ""
        try:
            idx = int(self.tree.identify_column(event.x).lstrip("#")) - 1
            columns = list(self.tree["columns"])
            column_name = columns[idx] if 0 <= idx < len(columns) else ""
        except ValueError:
            pass
        if (row and column_name != "Goal" and row in self.tree.selection()
                and not (event.state & 0x0004)):        # plain click, no Ctrl
            self.tree.selection_remove(row)
            self.root.after_idle(self._update_selection_outline)
            return "break"
        try:
            index = int(self.tree.identify_column(event.x).lstrip("#")) - 1
        except ValueError:
            return None
        columns = list(self.tree["columns"])
        if not (0 <= index < len(columns)) or columns[index] != "Goal":
            return None
        item = self.tree.identify_row(event.y)
        if not item:
            return None

        ip = self.tree.set(item, "IP")
        menu = tk.Menu(self.root, tearoff=0)
        for label, value in self.GOAL_CHOICES:
            menu.add_command(label=label,
                             command=lambda v=value, i=ip: self._set_miner_goal(i, v))
        self.theme.paint(menu)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _set_miner_goal(self, ip, mode):
        """Write this miner's objective; the tuner picks it up within ~5s."""
        config = load_config()
        for miner in config.get("miners", []):
            if miner.get("ip") == ip:
                miner["tune_mode"] = mode
                break
        else:
            self.log_message(f"{ip} -> not found in config; goal unchanged.", "warning")
            return
        save_config(config)

        resolved = ("Best Efficiency"
                    if resolve_tune_mode(config, ip) == MODE_EFFICIENCY else "Max Hashrate")
        item = self.tree_items_by_ip.get(ip)
        if item:
            self.tree.set(item, "Goal", resolved)
        inherited = " (inherited from global)" if mode == "" else ""
        self.log_message(f"{ip} -> Goal set to {resolved}{inherited}. "
                         f"Takes effect within a few seconds.", "info")

    @staticmethod
    def _sort_key(column, value):
        """Order cells by their number, not their text.

        The table is full of formatted values - "60.75°C", "998.40 GH/s",
        "-0.2% hr", "192.168.1.50" - so a plain string sort puts 700 after
        1299. Numbers sort first, text after, placeholders last.
        """
        text = str(value).strip()
        if text in ("", "-"):
            return (2, 0.0, "")
        if column == "IP":
            parts = text.split(".")
            if len(parts) == 4 and all(p.isdigit() for p in parts):
                a, b, c, d = (int(p) for p in parts)
                return (0, float((a << 24) + (b << 16) + (c << 8) + d), "")
        match = re.match(r"[+-]?\d+(?:\.\d+)?", text)
        if match:
            number = float(match.group())
            return (0, number * 1000 if text.endswith("TH/s") and column == "Hash Rate" else number, "")
        return (1, 0.0, text.lower())

    def _sort_column(self, column):
        """Header click: sort by this column, toggling direction."""
        # A new column starts ascending; clicking the active one flips it.
        if self._sort_column_active == column:
            descending = not self._sort_state.get(column, False)
        else:
            descending = False
        self._sort_state = {column: descending}
        self._sort_column_active = column
        self._apply_sort()

    def _apply_sort(self):
        """(Re)order rows by the active column, and mark it in the header."""
        column = self._sort_column_active
        if not column or column not in self.tree["columns"]:
            return
        descending = self._sort_state.get(column, False)
        rows = [(self._sort_key(column, self.tree.set(item, column)), item)
                for item in self.tree.get_children("")]
        rows.sort(key=lambda pair: pair[0], reverse=descending)
        for index, (_, item) in enumerate(rows):
            self.tree.move(item, "", index)
        self.root.after_idle(self._update_selection_outline)
        self._queue_cell_links()
        arrow = " \u25bc" if descending else " \u25b2"
        for col in self.tree["columns"]:
            title = self._heading(col)
            self.tree.heading(col, text=f"{title}{arrow}" if col == column else title)

    def _on_window_change(self, event):
        if event.widget is self.root:
            if self._window_check:
                self.root.after_cancel(self._window_check)
            self._window_check = self.root.after(200, self._note_window)

    def _note_window(self):
        """Remember the normal size and place, which a maximized window can't report."""
        self._window_check = None
        state = self.root.state()
        if state in ("normal", "zoomed"):       # minimized says nothing about either
            self._maximized = state == "zoomed"
            if state == "normal" and not self.root.attributes("-fullscreen"):
                self._normal_geometry = self.root.geometry()

    def _show_graph_view(self, name):
        self.adjust_graph.show(name)
        for each, button in self._view_buttons.items():
            chosen = each == self.adjust_graph.view.name
            button.config(font=("Arial", 8, "bold underline" if chosen else "normal"))

    def _show_graph_value(self, name):
        self.adjust_graph.show_value(name)
        self.graph_value.set(self.adjust_graph.value.name)
        self._show_graph_title()

    def _show_graph_title(self):
        graph = self.adjust_graph
        self.graph_title.config(text=f"{graphs.title(graph.value, graph.unit)} \u25be")

    def _place_adjust_split(self, event):
        self.adjust_panes.paneconfigure(self.adjust_panes.panes()[0],
                                        width=int(event.width * self._adjust_split))

    def _note_adjust_split(self):
        self._adjust_split = (self.adjust_panes.sash_coord(0)[0]
                              / max(1, self.adjust_panes.winfo_width()))

    def _save_layout(self):
        """Persist window size, divider positions and column widths."""
        try:
            self._note_window()
            layout = {"geometry": self._normal_geometry or self.root.geometry(),
                      "maximized": self._maximized,
                      "panes": [pane.winfo_height() for pane in self._pane_widgets()],
                      "adjust_split": round(self._adjust_split, 4),
                      "graph_view": self.adjust_graph.view.name,
                      "graph_value": self.adjust_graph.value.name,
                      "version": LAYOUT_VERSION}
            layout["columns"] = {c: int(self.tree.column(c, "width"))
                                 for c in self._own_widths}
            cfg = load_config()
            cfg["ui_layout"] = layout
            save_config(cfg)
        except Exception as exc:
            print(f"Could not save window layout: {exc}")

    def _screen_room(self, window=None):
        """Where a window fits: left, top, and the size inside its frame and menu.

        That is on the screen the window is on, or on the main one without a window.
        """
        width, height = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if sys.platform != "win32":
            return 0, 0, width, height - 100
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32")
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.MonitorFromWindow.argtypes = wintypes.HWND, wintypes.DWORD
        user32.GetMonitorInfoW.argtypes = wintypes.HMONITOR, ctypes.c_void_p
        # A MONITORINFO: its size, the whole screen, the screen without the taskbar, flags.
        info = (wintypes.LONG * 10)(40)
        monitor = user32.MonitorFromWindow(window.winfo_id() if window else None, 1)
        if not user32.GetMonitorInfoW(monitor, info):
            return 0, 0, width, height - 130
        area = wintypes.RECT(*info[5:9])
        caption, menu, edge, padding = (user32.GetSystemMetrics(n) for n in (4, 15, 33, 92))
        frame = 2 * (edge + padding)
        return (area.left, area.top, area.right - area.left - frame,
                area.bottom - area.top - caption - menu - frame)

    def _restore_layout(self):
        """Re-apply a saved layout, if there is one."""
        layout = load_config().get("ui_layout") or {}
        if not isinstance(layout, dict):
            return
        geometry = layout.get("geometry")
        if isinstance(geometry, str) and "x" in geometry:
            try:
                self.root.geometry(geometry)
                self.root.update_idletasks()
                # It can have been saved on a larger screen, or on one that is gone.
                self._place(self.root, *map(int, geometry.split("+")[0].split("x")))
                self.root.update_idletasks()         # so it knows where to go back to
                self._normal_geometry = self.root.geometry()
                if layout.get("maximized"):
                    self.root.state("zoomed")
            except Exception:
                pass
        split = layout.get("adjust_split")
        if isinstance(split, (int, float)) and 0 < split < 1:
            self._adjust_split = split
        self._show_graph_view(layout.get("graph_view"))
        self._show_graph_value(layout.get("graph_value"))
        columns = layout.get("columns") or {}
        # Older layouts have the width of every column, also those the user never
        # changed, and would leave no room for the split ones.
        version = layout.get("version")
        if columns and version in (4, LAYOUT_VERSION):
            for col, width in columns.items():
                if col in self.tree["columns"]:
                    try:
                        self.tree.column(col, width=int(width))
                        self._own_widths.add(col)
                    except (TypeError, ValueError):
                        pass
        heights = list(layout.get("panes") or self._heights_from_dividers(layout))
        if heights and version != LAYOUT_VERSION:       # saved before these were there
            heights[0] = int(heights[0]) + self._totals.winfo_reqheight() + (
                0 if version == 4 else GROUPS_HEIGHT)
        for index, (pane, height) in enumerate(zip(self._pane_widgets(), heights)):
            if index != 1:      # the console takes whatever is left
                self.log_panes.paneconfigure(pane, height=int(height))

    @staticmethod
    def _heights_from_dividers(layout):
        """Section heights from a layout saved by an older version."""
        try:
            table, adjustments, errors = (int(y) for y in layout["sashes"])
            bottom = layout.get("panes_height")
            if layout.get("version") != 2:          # still had buttons, maybe a title
                table = max(table - OLD_BUTTONS_HEIGHT, TABLE_MIN_HEIGHT)
            if not bottom:
                window = int(layout["geometry"].split("+")[0].split("x")[1])
                title = 0 if layout.get("version") == 2 else OLD_TITLE_HEIGHT
                bottom = window - title - OLD_BOTTOM_BORDER
            return (table, 0, errors - adjustments - OLD_DIVIDER,
                    bottom - errors - OLD_DIVIDER)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            return ()

    def _on_close(self):
        self._save_layout()
        headless.note("Closed.")
        self.running = False
        stop_autotuning()
        firmware.stop()
        webserver.server.stop()
        headless.window = None
        self.root.destroy()

    def _fit_table_columns(self, grow_only=True):
        """Size each table column to its widest header or cell.

        Called again after refreshes because the real values are wider than the
        "-" placeholders the rows start with. Grows only, so widths settle
        instead of twitching every poll.
        """
        if self._widths_before:
            return                              # not while the user drags one
        try:
            import tkinter.font as tkfont
            head_font = tkfont.Font(font=("Arial", 10, "bold"))
            body_font = tkfont.nametofont("TkDefaultFont")
        except Exception:
            return
        rows = [self.tree.item(i, "values") for i in self.tree.get_children()]
        columns = list(self.tree["columns"])
        targets = []
        for idx, col in enumerate(columns):
            if col in self._own_widths:
                targets.append(int(self.tree.column(col, "width")))
                continue
            try:
                heading_text = self.tree.heading(col, "text") or str(col)
            except Exception:
                heading_text = str(col)
            widest = head_font.measure(str(heading_text))
            for values in rows:
                if idx < len(values):
                    widest = max(widest, body_font.measure(str(values[idx])))
            if col in self._total_labels:
                widest = max(widest, self._totals_font.measure(self._total_labels[col].cget("text")))
            target = min(max(widest + 14, 40), 220)
            if grow_only:
                try:
                    target = max(target, int(self.tree.column(col, "width")))
                except (TypeError, ValueError):
                    pass
            targets.append(target)
        for idx, col in enumerate(columns):
            if col in SPLIT_COLUMNS and not {col, limit_column(col)} & self._own_widths:
                # The title above needs room too.
                missing = head_font.measure(col) + 14 - targets[idx] - targets[idx + 1]
                if missing > 0:
                    targets[idx] += missing - missing // 2
                    targets[idx + 1] += missing // 2

        # If the fitted columns are wider than the window, scale them down
        # rather than letting the right-hand columns fall off the edge - there
        # is no horizontal scrollbar on this table.
        available = self.tree.winfo_width()
        if available <= 1:
            available = self.root.winfo_width()
        available -= 24                       # padding + border
        if available > 100 and sum(targets) > available:
            fitted = [t for t, col in zip(targets, columns) if col not in self._own_widths]
            available -= sum(targets) - sum(fitted)
            smallest = 40 * len(fitted)
            scale = max(0, available - smallest) / max(1, sum(fitted) - smallest)
            targets = [t if col in self._own_widths else 40 + int((t - 40) * scale)
                       for t, col in zip(targets, columns)]

        for col, target in zip(columns, targets):
            self.tree.column(col, width=target, minwidth=40, stretch=False)
        self._queue_cell_links()

    def _note_widths(self, event):
        self._widths_before = {}
        if self.tree.identify_region(event.x, event.y) == "separator":
            self._widths_before = {col: self.tree.column(col, "width")
                                   for col in self.tree["columns"]}

    def _keep_dragged_widths(self, _event):
        """After a drag, that column stays as wide as the user made it."""
        for col, width in self._widths_before.items():
            if self.tree.column(col, "width") != width:
                self._own_widths.add(col)
        self._widths_before = {}

    def _pane_widgets(self):
        try:
            return [self.root.nametowidget(p) for p in self.log_panes.panes()]
        except Exception:
            return []

    def _on_sash_press(self, event):
        """Remember which divider was grabbed and the layout before the drag."""
        hit = self.log_panes.identify(event.x, event.y)
        self._sash_index = hit[0] if hit else None
        panes = self._pane_widgets()
        self._pane_heights_before = [w.winfo_height() for w in panes] if panes else None

    def _on_sash_release(self, event):
        """Queue the rebalance for after Tk has applied the drag.

        Widget bindings run BEFORE the class bindings that actually move the
        sash, so reading sizes here would give the pre-drag layout.
        """
        index, before = self._sash_index, self._pane_heights_before
        self._sash_index = self._pane_heights_before = None
        panes = self._pane_widgets()
        # The Errors divider is always the last one, whatever else is stacked above.
        if index is None or not before or len(panes) < 3 or index != len(panes) - 2:
            return
        self.root.after_idle(self._rebalance_after_errors_drag, before)

    def _rebalance_after_errors_drag(self, before):
        """Restore the Adjustments pane and charge the change to the console."""
        self.root.update_idletasks()
        panes = self._pane_widgets()
        if len(panes) < 3 or len(before) != len(panes):
            return
        console, adjust = panes[-3], panes[-2]
        delta = adjust.winfo_height() - before[-2]
        if abs(delta) < 2:
            return
        new_console = console.winfo_height() + delta
        if new_console < CONSOLE_MIN_HEIGHT:
            return          # console is already at its floor; leave the drag as-is
        self.log_panes.paneconfigure(adjust, height=before[-2])
        self.log_panes.paneconfigure(console, height=new_console)

    def _new_window(self, title):
        """An empty window, hidden until it has its size and place."""
        window = tk.Toplevel(self.root, bg="white")
        window.withdraw()
        window.title(title)
        if platform.system() == "Windows":
            try:
                window.iconbitmap(resource_path("bitaxe_icon.ico"))
            except tk.TclError:
                pass                        # the window works without its icon
        return window

    def _show_centered(self, window, w, h):
        self._place(window, w, h, center=True)
        window.deiconify()
        window.lift()

    def _size_to_content(self, window, pad=24, min_w=420, min_h=260, content=None,
                         center=False):
        """Size a window to whatever it actually contains, capped to the screen.

        Fixed geometry means every field added later gets clipped, which is
        what happened as the tuning settings grew.
        """
        window.update_idletasks()
        w = max(min_w, window.winfo_reqwidth() + pad)
        # Content inside a scrolling canvas doesn't count toward the window's
        # own requested width, so measure it directly when given.
        if content is not None:
            w = max(w, content.winfo_reqwidth() + pad + 24)   # +24 for the scrollbar
        h = max(min_h, window.winfo_reqheight() + pad)
        w, h = self._place(window, w, h, center)
        window.minsize(min(w, min_w), min(h, min_h))

    def _place(self, window, w, h, center=False):
        """Give a window this size, or what fits, and move it if it would stick out.

        center: put it in the middle of the screen the main window is on.
        """
        left, top, room_w, room_h = self._screen_room(self.root if center else window)
        w, h = min(w, room_w), min(h, room_h)
        if center:
            x, y = left + (room_w - w) // 2, top + (room_h - h) // 2
        else:
            x = max(left, min(window.winfo_x(), left + room_w - w))
            y = max(top, min(window.winfo_y(), top + room_h - h))
        window.geometry(f"{w}x{h}+{x}+{y}")
        return w, h

    def toggle_fullscreen(self, event=None):
        """Toggle full-screen mode."""
        self.root.attributes("-fullscreen", not self.root.attributes("-fullscreen"))

    def exit_fullscreen(self, event=None):
        """Exit full-screen mode."""
        self.root.attributes("-fullscreen", False)

    def _build_menu_bar(self):
        """Settings, Start, Stop and Exit along the top of the window.

        Drawn by the app, because Windows only draws its own menu bar in white.
        """
        bar = tk.Frame(self.root, bg="white")
        bar.pack(fill=tk.X)

        def add_action(label, command):
            button = tk.Button(bar, text=label, command=command, bg="white", fg="black",
                               activebackground=theme.BUTTON, activeforeground="black",
                               relief=tk.FLAT, overrelief=tk.FLAT, bd=0, padx=8, pady=0,
                               highlightthickness=0, takefocus=0)
            button.pack(side=tk.LEFT, fill=tk.Y)
            return button

        self.settings_action = add_action("Settings", self.open_settings)
        self.start_action = add_action("Start", self.start_autotuning)
        self.stop_action = add_action("Stop", self.stop_autotuning)
        self.exit_action = add_action("Exit", self.exit_program)
        self.update_action = add_action("", self.update_program)
        self.update_action.pack_forget()    # until there is a newer version
        self.running = self.running         # grey out the one that doesn't apply

    def _show_update(self):
        """Offer an update in the menu bar once the background check has found one."""
        version = program_update.available()
        if version:
            self.update_action.config(text=f"Update to {version}")
            self.update_action.pack(side=tk.LEFT, fill=tk.Y)
        self.root.after(5000, self._show_update)

    def _list_in_windows(self):
        try:
            maintenance.list_in_windows()
        except OSError:
            pass                    # the program works without it

    def update_program(self):
        """Let the exe ask and update, which closes this program, or open the download page."""
        try:
            program_update.start()
        except OSError as error:
            messagebox.showerror("Update", f"The update could not be started.\n\n{error}")

    @property
    def running(self):
        """Whether the autotuner is on. Setting it also updates Start and Stop."""
        return self._running

    @running.setter
    def running(self, value):
        self._running = value
        if hasattr(self, "stop_action"):
            self.start_action.config(state=tk.DISABLED if value or self.exiting else tk.NORMAL)
            self.stop_action.config(state=tk.NORMAL if value else tk.DISABLED)

    def start_autotuning(self, from_page=False):
        """Starts autotuning miners using the latest saved AutoTuner settings.

        Returns why it can't, or None. from_page: started from the web page, so
        there may be nobody at this computer to answer a message.
        """
        if self.exiting:
            return "The program is closing."
        if self.running:
            return "Autotuner is already running."
        self.running = True
        self.threads.clear()

        config = load_config()  # Reload latest settings including updated monitor_interval
        interval = config.get("monitor_interval", 5)  # Refresh it here just once

        self.log_message("Checking AutoTuner settings before starting...", "info")

        missing_settings = []
        # max_watts omitted: blank means "no power ceiling", a valid choice.
        required_fields = ["min_freq", "max_freq", "min_volt", "max_volt", "max_temp"]

        # Validate that each miner has all required AutoTuner settings
        for miner in config.get("miners", []):
            if not miner.get("enabled", False):  # Skip miners that are disabled
                continue
            if miner.get("api") == "mujina":  # Checks its own limits, and can run without
                continue

            for field in required_fields:
                if field not in miner or miner[field] == "" or miner[field] is None:
                    missing_settings.append((miner["ip"], field))

        # If missing settings are found, alert the user and prevent startup
        if missing_settings:
            error_message = "AutoTuner settings are incomplete. Please populate the following missing fields:\n\n"
            for ip, field in missing_settings:
                error_message += f"- Miner {ip}: Missing {field}\n"

            self.log_message(error_message, "error")
            if not from_page:
                messagebox.showerror("Incomplete Settings", error_message)
            self.running = False
            return error_message

        self.log_message("Starting autotuning for selected miners...", "success")

        active_miners = [m for m in config.get("miners", []) if m.get("enabled", False)]

        if not active_miners:
            self.log_message("No miners are enabled for AutoTuning. Please enable at least one miner.", "error")
            if not from_page:
                messagebox.showwarning("No Miners Enabled",
                                       "No miners are enabled for AutoTuning. Please enable at least one miner in settings.")
            self.running = False
            return "No miners are enabled for AutoTuning."

        for miner in active_miners:
            ip, bitaxe_type = miner["ip"], miner["type"]

            min_freq = miner.get("min_freq", 0)
            max_freq = miner.get("max_freq", 0)
            min_volt = miner.get("min_volt", 0)
            max_volt = miner.get("max_volt", 0)
            max_temp = miner.get("max_temp", 0)
            max_watts = miner.get("max_watts", 0)
            max_vr_temp = miner.get("max_vr_temp", 0)
            interval = config.get("monitor_interval", 10)  # Global setting

            # Pass settings dynamically to `monitor_and_adjust`
            start_freq = miner.get("start_freq", "")
            start_volt = miner.get("start_volt", "")

            thread = threading.Thread(
                target=monitor_and_adjust,
                args=(ip, bitaxe_type, interval, self.log_message,
                      min_freq, max_freq, min_volt, max_volt,
                      max_temp, max_watts, start_freq, start_volt, max_vr_temp),
                # A tuner can be asleep for minutes between retries; don't let
                # that keep the program alive after the window is closed.
                daemon=True
            )

            thread.start()
            self.threads.append(thread)

        # Ensure UI updates based on monitor interval
        self.update_miner_display(interval)
        return None

    def stop_autotuning(self):
        """Stops all autotuning processes."""
        self.running = False
        stop_autotuning()

        self.log_message("Stopping autotuning...", "warning")
        stopping = [thread for thread in self.threads if thread.is_alive()]
        self.threads.clear()
        self.stopping = [t for t in self.stopping if t.is_alive()] + stopping
        announce_stopped(stopping, self.log_message, lambda: self.running)

    def exit_program(self):
        """Stop autotuning, wait until every monitor has finished, then close."""
        if self.exiting:
            return
        self.exiting = True
        self.exit_action.config(state=tk.DISABLED)
        if any(thread.is_alive() for thread in self.threads + self.stopping):
            self.log_message("The program will close once all monitors have stopped.", "warning")
        if self.running:
            self.stop_autotuning()
        self.running = False                    # also greys out Start
        if self.stopping:
            self._close_when_stopped()
        else:
            self._on_close()

    def _close_when_stopped(self):
        if any(thread.is_alive() for thread in self.stopping):
            stop_autotuning()       # again, for a monitor that was only just starting
            self.root.after(200, self._close_when_stopped)
        else:
            self.root.after(800, self._on_close)        # time to read the last message

    def show_tree_menu(self, event):
        """Displays the right-click menu when a miner is selected."""
        self._end_cell_edit()
        selected_item = self.tree.identify_row(event.y)
        if selected_item:
            self.tree.selection_set(selected_item)  # Select miner
            self._offer_change(self.tree.set(selected_item, "IP"),
                               self.tree.identify_column(event.x))
            self.tree_menu.post(event.x_root, event.y_root)  # Show right-click menu

    def _offer_change(self, ip, place):
        """Start the menu with an item to change the cell it is opened on, if it can be."""
        if self._menu_has_change:
            self.tree_menu.delete(0, 1)
            self._menu_has_change = False
        column = self.tree.column(place, "id") if place not in ("", "#0") else ""
        if column not in EDITABLE_COLUMNS:
            return
        field, name, _ = EDITABLE_COLUMNS[column]
        miner = get_miner_defaults(ip)
        unused = False
        if miner.get("api") == "mujina" and field not in ("nickname", "ip"):
            if field == "max_vr_temp":
                return                          # a Nano 3S doesn't report it
            unused = miner.get("app_autotune") is not True
        self.tree_menu.insert_command(0, label=f"Change {name}",
                                      state=tk.DISABLED if unused else tk.NORMAL,
                                      command=lambda: self._edit_cell(ip, column))
        self.tree_menu.insert_separator(1)
        self._menu_has_change = True

    def update_miner_display(self, interval):
        """Refresh miner status in the UI at the global monitor interval."""
        if not self.running:
            return

        config = load_config()          # read once per refresh, not twice per miner
        self._use_heatmap(config)

        for ip in self.tree_items_by_ip:
            # Reuse the tuner's own reading when it's fresh. Polling separately
            # doubles the connection rate on a device with very few sockets.
            miner_data = get_cached_info(ip, max_age=max(interval * 3, 30))
            if miner_data is None:
                self._read_miner(ip)
            else:
                self._unreachable.discard(ip)
                self._show_reading(ip, miner_data, config)

        self._apply_sort()
        self._update_totals()
        self._fit_table_columns()
        self.adjust_graph.draw()

        # schedule the next update based on monitor interval
        config = load_config()
        interval = config.get("monitor_interval", 5)
        self.root.after(interval * 1000, self.update_miner_display, interval)

    def _in_background(self, work, done):
        """Call work() without making the window wait, then done(its result) in the window.

        A miner that is off takes 10 seconds to fail. done gets a string if
        something went wrong, which is also how the miner functions report it.
        """
        def run():
            try:
                result = work()
            except Exception as error:
                result = f"{type(error).__name__}: {error}"
            try:
                self.root.after(0, done, result)
            except (tk.TclError, RuntimeError):
                pass                        # the program was closed in the meantime

        threading.Thread(target=run, daemon=True).start()

    def _read_miner(self, ip):
        """Read a miner the tuner has no recent values for, and show it once it answers."""
        if ip in self._reading:
            return
        self._reading.add(ip)

        def done(miner_data):
            self._reading.discard(ip)
            if not isinstance(miner_data, dict):
                self._live.pop(ip, None)
            if ip not in self.tree_items_by_ip:
                self._unreachable.discard(ip)           # removed in the meantime
            elif isinstance(miner_data, dict):
                self._unreachable.discard(ip)
                if self.running:
                    self._show_reading(ip, miner_data, load_config())
                    self._update_totals()
                    self._fit_table_columns()
            elif ip not in self._unreachable:           # said once, until it answers again
                self._unreachable.add(ip)
                self.log_message(f"Error fetching miner data from {ip}: {miner_data}", "error")
                self._update_totals()

        self._in_background(lambda: get_system_info(ip), done)

    def _note_live(self, ip, miner_data):
        self._live[ip] = (float(miner_data.get("hashRate") or 0), float(miner_data.get("power") or 0))

    def _show_reading(self, ip, miner_data, config):
        """Fill in a miner's row, and add the reading to the graph."""
        item = self.tree_items_by_ip[ip]

        # Extract real-time values
        new_frequency = miner_data.get("frequency", "-")
        new_voltage = miner_data.get("coreVoltage", "-")
        new_temp = f"{miner_data.get('temp', '-')}°C"
        new_vr_temp = f"{miner_data.get('vrTemp', '-')}°C"
        new_hashrate = hashrate_text(float(miner_data.get('hashRate', 0)))
        new_power = f"{float(miner_data.get('power', 0)):.2f} W"

        # Efficiency, computed off the same smoothed hashrate the tuner
        # decides on - the instantaneous figure swings ~5% and would make
        # this number jitter for no reason.
        jth = efficiency_jth(miner_data.get("power", 0) or 0,
                             read_hashrate(miner_data, config))
        new_efficiency = f"{jth:.2f}" if jth else "-"

        # Hardware error rate where the firmware reports one; otherwise
        # hashrate against expected, which is what the tuner gates on there.
        err = miner_data.get("errorPercentage")
        if isinstance(err, (int, float)):
            new_errors = f"{err:.2f}%"
        else:
            expected = read_expected_hashrate(miner_data,
                                              miner_data.get("frequency", 0) or 0)
            actual = read_hashrate(miner_data, config)
            new_errors = (f"{(actual / expected - 1) * 100:+.1f}% hr"
                          if expected and actual else "-")

        # The objective actually in force, per-miner setting or the global
        # default - and it can be switched live, so read it every refresh.
        new_goal = ("Best Efficiency"
                    if resolve_tune_mode(config, ip) == MODE_EFFICIENCY
                    else "Max Hashrate")
        defaults = get_miner_defaults(ip)
        if not defaults.get("firmware_autotune", True) and not defaults.get("app_autotune"):
            new_goal = "Monitor only"

        # Update UI
        for column, value in (("Goal", new_goal),
                              ("Frequency", new_frequency),
                              ("Voltage mV", new_voltage),
                              ("Temp", new_temp),
                              ("VR Temp", new_vr_temp),
                              ("Hash Rate", new_hashrate),
                              ("Watts", new_power),
                              ("Efficiency J/TH", new_efficiency),  # lower is better
                              ("Errors", new_errors)):
            self.tree.set(item, column, value)
        self._note_live(ip, miner_data)
        self._show_limits(ip, defaults)
        self._color_values(ip, defaults)
        self._ask_range(ip, defaults)
        self.adjust_graph.add(ip, readings.from_miner(miner_data, config, ip))

    def log_message(self, message, level="info"):
        """Logs messages to the UI, ensuring updates run on the main thread."""
        headless.record(message, level)         # for the web page's console
        timestamp = datetime.now().strftime("%Y-%m-%d %I:%M:%S %p")
        message = f"[{timestamp}] {message}"
    
        def _update_log():
            if not self.root.winfo_exists():  # Check if window is still open
                return

            # Status lines are dropped: the miner table above already shows this
            # data, and logging them would bury everything else in the console.
            if level == "status":
                return

            # A blank line between entries, and none left under the newest one.
            if self.log_output.compare("end-1c", "!=", "1.0"):
                self.log_output.insert(tk.END, "\n\n")
            start = self.log_output.index("end-1c")
            self.log_output.insert(tk.END, message.rstrip("\n"), level)
            for match in re.finditer(r"https?://[^\s<>\"']*[^\s<>\"'.,;:)\]]", message):
                self.log_output.tag_add("link", f"{start}+{match.start()}c",
                                        f"{start}+{match.end()}c")
            self.log_output.yview(tk.END)

            # Mirror applied changes into the adjustments pane.
            if level == "adjust" and getattr(self, "adjust_output", None):
                self.adjust_output.insert(tk.END, message + "\n")
                self.adjust_output.yview(tk.END)
                self.adjust_count += 1
                self.adjust_count_label.config(text=f"({self.adjust_count})")

            # Mirror errors into the dedicated pane below.
            if level == "error" and getattr(self, "error_output", None):
                self.error_output.insert(tk.END, message + "\n\n")
                self.error_output.yview(tk.END)
                self.error_count += 1
                self.error_count_label.config(text=f"({self.error_count})")
    
        # Ensure Tkinter UI updates run on the main thread
        if self.root.winfo_exists():  # Prevent calls after window is closed
            self.root.after(0, _update_log)

    def clear_adjustments(self):
        """Empty the adjustments pane and reset its counter."""
        if getattr(self, "adjust_output", None):
            self.adjust_output.delete("1.0", tk.END)
            self.adjust_count = 0
            self.adjust_count_label.config(text="(none)")

    def clear_errors(self):
        """Empty the error pane and reset its counter."""
        if getattr(self, "error_output", None):
            self.error_output.delete("1.0", tk.END)
            self.error_count = 0
            self.error_count_label.config(text="(none)")

    def restart_selected_miner(self):
        """Restarts the selected miner via API."""
        selected_item = self.tree.selection()
        if not selected_item:
            messagebox.showwarning("No Selection", "Please select a miner to restart.")
            return

        values = self.tree.item(selected_item, "values")
        ip = values[2]
        self.log_message(f"Restarting miner at {ip}...", "warning")

        def done(msg):
            self.log_message(msg, "warning")
            messagebox.showinfo("Restart Triggered", msg)

        self._in_background(lambda: restart_bitaxe(ip), done)

    def run(self):
        """Runs the Tkinter event loop."""
        self.root.mainloop()


if __name__ == "__main__":
    try:
        app = BitaxeAutotuningApp()
        app.run()
    except KeyboardInterrupt:
        print("Program interrupted and exiting cleanly...")
