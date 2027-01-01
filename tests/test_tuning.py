"""Tries the tuner on made-up miners in awkward situations.

    python -m unittest discover tests
"""
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare
import simulator
from simulator import MODELS

START = 1_000_000                        # the simulated clock's first second
CASES = compare.cases()
tuner = simulator.load_tuner()
import chips                             # the same copies as the tuner's
import outages


def run(name, goal, hours=12, model=None, **options):
    kind, limits = CASES[name]
    limits = {**limits, "tune_mode": goal, **options.pop("limits", {})}
    miner = simulator.run(tuner, kind, limits, hours, model=model, **options)
    return miner, limits


class Tuning(unittest.TestCase):
    def assertWithin(self, miner, limits, over=0.5):
        """Every setting is in range, and hardly any time is spent above a limit."""
        for _, _, _, _, _, _, _, freq, volt in miner.history:
            self.assertTrue(limits["min_freq"] <= freq <= limits["max_freq"], freq)
            self.assertTrue(limits["min_volt"] <= volt <= limits["max_volt"], volt)
        self.assertLessEqual(simulator.summary(miner, limits)["over"], over)

    def test_settles(self):
        for name in ("Gamma 602", "Gamma 601", "NerdQAxe++", "NerdQAxe++ Rev 7", "Avalon Nano 3S"):
            for goal in ("max_hash", "efficiency"):
                with self.subTest(name, goal=goal):
                    miner, limits = run(name, goal, 24)
                    self.assertWithin(miner, limits)
                    self.assertLess(simulator.summary(miner, limits, 12)["moves"], 2)

    def test_lost_connection(self):
        gaps = [(START + 1800, START + 2400), (START + 7200, START + 14400)]
        for name in ("Gamma 602", "NerdQAxe++ Rev 7", "Avalon Nano 3S"):
            for goal in ("max_hash", "efficiency"):
                with self.subTest(name, goal=goal):
                    miner, limits = run(name, goal, offline=gaps)
                    calm, _ = run(name, goal)
                    self.assertWithin(miner, limits)
                    after, usual = (simulator.summary(m, limits, 8) for m in (miner, calm))
                    self.assertGreater(after["good"], usual["good"] * 0.97)

    def test_room_gets_hot(self):
        def room(now):
            return 12 if START + 4 * 3600 < now < START + 7 * 3600 else 0

        for name in ("Gamma 602", "Gamma 601", "NerdQAxe++", "Avalon Nano 3S"):
            for goal in ("max_hash", "efficiency"):
                with self.subTest(name, goal=goal):
                    miner, limits = run(name, goal, room=room)
                    # At its lowest clock there is nothing left for the tuner to do.
                    above = [row for row in miner.history if row[7] > limits["min_freq"] and (
                        row[5] > limits["max_temp"] + 0.5
                        or row[6] > limits.get("max_vr_temp", 999) + 0.5)]
                    self.assertLess(len(above) / len(miner.history), 0.05)

    def test_no_error_readings(self):
        """Without them, less voltage is only judged by the hashrate, so trim half as far."""
        for name in ("Gamma 602", "NerdQAxe++"):
            model = copy.copy(MODELS[name])
            model.reports_errors = False
            for goal in ("max_hash", "efficiency"):
                with self.subTest(name, goal=goal):
                    miner, limits = run(name, goal, model=model)
                    self.assertWithin(miner, limits)
                    self.assertLess(simulator.summary(miner, limits, 2)["errors"], 5)
                    table = chips.voltage_table(name, model.info, tuner.load_scaling_table())
                    lowest = min(row[8] - tuner.get_tier_voltage_for_freq(row[7], table)
                                 for row in miner.history)
                    self.assertGreaterEqual(lowest, -25)

    def test_weak_supply(self):
        """The clock stays where a 5 V supply still holds its voltage."""
        model = copy.copy(MODELS["Gamma 602"])
        model.volts_in, model.sag = 5100, 11      # 4.9 V at 18 W
        miner, _ = run("Gamma 602", "max_hash", model=model)
        volts = [model.volts_in - model.sag * row[4] for row in miner.history if row[0] > START + 7200]
        self.assertGreater(min(volts), 4800)

    def test_never_too_little_voltage(self):
        """Never more than max_undervolt_mv below the voltage that goes with the clock."""
        for name in ("Gamma 602", "Ultra, new", "NerdQAxe+, new"):
            kind, _ = CASES[name]
            table = chips.voltage_table(kind, MODELS[kind].info, tuner.load_scaling_table())
            for goal in ("max_hash", "efficiency"):
                with self.subTest(name, goal=goal):
                    miner, limits = run(name, goal)
                    for row in miner.history:
                        usual = min(max(tuner.get_tier_voltage_for_freq(row[7], table),
                                        limits["min_volt"]), limits["max_volt"])
                        self.assertGreaterEqual(row[8], usual - 50)

    def test_goal_and_limits_change(self):
        for name in ("Gamma 602", "NerdQAxe++", "Avalon Nano 3S"):
            with self.subTest(name):
                watts = {"Gamma 602": 20, "NerdQAxe++": 100, "Avalon Nano 3S": 95}[name]
                miner, limits = run(name, "max_hash", 16, events=[
                    (4, {"tune_mode": "efficiency"}), (8, {"tune_mode": "max_hash"}),
                    (12, {"max_watts": watts})])
                self.assertWithin(miner, limits)
                rows = [row for row in miner.history if row[0] > START + 15 * 3600]
                self.assertLess(sum(row[4] for row in rows) / len(rows), watts)

    def test_nano_recovers_from_too_little_voltage(self):
        """A firmware update can leave it at its lowest voltage."""
        miner, limits = run("Avalon Nano 3S", "max_hash", 2, start=(408, 3496))
        fine = next(row[0] for row in miner.history if row[8] >= 3652)
        self.assertLess(fine - START, 20 * 60)
        self.assertWithin(miner, limits)

    def test_nano_keeps_away_from_the_error_limit(self):
        """Else a slightly warmer hour makes it raise the voltage, and then search again."""
        for most in (3.0, 3.6, 4.0):
            with self.subTest(most):
                miner, limits = run("Avalon Nano 3S", "efficiency", limits={"max_error_percent": most})
                self.assertLess(simulator.summary(miner, limits, 8)["errors"], most * 0.93)

    def test_fan_warning(self):
        class Automatic(simulator.Miner):
            FAN = {"autofanspeed": 1, "temptarget": 69, "fanspeed": 40}
        usual, simulator.Miner = simulator.Miner, Automatic
        try:
            miner, _ = run("Gamma 602", "max_hash", 3)
        finally:
            simulator.Miner = usual
        self.assertEqual(sum("own fan control" in line[2] for line in miner.log), 1)


