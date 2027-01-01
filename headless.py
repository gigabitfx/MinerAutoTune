import math
import os
import platform
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import Flask, jsonify, render_template, request

from autotune import (VALID_MODES, get_cached_info, get_system_info, monitor_and_adjust,
                      restart_bitaxe, save_message)
from autotune import stop_autotuning as stop_autotune_logic, announce_stopped
import firmware
import maintenance
import miner_type
import readings
import webserver
from config import (IN_DOCKER, add_miner, get_miners, load_config, local_range, log_directory,
                    remove_miner, save_config, scan_range)
from discover import add_miners, advice, find_miners, recognize

# --- Globals ---
app = Flask(__name__)
log_messages = deque(maxlen=webserver.LIMITS["lines"][1])
log_lock = threading.Lock()
miner_status = {}          # ip -> latest status line, newest value wins
autotune_threads = []
autotune_running = False

# The desktop window, when the page runs inside it. It then has the tuner, the
# miner list and the console, and the page only passes on what to do.
window = None

# What the page can change. Everything else in config.json stays as it is.
PAGE_SETTINGS = {"voltage_step", "frequency_step", "monitor_interval", "temp_tolerance",
                 "settle_interval", "min_samples", "flatline_hashrate_repeat_count"}
PAGE_SWITCHES = {"enforce_safe_pairing", "flatline_detection_enabled", "auto_start_autotuner"}
PAGE_MINER_VALUES = {"min_freq", "max_freq", "start_freq", "min_volt", "max_volt", "start_volt",
                     "max_temp", "max_watts", "max_vr_temp"}
PAGE_OWN_VALUES = {"max_error_percent", "monitor_interval"}     # must be above 0, or blank
PAGE_NANO_SWITCHES = {"app_autotune", "app_fan", "auto_restart"}

# In Docker the clock runs on UTC. The first browser says what the time zone is, unless
# TZ was set for the container.
ASK_TIME_ZONE = IN_DOCKER and not os.environ.get("TZ")

# --- Who may use the page ---
@app.before_request
def check_request():
    chosen = webserver.current()
    if chosen.window and not webserver.own_name(request.host):
        return jsonify({"message": "Open the page with this computer's address."}), 403
    if not webserver.password_ok(chosen, request.authorization):
        return (jsonify({"message": "Wrong or missing user name or password."}), 401,
                {"WWW-Authenticate": 'Basic realm="Miner AutoTune", charset="UTF-8"'})
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    # A browser says which website a command comes from.
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc not in (request.host,
                                                  request.headers.get("X-Forwarded-Host")):
        return jsonify({"message": "Refused: this came from another website."}), 403
    if not chosen.allow_changes:
        return jsonify({"message": "This page is view-only."}), 403
    return None

# --- Logging ---
def log_message(message, level="info"):
    if window:
        window.log_message(message, level)      # which also calls record
    else:
        print(record(message, level))

def record(message, level="info"):
    """Keep a line for the page's console, and in the daily file."""
    now = datetime.now()
    timestamp = now.strftime("%Y-%m-%d %I:%M:%S %p")
    formatted_message = f"[{timestamp}] [{level.upper()}] {message}"

    # Status lines are pinned in the UI rather than scrolled. Keeping them out
    # of log_messages also stops four miners polling every few seconds from
    # flushing the buffer before any real event can be read.
    if level == "status":
        key = message.split()[0] if message.split() else message
        miner_status[key] = f"[{timestamp}] {message}"
    else:
        with log_lock:
            log_messages.append(formatted_message)
        save_message(formatted_message, now)
    return formatted_message

# --- For finding out later what went wrong ---
_crashes = {}              # details -> when they were last reported

def note(text):
    """Write a line that is only for the daily file."""
    now = datetime.now()
    save_message(f"[{now:%Y-%m-%d %I:%M:%S %p}] [INFO] {text}", now)

def note_start(how):
    note(f"Started Miner AutoTune {maintenance.shown_version()} {how}. Python "
         f"{platform.python_version()}, {platform.platform()}.")

