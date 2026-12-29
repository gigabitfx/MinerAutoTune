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
import chips                             # the same copy as the tuner's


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

    def test_steady_hashrate(self):
        self.assertAlmostEqual(tuner.steady_hashrate(980, 1000, 1), 990)
        self.assertAlmostEqual(tuner.steady_hashrate(800, 1000, 1), 824)
        self.assertEqual(tuner.steady_hashrate(980, 1000, None), 980)
        self.assertEqual(tuner.steady_hashrate(980, 0, 1), 980)


if __name__ == "__main__":
    unittest.main()