class Connection(unittest.TestCase):
    """A clock that cuts the miner's own Wi-Fi, as 805 MHz does on one Gamma 601."""
    CLOCK = 705                          # one that the made-up Gamma 601 climbs to

    def tearDown(self):
        outages._last.clear()

    def lines(self, miner, text):
        return [line for _, _, line in miner.log if text in line]

    def minutes(self, miner, clock):
        return sum(row[1] for row in miner.history if row[7] == clock) / 60

    def shaky(self, miner):
        """Gone for most of the time, but only at that clock."""
        return miner.freq == self.CLOCK and miner.clock.now % 170 < 130

    def test_avoids_the_clock(self):
        for name in ("Gamma 601", "NerdQAxe++"):
            with self.subTest(name):
                self.CLOCK = {"Gamma 601": 705, "NerdQAxe++": 800}[name]
                calm, limits = run(name, "max_hash", 6)
                self.assertGreaterEqual(calm.freq, self.CLOCK)
                miner, _ = run(name, "max_hash", 6, offline=self.shaky, signal=-53)
                self.assertLess(miner.freq, self.CLOCK)
                self.assertLess(self.minutes(miner, self.CLOCK), 40)
                self.assertEqual(len(self.lines(miner, "Lost the connection")), 1)

    def test_tries_it_again(self):
        """After 8 hours, and then stays away for another 8."""
        self.CLOCK = 800
        miner, _ = run("NerdQAxe++", "max_hash", 20, offline=self.shaky)
        lost = [minute for minute, _, text in miner.log if "Lost the connection" in text]
        self.assertEqual(len(lost), 3)
        for first, second in zip(lost, lost[1:]):
            self.assertGreater(second - first, 8 * 60)

    def test_message(self):
        before = f"192.0.2.1 -> Lost the connection twice at {self.CLOCK} MHz"
        for signal, text in (
                (-53, ". Wi-Fi signal is good (-53 dBm), so this clock probably disturbs its "
                      "connection. Going down -> "),
                (-80, ". Wi-Fi signal is weak (-80 dBm), so the signal or this clock is the cause. "
                      "Going down -> "),
                (None, ", so this clock probably disturbs its connection. Going down -> ")):
            with self.subTest(signal):
                miner, _ = run("Gamma 601", "max_hash", 3, offline=self.shaky, signal=signal)
                line, = self.lines(miner, "Lost the connection")
                self.assertRegex(line[len(before + text):], r"^\d+ MHz / \d+ mV$")
                self.assertEqual(line[:len(before + text)], before + text)

    def test_others_gone_too(self):
        """Then it is the network, and no clock is to blame."""
        outages._last["192.0.2.2"] = [START, None]
        miner, _ = run("Gamma 601", "max_hash", 6, offline=self.shaky)
        self.assertFalse(self.lines(miner, "Lost the connection"))

    def test_power_loss(self):
        """It was switched off, twice in half an hour."""
        gaps = [(START + 9000, START + 9200), (START + 10000, START + 10200)]

        def started(now):
            return max([START - 5000] + [end - 20 for _, end in gaps if end <= now])
        miner, _ = run("Gamma 601", "max_hash", 6, offline=gaps, started=started, signal=-60)
        self.assertFalse(self.lines(miner, "Lost the connection"))
        back = self.lines(miner, "Back online")
        self.assertEqual(len(back), 2)
        for line in back:
            self.assertRegex(line, r"^192\.0\.2\.1 -> Back online after \d+ failed reads \(\d+ min( \d+ s)?\) "
                                   r"at \d+ MHz / \d+ mV\. Wi-Fi -60 dBm, restarted\.$")

    def test_short_gaps(self):
        """A single failed read now and then changes nothing."""
        miner, _ = run("Gamma 601", "max_hash", 6, offline=lambda m: m.clock.now % 600 < 4)
        self.assertFalse(self.lines(miner, "Lost the connection") + self.lines(miner, "Back online"))

    def test_best_efficiency(self):
        """It has a search of its own, which a lost connection doesn't steer."""
        miner, _ = run("Gamma 601", "efficiency", 6, offline=self.shaky)
        self.assertFalse(self.lines(miner, "Lost the connection"))

    def test_setting_that_did_not_arrive(self):
        """It is sent again, or the readings would count for the wrong clock."""
        lost = []

        class Shaky(simulator.Miner):
            def request(self, method, url, **more):
                if method == "patch" and len(lost) < 4 and self.clock.now > START + 600:
                    lost.append(more["json"])
                    self.clock.now += 10
                    raise simulator.requests.exceptions.ConnectTimeout("offline")
                return super().request(method, url, **more)
        usual, simulator.Miner = simulator.Miner, Shaky
        try:
            miner, _ = run("Gamma 601", "max_hash", 4)
        finally:
            simulator.Miner = usual
        self.assertEqual(len(lost), 4)
        said = self.lines(miner, "Applied settings")[-1]
        self.assertIn(f"Voltage = {miner.volt}mV, Frequency = {miner.freq}MHz", said)

    def test_back_online(self):
        for info, text in (
                ({"uptimeSeconds": 9000, "wifiRSSI": -53}, " Wi-Fi -53 dBm, kept running."),
                ({"uptimeSeconds": 100}, " Restarted."), ({"wifiRSSI": -53}, " Wi-Fi -53 dBm."), ({}, "")):
            with self.subTest(info):
                connection = outages.Connection("192.0.2.1")
                connection.back(info, 1000)
                for second in range(8):
                    connection.failed(1010 + second)
                self.assertEqual(
                    outages.back_online(connection.back(info, 1010 + 676), "805 MHz / 1173 mV"),
                    "Back online after 8 failed reads (11 min 16 s) at 805 MHz / 1173 mV." + text)