def crashed(kind, error, trace):
    """Report an error that nothing in the program expected. Takes what sys.excepthook gets."""
    if issubclass(kind, (KeyboardInterrupt, SystemExit)):
        return
    details = "".join(traceback.format_exception(kind, error, trace))
    now = time.monotonic()
    if now - _crashes.get(details, -60) < 60:       # the same one, over and over
        return
    _crashes[details] = now
    text = f"Unexpected error: {kind.__name__}: {error}. The details are in the message log."
    try:
        log_message(text, "error")
    except Exception:                       # the window is closing, or what failed
        record(text, "error")
    save_message(details)

def watch_for_crashes():
    """Without this, an error in a thread is lost when there is no terminal to show it."""
    def in_main(kind, error, trace):
        crashed(kind, error, trace)
        sys.__excepthook__(kind, error, trace)

    def in_thread(args):
        crashed(args.exc_type, args.exc_value, args.exc_traceback)
        threading.__excepthook__(args)

    sys.excepthook, threading.excepthook = in_main, in_thread

def _list_changed():
    if window:
        window.page_changed_list()

# --- Time zone and graphs, without a window ---
def use_time_zone(name=None):
    """Use this time zone, or the saved one. Raises ValueError if there is no such zone."""
    name = name or load_config().get("time_zone")
    if not ASK_TIME_ZONE or not name:
        return
    try:
        ZoneInfo(name)
    except Exception:           # it has several ways of saying no
        raise ValueError(f"There is no time zone {name!r}.") from None
    os.environ["TZ"] = name
    time.tzset()

GRAPH_EVERY = 30                # seconds between readings for the graphs
graph = readings.Readings()

def _read_for_graph(miner):
    ip = miner["ip"]
    try:
        # The tuner's own reading, if there is one: a miner can't answer many at once.
        info = get_cached_info(ip, max_age=GRAPH_EVERY - 5) or get_system_info(ip)
        if isinstance(info, dict):
            graph.add(ip, readings.from_miner(info, load_config(), ip))
    except Exception as error:              # one odd answer must not end the graphs
        print(f"No reading of {ip} for the graphs: {type(error).__name__}: {error}")

def _keep_reading():
    graph.load(log_directory(load_config()))
    while True:
        started = time.monotonic()
        # Daemon threads, so that a miner that is off can't hold up the end of the program.
        threads = [threading.Thread(target=_read_for_graph, args=(miner,), daemon=True)
                   for miner in get_miners()]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        graph.refresh_history()
        time.sleep(max(1, GRAPH_EVERY - (time.monotonic() - started)))

def start_readings():
    """Read all miners now and then for the page's graphs, whether they are tuned or not."""
    threading.Thread(target=_keep_reading, daemon=True).start()
    firmware.start(log_message)          # the table shows versions and updates without tuning too

# --- API Routes ---
@app.route('/')
def index():
    chosen = webserver.current()
    return render_template('index.html', refresh=chosen.refresh,
                           allow_changes=chosen.allow_changes, values=readings.VALUES,
                           views=readings.VIEWS,
                           # Unknown until a browser has said it, which one that may change does.
                           send_time_zone=ASK_TIME_ZONE and chosen.allow_changes
                           and not load_config().get("time_zone"),
                           ask_time_zone=ASK_TIME_ZONE)

@app.route('/api/graph', methods=['GET'])
def get_graph():
    source = window.adjust_graph if window else graph
    chart = source.chart(request.args.get("view"), request.args.get("value"))
    # The page writes times itself at the pointer, on this computer's clock.
    offset = datetime.now().astimezone().utcoffset().total_seconds()
    names = [[miner["ip"], miner.get("nickname")] for miner in get_miners()]
    return jsonify({**chart.drawing([ip for ip, _ in names]), "names": names, "offset": offset})

@app.route('/api/logs', methods=['GET'])
def get_logs():
    with log_lock:
        lines = list(log_messages)
    return jsonify(lines[-webserver.current().lines:])

@app.route('/api/miner-status', methods=['GET'])
def get_miner_status():
    """Latest status line per miner, for the pinned panel."""
    return jsonify([miner_status[k] for k in sorted(miner_status)])

