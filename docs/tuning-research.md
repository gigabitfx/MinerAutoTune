# How to tune each miner

This is the research behind the tuning in this program: what limits each supported miner, which methods work for each goal, and which were left out. The [readme](../README.md#how-tuning-works) describes what the program does.

**Where the numbers come from**

- **Measured:** 15 days of logs from a Gamma 601, a Gamma 602, a NerdQAxe++, a NerdQAxe++ Rev 7 and an Avalon Nano 3S. They are single miners. Another one of the same model can differ a lot.
- **Simulated:** made-up miners in `tests/` that follow those measurements. The models that weren't measured (Max, Ultra, Hex, Supra, Supra Hex, GammaTurbo, NerdAxe, NerdQAxe+ and NerdOCTAXE) are rough guesses around their stock settings. They show whether the tuning works, not what a real miner will reach.
- **Read:** the source code of the firmwares, and public guides and tools, linked below.

## What decides the result

**Power** follows the clock and the square of the voltage. For each measured miner, `a + b × MHz × V² + c × V²` fits the logged watts within 1 to 4%.

**Errors** rise steeply once the voltage is too low for the clock. On a BM1370, each extra MHz needs about 0.4 mV more. So a chip that runs well at 30 mV below the usual voltage at one clock does so at nearby clocks too, and the program can keep that saving while it climbs.

**Chips differ.** At 625 MHz, the best voltage of the Gamma 602 was 1060 mV and that of the Gamma 601 was 1110 mV. No table can know that, so it has to be measured on each miner.

## Good hashes and failed hashes

A Bitaxe counts every hash its chip tried, including the failed ones ([source](https://github.com/bitaxeorg/ESP-Miner)). Too low a voltage then looks efficient. The Gamma 602 at 625 MHz:

| Voltage | J/TH as reported | J/TH of good hashes |
|---|---|---|
| 1040 mV | **13.83** | 14.42 |
| 1050 mV | 13.87 | 14.09 |
| 1060 mV | 13.87 | **14.02** |
| 1070 mV | 14.01 | 14.14 |

The 1040 mV row comes from earlier logs than the others.

The NerdQAxe++ and the Nano 3S already leave failed hashes out. The program therefore subtracts errors on a Bitaxe only, and only when it compares settings.

## Max Hashrate

| Limited by | What helps |
|---|---|
| Heat, VR temperature or power | Less voltage, if there are few errors. 10 mV less saves about 1.7% of the power, which allows about 1% more clock. |
| Errors | More voltage, if there is room for the heat |
| Max Freq | Nothing, except a higher Max Freq |
| The supply of a 5 V miner | A better supply or cable. Below 4.9 V, the Bitaxe firmware lowers the clock by itself. |

Mujina's own tuner makes the same trade when power stops it ([source](https://github.com/IxTechCrypto/mujina)). Luxor's firmware for large miners also looks for the lowest voltage a board can hold at its clock ([documentation](https://docs.luxor.tech/firmware/features/autotuner)).

**What your own limits cost.** Simulated good hashrate at three values of Max VR Temp:

| Max VR Temp | Gamma 602 | Gamma 601 |
|---|---|---|
| 70 °C | 1593 GH/s | 1388 GH/s |
| 75 °C | 1684 GH/s | 1502 GH/s |
| 80 °C | 1697 GH/s | 1606 GH/s |

The Bitaxe firmware itself only steps in at 105 °C, and a [public benchmark tool](https://github.com/mrv777/Bitaxe-Hashrate-Benchmark) stops at 86 °C. The program never raises your limits. Better cooling of the regulator gives the same gain without a higher limit.

## Best Efficiency

A lower clock needs less voltage, so energy per hash falls with the clock, until the power that the board always uses weighs too much. On both Gammas that point is below 625 MHz, the Min Freq they were measured with. **Min Freq** then decides the result, and the program says so in the console.

[One public benchmark collection](https://d-central.tech/bitaxe-benchmarks/) gives these as the most efficient settings, and the same order of work: first the voltage, then the clock.

| Model | Clock | Voltage | J/TH |
|---|---|---|---|
| Gamma | 490 MHz | 1100 mV | 15.0 |
| Supra | 450 MHz | 1150 mV | 18.5 |
| Ultra | 450 MHz | 1150 mV | 25.5 |

J/TH readings vary by about 1% at a fixed setting, and a step of 10 mV changes them by about as much. Most of that is the hashrate: on a Bitaxe, the average of one minute differs by about 0.85% from the next, against 0.2 to 0.35% for the power. So the program works out the good hashrate from the clock and the errors, unless the counted one is clearly lower or there are no error readings. That is two to three times steadier. The program starts with steps of 30 mV, and accepts one when the power clearly falls and the good hashrate stays within 1%.

## By chip

| Chip | Models | Voltage for a clock |
|---|---|---|
| BM1370 | Gamma, GammaTurbo, NerdAxe Gamma, NerdQAxe++, NerdOCTAXE-γ | The table `cpu_voltage_scaling_safeguards.csv` |
| BM1368 | Supra, Supra Hex, NerdQAxe+, NerdOCTAXE+ | From its stock settings |
| BM1366 | Ultra, Hex, NerdAxe | From its stock settings |
| BM1397 | Max | From its stock settings |
| A3197S | Avalon Nano 3S | Searched directly, in the firmware's own voltage steps |

"From its stock settings" means the stock voltage up to the stock clock. Above that it rises evenly to the highest voltage the firmware offers, at the highest clock it offers.

Before, the table for the BM1370 was used for all of them. For a Bitaxe Max, which runs at 425 MHz and 1400 mV from the factory, it gives 1079 mV at 500 MHz. In the simulator, 20% of its hashes then failed.

**Avalon Nano 3S.** The one measured was at its power limit 87% of the time, with 2.2 to 3.4% errors on every chip. It needs about 4½ minutes after each change before its readings can be trusted, because they are averages over more than 2 minutes. Best Efficiency gives up more hashrate here than on the other miners.

## Results on real miners

Three miners ran the new tuning for 22 to 48 hours per goal in December 2026, compared with the logs of the week before. Max Undervolt was 80 mV instead of 50. None of them restarted.

| Miner and goal | Good hashrate | J/TH | Errors | Over a limit | Changes per hour |
|---|---|---|---|---|---|
| Gamma 602, Max Hashrate | 1424 → 1501 GH/s (+5.4%) | 17.71 → 15.96 (−9.9%) | 0.01 → 1.1% | 0.5 → 0.4% of the time | 11.0 → 4.0 |
| Gamma 602, Best Efficiency | 1265 → 1257 GH/s | 14.45 → 14.18 (−1.9%) | 1.2 → 1.1% | never | 9.0 → 1.1 |
| NerdQAxe++ Rev 7, Max Hashrate | 5820 → 5836 GH/s | 15.94 → 15.49 (−2.8%) | not comparable | 3.4 → 0.1% | 6.8 → 2.6 |
| Avalon Nano 3S, Max Hashrate | 5653 → 5668 GH/s | 19.38 → 19.34 | 2.6 → 2.3% | 0.04 → 0.3% | 1.0 → 1.0 |

- The room was about 1 °C warmer than the week before, so the real gain is slightly larger. The Gamma 601 kept the old tuning and lost 2 to 4% hashrate.
- The Gamma 602 gained the most: it ran about 80 mV below the usual voltage for its clock.
- Best Efficiency on the Nano 3S had no useful earlier logs. Compared with its own Max Hashrate, it used 4% less energy per hash (18.52 J/TH) and gave up 16% of its hashrate (4748 GH/s). The simulator had promised twice that saving.
- The NerdQAxe++ Rev 7 also had no earlier logs of Best Efficiency. At its Min Freq of 700 MHz, it used 3% less energy per hash than in Max Hashrate (15.09 J/TH), with 5% less hashrate.
- On the Nano 3S, errors change by about 1% over the day. A setting close to Max Err % then has to be left again, so Best Efficiency now only accepts settings below 90% of that limit.

## Results in the simulator

24 hours, the average of two runs, compared with the tuning before this research.

| Miner | Max Hashrate: good hashrate | changes per hour | Best Efficiency: J/TH | changes per hour |
|---|---|---|---|---|
| Gamma 602 | +6.6% | 0.5 → 1.2 | −1.1% | 6.9 → 0.9 |
| Gamma 601 | 0.0% | 0.8 → 0.5 | −1.9% | 7.0 → 1.2 |
| NerdQAxe++ | +3.4% | 0.5 → 0.7 | −2.0% | 6.6 → 0.9 |
| NerdQAxe++ Rev 7 | +1.4% | 0.5 → 1.1 | −0.5% | 5.1 → 1.2 |
| Avalon Nano 3S | 0.0% | 0 → 0 | −8.2%, with 11.5% less hashrate | 0 → 1.1 |

- The Gamma 601 gains nothing in Max Hashrate, because its errors are already too high to lower the voltage.
- With Max Undervolt at 80 mV instead of 50, the Gamma 602 goes down to 1050 mV in Best Efficiency and uses 6% less energy per hash than with 50. It makes no difference to the Gamma 601, which needs more voltage.
- With their starting limits, new miners with a BM1370 stay within 0.5% of what they did before. The guessed models with older chips gain 2 to 4% hashrate (the Max 36%) or save 4 to 8% energy per hash.
- In Max Hashrate, the Ultra, Hex, Supra, Supra Hex and NerdAxe also use 5 to 10% more energy per hash, because they get a higher voltage for their clock.

## What was left out

| Method | Why |
|---|---|
| Restarting the miner for every test, as benchmark tools do | It loses hashrate, and the readings settle without it |
| Testing a whole grid of clocks and voltages, or [searching it with Optuna](https://github.com/Pythoniasm/espminer-optim) | It takes hours, and the result is outdated when the room gets warmer |
| A separate clock for each chip of the Nano 3S | Its chips were close together, and the firmware clears those settings after manual tuning |
| Changing the miner's own fan target | It is the owner's choice. The program only warns when it keeps the miner from climbing. |
| Raising limits automatically | They are there to protect the miner |

## Sources

- Firmware: [ESP-Miner](https://github.com/bitaxeorg/ESP-Miner) (Bitaxe), [ESP-Miner-NerdQAxePlus](https://github.com/shufps/ESP-Miner-NerdQAxePlus), [Mujina](https://github.com/IxTechCrypto/mujina) (Nano 3S)
- Tools: [Bitaxe-Hashrate-Benchmark](https://github.com/mrv777/Bitaxe-Hashrate-Benchmark), [espminer-optim](https://github.com/Pythoniasm/espminer-optim)
- Guides: D-Central on [Bitaxe benchmarks](https://d-central.tech/bitaxe-benchmarks/), [Bitaxe overclocking](https://d-central.tech/bitaxe-overclocking-guide), [NerdQAxe overclocking](https://d-central.tech/nerdqaxe-overclocking-guide) and [auto-tuning scripts](https://d-central.tech/bitaxe-auto-tuning-scripts-guide), Solo Satoshi on [Bitaxe overclocking](https://www.solosatoshi.com/bitaxe-overclocking-guide/) and [Mujina on the Nano 3S](https://www.solosatoshi.com/avalon-nano-3s-mujina-guide/)
- Large miners: [Luxor's autotuner](https://docs.luxor.tech/firmware/features/autotuner), [Braiins OS autotuning](https://academy.braiins.com/braiins-os/autotuning)