class Voltages(unittest.TestCase):
    def test_other_chips_keep_their_stock_voltage(self):
        from discover import STOCK
        for name, (_, _, stock, _, _, volt, _) in STOCK.items():
            info = MODELS[name].info if name in MODELS else {}
            if info.get("ASICModel") in (None, "BM1370"):
                continue
            table = chips.voltage_table(name, info, [])
            self.assertEqual(tuner.get_tier_voltage_for_freq(stock, table), volt, name)

    def test_unknown_chip_has_no_table(self):
        self.assertEqual(chips.voltage_table("New", {"ASICModel": "BM1373"}, [(500, 1100)]), [])

    def test_good_hashrate(self):
        self.assertAlmostEqual(tuner.good_hashrate({"hashRateHasErrors": True}, 1000, 9), 910)
        self.assertEqual(tuner.good_hashrate({}, 1000, 9), 1000)
        self.assertEqual(tuner.good_hashrate({"hashRateHasErrors": True}, 1000, None), 1000)

    def test_hashrate_text(self):
        for ghs, text in ((0, "0.00 GH/s"), (999.99, "999.99 GH/s"), (999.996, "1.00 TH/s"),
                          (1000, "1.00 TH/s"), (1268, "1.27 TH/s"), (19120, "19.12 TH/s"),
                          (None, "-")):
            self.assertEqual(tuner.hashrate_text(ghs), text)
        self.assertEqual(tuner.hashrate_text(998.4, 0), "998 GH/s")
        self.assertEqual(tuner.hashrate_text(999.6, 0), "1.00 TH/s")

    def test_hashrate_pair(self):
        for pair, text in (((800, 950), "800/950 GH/s"), ((800, 1330), "0.80/1.33 TH/s"),
                           ((1330, 950), "1.33/0.95 TH/s"), ((None, 1330), "-/1.33 TH/s"),
                           ((None, None), "-/- GH/s")):
            self.assertEqual(tuner.hashrate_pair(*pair), text)

    def test_steady_hashrate(self):
        self.assertAlmostEqual(tuner.steady_hashrate(980, 1000, 1), 990)
        self.assertAlmostEqual(tuner.steady_hashrate(800, 1000, 1), 824)
        self.assertEqual(tuner.steady_hashrate(980, 1000, None), 980)
        self.assertEqual(tuner.steady_hashrate(980, 0, 1), 980)


if __name__ == "__main__":
    unittest.main()