@app.route('/api/miners', methods=['GET'])
def get_all_miners():
    return jsonify(get_miners())

@app.route('/api/miners', methods=['POST'])
def add_new_miner():
    data = request.json
    nickname = data.get('nickname')
    ip = data.get('ip')
    if not ip:
        return jsonify({"message": "IP address is required."}), 400
    found = recognize(ip)
    model, settings = (found.type, found.settings) if found else ("Unknown", {})
    add_miner(model, ip, nickname, settings)
    log_message(f"Manually added miner {nickname or ip}"
                + (f", recognized as {model}. {advice(settings)}" if found else ""), "success")
    _list_changed()
    return jsonify(get_miners())

@app.route('/api/miners/<string:ip>', methods=['DELETE'])
def delete_miner_by_ip(ip):
    remove_miner(ip)
    log_message(f"Removed miner {ip}", "success")
    _list_changed()
    return jsonify({"message": "Miner removed."})

@app.route('/api/miners/save', methods=['POST'])
def save_miner_settings():
    """Save the names and types. Adding and removing have calls of their own."""
    edited = {miner.get('ip'): miner for miner in request.json.get('miners', [])}
    config = load_config()
    for miner in config.get('miners', []):
        new = edited.get(miner['ip'])
        if new:
            miner['nickname'] = new.get('nickname', miner.get('nickname'))
            miner['type'] = miner_type.known(miner['ip']) or new.get('type', miner.get('type'))
    save_config(config)
    log_message("Saved miner settings to config.json", "success")
    _list_changed()
    return jsonify({"message": "Settings saved."})

@app.route('/api/miner-info/<string:ip>', methods=['GET'])
def get_miner_info(ip):
    # The tuner's own reading, if there is one: a miner can't answer many at once.
    info = get_cached_info(ip, max_age=10) or get_system_info(ip)
    if isinstance(info, str):
        return jsonify({"message": info}), 500
    return jsonify({**info, "type": miner_type.known(ip), "firmware": firmware.label(ip),
                    "firmware_link": firmware.update_page(ip)})

@app.route('/api/scan/local', methods=['GET'])
def get_local_range():
    """The home network. In Docker, the program's own address is on another network."""
    host = os.environ.get("HOST_ADDRESS")       # on Umbrel, see its exports.sh
    found = local_range(request.host.split(":")[0]) or (
        local_range(host) if host or not IN_DOCKER else None)
    return jsonify({"start_ip": found[0], "end_ip": found[1]} if found else {})

@app.route('/api/scan', methods=['POST'])
def scan_network():
    data = request.json
    start_ip = data.get('start_ip')
    end_ip = data.get('end_ip')
    try:
        scan_range(start_ip, end_ip)
    except ValueError as error:
        return jsonify({"message": str(error)}), 400
    log_message(f"Network scan initiated from {start_ip} to {end_ip}", "info")
    
    def scan_task():
        added = add_miners(find_miners(start_ip, end_ip))
        log_message(f"Scan complete. Found {len(added)} new miners.", "success")
        for miner in added:
            log_message(f"Added {miner['nickname']}: {miner['type']} at {miner['ip']}. "
                        f"{advice(miner)}", "success")
        if added:
            _list_changed()

    threading.Thread(target=scan_task, daemon=True).start()
    return jsonify({"message": "Scan started in background."})

@app.route('/api/settings', methods=['GET'])
def get_settings():
    config = load_config()
    config.pop("web_server", None)          # has the password's hash
    return jsonify(config)

def _is_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))

