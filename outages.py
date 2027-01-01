"""Lost connections: how long a miner was gone, and whether its clock is to blame.

A miner's chips give off radio noise that depends on their clock. At some clocks that
can disturb its own Wi-Fi: measured on a Gamma 601, which lost 80% of its packets at
805 MHz and none at 795 MHz, with a good signal at both.
"""
import threading
from collections import namedtuple

MANY = 2                     # failed reads in a row; a single one is no news
AGAIN = 30 * 60              # a second outage this soon after the first counts against the clock
AVOID = 8 * 3600             # seconds to stay away from such a clock
WEAK_SIGNAL = -75            # dBm

# seconds: how long it was gone; restarted: None if that isn't known; signal: in dBm, or
# None; alone: no other miner was gone at the same time.
Outage = namedtuple("Outage", "start end seconds reads restarted signal alone")

_last = {}                   # ip -> [start, end] of its last outage; no end while it lasts
_lock = threading.Lock()


def duration(seconds):
    minutes, seconds = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    parts = [f"{value} {unit}" for value, unit in ((hours, "h"), (minutes, "min"), (seconds, "s"))
             if value]
    return " ".join(parts[:2]) or "0 s"


class Connection:
    """One miner's connection, as its monitor sees it."""

    def __init__(self, ip):
        self.ip = ip
        self.answered = self.since = None
        self.reads = 0
        self.lost_at = {}            # clock -> when its last outage ended

    def failed(self, now):
        self.reads += 1
        self.since = self.since or now
        if self.reads >= MANY:
            with _lock:
                _last[self.ip] = [self.since, None]

    def back(self, info, now):
        """It answered. Returns the outage that is over now, or None."""
        answered, self.answered = self.answered, now
        if not self.reads:
            return None
        reads, since = self.reads, self.since
        self.reads, self.since = 0, None
        with _lock:
            if reads >= MANY:
                _last[self.ip] = [since, now]
            alone = not any(ip != self.ip and (end is None or end >= since)
                            for ip, (_, end) in _last.items())
        uptime, signal = info.get("uptimeSeconds"), info.get("wifiRSSI")
        restarted = None
        if isinstance(uptime, (int, float)) and answered is not None:
            restarted = uptime < now - answered - 5
        if not isinstance(signal, (int, float)) or signal >= 0:
            signal = None
        return Outage(since, now, now - since, reads, restarted, signal, alone)

    def blames(self, clock, outage):
        """Whether this is the second outage in a short time that only this clock explains."""
        if outage.reads < MANY or outage.restarted or not outage.alone:
            return False
        before, self.lost_at[clock] = self.lost_at.get(clock), outage.end
        if before is None or outage.start - before > AGAIN:
            return False
        del self.lost_at[clock]
        return True

    def close(self):
        """Its monitor stops, so nobody knows any longer whether it answers."""
        with _lock:
            _last.pop(self.ip, None)


def back_online(outage, setting=""):
    """What to say about an outage that is over. setting: such as "805 MHz / 1173 mV"."""
    more = [f"Wi-Fi {outage.signal:g} dBm"] if outage.signal is not None else []
    if outage.restarted is not None:
        more.append("restarted" if outage.restarted else "kept running")
    more = ", ".join(more)
    return (f"Back online after {outage.reads} failed reads ({duration(outage.seconds)})"
            + (f" at {setting}" if setting else "") + "."
            + (f" {more[0].upper()}{more[1:]}." if more else ""))


def blame(outage, clock):
    """Why the tuner leaves this clock."""
    lost = f"Lost the connection twice at {clock} MHz"
    if outage.signal is None:
        return f"{lost}, so this clock probably disturbs its connection"
    if outage.signal < WEAK_SIGNAL:
        return (f"{lost}. Wi-Fi signal is weak ({outage.signal:g} dBm), so the signal or this "
                "clock is the cause")
    return (f"{lost}. Wi-Fi signal is good ({outage.signal:g} dBm), so this clock probably "
            "disturbs its connection")
