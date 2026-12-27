"""The web page's server: its settings, who may use it, and starting and stopping it."""
import hashlib
import hmac
import ipaddress
import socket
import threading
import time
from types import SimpleNamespace

from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.serving import WSGIRequestHandler, make_server

from config import IN_DOCKER, load_config, own_address

# Kept in config.json under "web_server".
DEFAULTS = {
    "enabled": False,           # desktop window only: run the page while it is open
    "network": False,           # False: only this computer can open it
    "port": 5000,
    "ask_password": False,
    "user": "admin",
    "password": "",             # a hash, never the password itself
    "allow_changes": True,      # False: the page only shows things
    "refresh": 15,              # seconds between readings of the miners
    "lines": 200,               # console lines the page shows
}
LIMITS = {"port": (1, 65535), "refresh": (5, 3600), "lines": (50, 5000)}

hash_password = generate_password_hash


def settings(config, window=True):
    """The web server settings, with defaults for what is missing or unusable.

    window: False when the program runs without one. The page is then its only
    purpose, so the home network can open it unless that was switched off.
    """
    entry = config.get("web_server")
    entry = entry if isinstance(entry, dict) else {}
    values = {}
    for key, default in DEFAULTS.items():
        value = entry.get(key, default)
        if type(value) is not type(default):
            # Never drop the password or allow changes because of a typing error.
            value = {"ask_password": True, "allow_changes": False}.get(key, default)
        low, high = LIMITS.get(key, (None, None))
        values[key] = value if low is None or low <= value <= high else default
    if not window and "network" not in entry:
        values["network"] = True
    if IN_DOCKER:               # Docker decides who can open it, and at which port
        values.update(network=True, port=DEFAULTS["port"])
    return SimpleNamespace(**values, window=window)


def current():
    """The settings in force."""
    return server.settings or settings(load_config(), window=False)


_known_good = None              # fingerprint of the last name and password that were right


def password_ok(chosen, login):
    """Whether a request's user name and password are right. login: Flask's authorization."""
    global _known_good
    if not chosen.ask_password:
        return True
    if not chosen.password or login is None or login.type != "basic":
        return False
    user, password = login.username or "", login.password or ""
    # Checking the hash is slow on purpose, and the page asks many times a minute.
    fingerprint = hashlib.sha256(repr((user, password, chosen.user, chosen.password))
                                 .encode()).digest()
    if _known_good and hmac.compare_digest(fingerprint, _known_good):
        return True
    try:
        right = check_password_hash(chosen.password, password)
    except ValueError:
        right = False                       # not a hash
    if right and hmac.compare_digest(user.encode(), chosen.user.encode()):
        _known_good = fingerprint
        return True
    time.sleep(1)                           # slows down guessing
    return False


def own_name(host):
    """Whether this is a name for this computer: its address, "localhost" or its own name.

    A website can point a name of its own at this computer to get around the
    browser's rules, so other names are refused.
    """
    name = host.rsplit(":", 1)[0].lower()
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        computer = socket.gethostname().lower()
        return name in ("localhost", computer) or name.startswith(computer + ".")


class _QuietHandler(WSGIRequestHandler):
    def log(self, *args):
        pass                                # not a line for every request


def _listen(host, port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Without this, Windows lets two programs use the same port.
        option = getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR)
        listener.setsockopt(socket.SOL_SOCKET, option, 1)
        listener.bind((host, port))
        listener.listen(128)
    except OSError:
        listener.close()
        raise
    return listener


class WebServer:
    def __init__(self):
        self.settings = self.url = self.problem = None
        self._server = self._thread = None
        self._lock = threading.Lock()

    def start(self, app, chosen):
        """Run the page with these settings. Returns what went wrong, or None."""
        with self._lock:
            self._stop()
            try:
                listener = _listen("0.0.0.0" if chosen.network else "127.0.0.1", chosen.port)
            except OSError as error:
                self.problem = (f"Port {chosen.port} can't be used. Another program may be using "
                                f"it, so try another port. ({error.strerror or error})")
                return self.problem
            with listener:                  # the server makes a copy of it
                self._server = make_server(*listener.getsockname(), app, threaded=True,
                                           request_handler=_QuietHandler, fd=listener.fileno())
            self.settings = chosen
            address = own_address() if chosen.network else None
            self.url = f"http://{address or 'localhost'}:{chosen.port}"
            self._thread = threading.Thread(target=self._server.serve_forever, args=(0.1,),
                                            daemon=True)
            self._thread.start()
            return None

    def stop(self):
        with self._lock:
            self._stop()

    def _stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join()
        self._server = self._thread = self.settings = self.url = self.problem = None

    def wait(self):
        """Keep going until Ctrl+C."""
        try:
            while self._thread and self._thread.is_alive():
                self._thread.join(1)
        except KeyboardInterrupt:
            self.stop()


server = WebServer()
