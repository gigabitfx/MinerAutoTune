"""The core voltage that goes with each clock, for every chip the program knows.

cpu_voltage_scaling_safeguards.csv was made for the BM1370. Older chips need more:
its 1079 mV at 500 MHz makes a BM1397 fail, which runs at 1400 mV from the factory.
"""
import re

from discover import STOCK

CHIP = re.compile(r"BM\d{4}")
STEP = 5                    # MHz, like the table for the BM1370


def chip_of(miner_type, info=None):
    """For example "BM1368", from what the miner says or else its type; None if unknown."""
    for text in ((info or {}).get("ASICModel"), miner_type):
        found = CHIP.search(str(text or ""))
        if found:
            return found.group()
    return None


def _stock(miner_type, chip):
    """(stock MHz, highest offered MHz, stock mV, highest offered mV), or None."""
    name = (miner_type or "").split(" (")[0]
    model = max((model for model in STOCK if name == model or name.startswith(model + " ")),
                key=len, default=None)
    if model is None:       # not a known model, but perhaps with a known chip
        model = {"BM1397": "Max", "BM1366": "Ultra", "BM1368": "Supra"}.get(chip)
    if model is None:
        return None
    _, high, stock, _, high_volt, volt, _ = STOCK[model]
    return stock, high, volt, high_volt


def voltage_table(miner_type, info, bm1370_table):
    """The pairs of clock and voltage for this miner, as load_scaling_table gives them.

    For other chips than the BM1370 there is no measured table. Theirs keeps the stock
    voltage up to the stock clock. Above it, the voltage rises evenly to the highest one
    that the firmware offers, at the highest clock it offers.
    """
    chip = chip_of(miner_type, info)
    if chip in (None, "BM1370"):
        return bm1370_table
    known = _stock(miner_type, chip)
    if known is None:
        return []
    stock, high, volt, high_volt = known
    slope = (high_volt - volt) / (high - stock)
    clocks = sorted({stock, *range(300, 1001, STEP)})
    return [{"frequency_(mhz)": clock, "voltage": round(volt + slope * max(0, clock - stock))}
            for clock in clocks]