@app.route('/api/settings', methods=['POST'])
def update_settings():
    """Save what the page can edit, and leave the rest as it is now."""
    new = request.json
    config = load_config()
    wrong = [key for key in PAGE_SETTINGS & new.keys() if not _is_number(new[key])]
    wrong += [key for key in PAGE_SWITCHES & new.keys() if not isinstance(new[key], bool)]
    if new.get("default_tune_mode", VALID_MODES[0]) not in VALID_MODES:
        wrong.append("default_tune_mode")
    for key in (PAGE_SETTINGS | PAGE_SWITCHES | {"default_tune_mode"}) & new.keys():
        config[key] = new[key]

    zone = new.get("time_zone")
    if ASK_TIME_ZONE and zone and zone != config.get("time_zone"):
        try:
            use_time_zone(zone)
            config["time_zone"] = zone
        except ValueError:
            wrong.append("time_zone")

    edited = {miner.get("ip"): miner for miner in new.get("miners", [])}
    for miner in config.get("miners", []):
        values = edited.get(miner["ip"], {})
        for key in PAGE_MINER_VALUES & values.keys():
            if values[key] in (None, "") or _is_number(values[key]):
                miner[key] = values[key]
            else:
                wrong.append(key)
        for key in PAGE_OWN_VALUES & values.keys():
            if values[key] in (None, "") or _is_number(values[key]) and values[key] > 0:
                miner[key] = values[key]
            else:
                wrong.append(key)
        if miner.get("api") == "mujina":
            for key in PAGE_NANO_SWITCHES & values.keys():
                if isinstance(values[key], bool):
                    miner[key] = values[key]
        if isinstance(values.get("enabled"), bool):
            miner["enabled"] = values["enabled"]
        if values.get("tune_mode") in ("", *VALID_MODES):
            miner["tune_mode"] = values["tune_mode"]
    if wrong:
        return jsonify({"message": "Not saved. Check these values: "
                                   + ", ".join(sorted(set(wrong)))}), 400
    save_config(config)
    if window:
        window.page_changed_settings()
    log_message(f"The time zone is {zone}." if new.keys() == {"time_zone"} else
                "Global and Autotuner settings updated.", "success")
    return jsonify({"message": "Settings updated."})

def _start_autotuning_core():
    """Core autotune-start logic, usable both from the Flask route and at startup."""
    global autotune_threads, autotune_running
    if autotune_running:
        return "Autotuner is already running.", 400

    config = load_config()
    active_miners = [m for m in config.get("miners", []) if m.get("enabled")]
    if not active_miners:
        log_message("Start command received, but no miners are enabled for autotuning.", "warning")
        return "No miners enabled for autotuning.", 404

    log_message("Starting autotuning for enabled miners...", "success")
    autotune_running = True
    autotune_threads.clear()
    firmware.start(log_message)

    for miner in active_miners:
        thread = threading.Thread(
            target=monitor_and_adjust,
            args=(
                miner['ip'],
                miner.get('type', 'Unknown'),
                config.get('monitor_interval', 10),
                log_message,
                miner.get("min_freq"),
                miner.get("max_freq"),
                miner.get("min_volt"),
                miner.get("max_volt"),
                miner.get("max_temp"),
                miner.get("max_watts"),
                miner.get("start_freq"),
                miner.get("start_volt"),
                miner.get("max_vr_temp")
            )
        )
        thread.daemon = True
        thread.start()
        autotune_threads.append(thread)

    return "Autotuning started.", 200

@app.route('/api/autotune', methods=['GET'])
def get_autotune_state():
    return jsonify({"running": window.running if window else autotune_running})

@app.route('/api/autotune/start', methods=['POST'])
def start_autotuning():
    message, status_code = window.page_start() if window else _start_autotuning_core()
    return jsonify({"message": message}), status_code

@app.route('/api/autotune/stop', methods=['POST'])
def stop_autotuning():
    global autotune_running
    if window:
        window.page_stop()
        return jsonify({"message": "Autotuning stopped."})
    log_message("Stopping autotuning...", "warning")
    stop_autotune_logic()
    autotune_running = False
    stopping = [thread for thread in autotune_threads if thread.is_alive()]
    autotune_threads.clear()
    announce_stopped(stopping, log_message, lambda: autotune_running)
    return jsonify({"message": "Autotuning stopped."})

@app.route('/api/restart-miner/<string:ip>', methods=['POST'])
def restart_miner_api(ip):
    log_message(f"Restarting miner at {ip}...", "warning")
    msg = restart_bitaxe(ip)
    log_message(msg, "info")
    return jsonify({"message": msg})
