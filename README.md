# Miner AutoTune

Monitors and tunes small Bitcoin miners on your home network. It finds the best clock speed and voltage for each miner within the temperature and power limits you set, and keeps adjusting while they run.

![The Miner AutoTune window with example miners](docs/screenshot.png)

> **Warning:** this program overclocks hardware. Wrong limits can shorten the life of a miner, damage it, or overload its power supply. Set limits that suit your cooling and your power supply, and use it at your own risk.

## Contents

- [Supported miners](#supported-miners)
- [Supported platforms](#supported-platforms)
- [Install and start](#install-and-start)
- [First setup](#first-setup)
- [Main window](#main-window)
- [How tuning works](#how-tuning-works)
- [Settings](#settings)
- [Avalon Nano 3S](#avalon-nano-3s)
- [Web version](#web-version)
- [Docker](#docker)
- [Logs and tools](#logs-and-tools)
- [Troubleshooting](#troubleshooting)
- [Donate](#donate)
- [Credits and license](#credits-and-license)

## Supported miners

| Miner | Notes |
|---|---|
| Bitaxe Gamma 601 and 602 | Other Bitaxe models with the same web interface may work, but aren't tested. |
| NerdQAxe++, including Rev 7 | Firmware 1.1.3 or newer also reports hardware errors. |
| Avalon Nano 3S with [Mujina](https://github.com/IxTechCrypto/mujina) firmware | Recognized when you add it, and [set up for you](#avalon-nano-3s). |

## Supported platforms

| Platform | How you use it | What is tested |
|---|---|---|
| [Windows](#windows) | Window, web page | Windows 11, tuning real miners. Windows 10 should work, but isn't tested. |
| [Linux](#linux-and-raspberry-pi) | Window, web page | Ubuntu 22.04, 24.04 and 26.04. On Debian 13, Fedora and Arch, only installing and starting. |
| [Raspberry Pi](#linux-and-raspberry-pi) | Window, web page | Not tested. The steps for Linux are meant for it too. |
| [macOS](#macos) | Window, web page | macOS 15, with made-up miners. |
| [Umbrel](#umbrel) | Web page | umbrelOS 2.1.1 on Intel/AMD, showing real miners. |
| [Docker](#docker) | Web page | Intel/AMD and 64-bit ARM, with a made-up miner. |

- **Tuning real miners** has only been tested on Windows.
- **Python 3** is needed on Windows, Linux and macOS. On Windows, the program is tested with Python 3.14.
- **Only on Windows:** a message about new versions, the **Start at Logon** setting, and the **System Default** theme. Umbrel offers new versions in its own App Store.

## Install and start

Choose the steps for [Windows](#windows), [Linux and Raspberry Pi](#linux-and-raspberry-pi), [macOS](#macos), [Umbrel](#umbrel) or [Docker](#docker).

### Windows

1. Install Python from [python.org](https://www.python.org/downloads/), if you don't have it. To check, open a terminal and run `python --version`.
2. Download `MinerAutoTune.zip` from the [latest release](https://github.com/gigabitfx/MinerAutoTune/releases/latest) and unpack it into a folder where it can stay, such as `C:\MinerAutoTune`.
3. Open that folder in File Explorer, right-click an empty area and choose **Open in Terminal**. Then run:

   ```powershell
   python -m pip install -r requirements.txt
   python minerautotune.py
   ```

   The first command downloads the packages the program needs. The second puts a **Miner AutoTune** shortcut on your desktop and opens the program.

From then on, open the program with the shortcut. If it is already open, the shortcut brings its window forward instead of opening a second copy.

**Start it with Windows:** turn on **Start at Logon** on the **Tuner** page in Settings. Turn on **Auto Start** as well, so tuning starts by itself.

**If you move the folder:** turn **Start at Logon** off first and on again afterwards. Delete the desktop shortcut and run `python minerautotune.py` in the new place.

**If an antivirus blocks something:** please don't switch it off. Report the file as a [false alarm to Microsoft](https://www.microsoft.com/en-us/wdsi/filesubmission), and [open an issue](https://github.com/gigabitfx/MinerAutoTune/issues) here.

Versions before 1.0.3 came with an installer, `Miner AutoTune.exe`. New versions don't, because it isn't signed with a certificate and antivirus programs sometimes blocked it by mistake. If you installed the program with it, nothing changes: your copy keeps its exe, its shortcuts and its updates.

#### Update

The title of the main window shows which version you have. When a new version is out, **Update to** and its number appear in the menu bar, after **Exit**. The program looks for one on GitHub once a day and sends nothing about you or your miners. In a folder with `.git`, it never offers an update.

1. Choose **Update to**. It opens the download page in your browser. Download `MinerAutoTune.zip`.
2. Choose **Exit** in the program and wait until it has closed.
3. Unpack the zip into the program's folder and let Windows replace the files. Your settings and logs aren't in the zip, so they stay.
4. Open the program again. If it doesn't open, run the two commands from step 3 above again.

**With the exe of an older version**, **Update to** does all this for you after you choose **Update**. The replaced files and a copy of your settings are kept in `previous version` in the program's folder, until the next update. To go back, choose **Exit** and copy everything from there into the program's folder. This also brings back the settings from that time.

#### Uninstall

1. Turn off **Start at Logon** in Settings, then choose **Exit**. Your miners keep running with their current settings.
2. Delete the desktop shortcut and the program's folder. Your settings and logs are in that folder too: keep `config.json` and `logs` if you want to use them again.

**With the exe of an older version:** open Windows **Settings**, choose **Apps**, then **Installed apps**. Find **Miner AutoTune**, choose **...**, then **Uninstall**. It keeps your settings and logs, unless you tick **Also delete my settings and logs**.

Python and its packages stay installed. You can uninstall Python from the same Windows list if nothing else needs it.

### Linux and Raspberry Pi

1. Install Python, its window toolkit Tkinter, and what the download needs.

   Debian, Ubuntu and Raspberry Pi OS:

   ```bash
   sudo apt update && sudo apt install python3-venv python3-tk curl unzip
   ```

   Fedora:

   ```bash
   sudo dnf install python3 python3-tkinter curl unzip
   ```

   Arch Linux:

   ```bash
   sudo pacman -S python tk curl unzip
   ```

2. Download the latest release into the folder `MinerAutoTune` in your home folder, and install its packages there:

   ```bash
   mkdir -p ~/MinerAutoTune
   cd ~/MinerAutoTune
   curl -LO https://github.com/gigabitfx/MinerAutoTune/releases/latest/download/MinerAutoTune.zip
   unzip -o MinerAutoTune.zip
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```

3. Start it:

   ```bash
   cd ~/MinerAutoTune
   .venv/bin/python main.py
   ```

**Without a screen,** add `headless` to the last command and open the [web version](#web-version) in a browser. To start it with the computer, use the [systemd steps](#start-it-with-linux).

**Start the window at sign-in:** this makes a file that opens the program when you sign in to the desktop.

```bash
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/miner-autotune.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Miner AutoTune
Path=$HOME/MinerAutoTune
Exec="$HOME/MinerAutoTune/.venv/bin/python" main.py
EOF
```

### macOS

1. Install the newest Python with its window toolkit Tkinter. With [Homebrew](https://brew.sh):

   ```bash
   brew install python python-tk
   ```

   Without Homebrew, use the installer from [python.org](https://www.python.org/downloads/macos/). It includes Tkinter.

2. Download the latest release into the folder `MinerAutoTune` in your home folder, and install its packages there:

   ```bash
   mkdir -p ~/MinerAutoTune
   cd ~/MinerAutoTune
   curl -LO https://github.com/gigabitfx/MinerAutoTune/releases/latest/download/MinerAutoTune.zip
   unzip -o MinerAutoTune.zip
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```

3. Start it:

   ```bash
   cd ~/MinerAutoTune
   .venv/bin/python main.py
   ```

If macOS asks whether Terminal or Python may find devices on your local network, choose **Allow**. Otherwise the program can't reach your miners.

**Start it at sign-in:** this makes a file that opens the program in Terminal. Then open **System Settings**, **General**, **Login Items**, and add `start.command` from the `MinerAutoTune` folder with **+**.

```bash
cat > ~/MinerAutoTune/start.command <<'EOF'
#!/bin/bash
cd "$(dirname "$0")"
exec .venv/bin/python main.py
EOF
chmod +x ~/MinerAutoTune/start.command
```

### Umbrel

1. In umbrelOS, open the **App Store**, choose **...** at the top right, then **Community App Stores**. If you already have such a store, choose **Manage** there.
2. Paste this address and choose **Add**:

   ```text
   https://github.com/gigabitfx/MinerAutoTune
   ```

3. Open the **gigabitfx** store and install **Miner AutoTune**.
4. Open the app and choose **Scan Network**, then **Local**. Check each miner's limits under **AutoTuner Settings**, tick **Enable**, choose **Save**, then **Start Autotuner**.

It is the [web version](#web-version) of the program, so there is no desktop window.

- **Only one tuner:** don't let the desktop program or another tuner work on the same miners. They would undo each other's changes.
- **After a restart:** tick **Auto Start** under **Global Settings**, so tuning starts again by itself when the Umbrel or the app restarts.
- **Password:** the page is behind your Umbrel login. It uses no password of its own.
- **Update:** Umbrel shows new versions in its App Store. Your settings and logs stay.
- **Uninstall:** right-click the app and choose **Uninstall**. This also deletes its settings and logs. Your miners keep running with their current settings.
- **Settings and logs** are in `umbrel/app-data/gigabitfx-miner-autotune/data`. To use the settings of a desktop copy, stop the app, put your `config.json` into `config` there, and start the app.
- **Time zone:** the first browser that opens the page sets it. You can change it under **Global Settings**.
- **What is tested:** umbrelOS 2.1.1 in a virtual machine on an Intel/AMD computer: installing, updating, restarting, finding five real miners and showing their readings. Tuning was tested with a made-up miner in the same image. A Raspberry Pi with Umbrel and tuning real miners from Umbrel are not tested.

### Good to know on Linux and macOS

- **Update:** the program doesn't tell you about new versions here. Look at the [releases](https://github.com/gigabitfx/MinerAutoTune/releases/latest) now and then. To update, close the program, run the commands from step 2 again, and start it. Your settings and logs stay.
- **Uninstall:** delete the `MinerAutoTune` folder, which also holds your settings and logs. If you set up the start at sign-in, also delete `~/.config/autostart/miner-autotune.desktop` on Linux, or the entry under Login Items on a Mac.
- **Only open it once:** nothing stops a second copy here, and two would undo each other's changes.
- **Theme:** **System Default** only follows Windows. Choose **Light** or **Dark** on the **Display** page.
- **Colors in the table** need Tkinter 9. Fedora and current Python for the Mac have it. Ubuntu up to 26.04, Debian 13 and Arch have 8.6, which shows the table without them.
- **What is tested:** the steps above ran on Ubuntu 22.04, 24.04 and 26.04 and on macOS 15. On Ubuntu 26.04, that included real miners (finding them, adding them and showing their readings) and the start at sign-in. The other systems only had made-up miners. On Debian 13, Fedora and Arch, only the installation and the start were tried. Tuning real miners from Linux or macOS, a Raspberry Pi, and the start at sign-in on a Mac haven't been tested.

## First setup

These steps are for the desktop window. The [web version](#web-version) has its own buttons for them.

1. Choose **Settings**. On the **Miners** page, use **Scan Network** to search for miners, or **Add Miner** to enter an address. **Local** scans your home network, and **Custom** a range you enter. A bar beside the buttons shows how far a scan is. After a scan, a list shows the type of each new miner. Untick the ones you don't want, give the others a nickname, and choose **Add**. A miner that is off can only be added with Add Miner. It is recognized once it answers.
2. Check the limits of each miner. They are filled in with careful [starting values](#starting-values). If a box is still blank because the program doesn't know the model, fill it in yourself. The table **Suggested ranges by miner type** below the miners shows a range, or a single number for the highest value. Clock, voltage and power are the outer limits of the miners themselves and of public tools, so don't use them as a starting point. Max Temp, Max VR Temp and Max Err % are the highest that public guides and tools advise. A box turns orange when its value is outside the range.
3. Tick **Enable** for each miner you want to tune, then choose **Save**.
4. Choose **Start**.

Raise the limits once you know your miner stays cool. For Max Watts, leave a margin below what the power supply can deliver.

### Starting values

A new miner gets a value in every box it uses. A Bitaxe or NerdQAxe++ starts with its stock clock and voltage, and its limits are the lowest and highest values its own dashboard offers. These are examples, because another model or firmware can report other values:

| | Gamma 601 and 602 | NerdQAxe++ | NerdQAxe++ Rev 7 | Avalon Nano 3S |
|---|---|---|---|---|
| Min to Max Freq | 400 to 690 MHz | 500 to 600 MHz | 500 to 1000 MHz | 338 to 428 MHz |
| Start Freq | 525 MHz | 600 MHz | 600 MHz | 368 MHz |
| Min to Max Volt | 1000 to 1250 mV | 1120 to 1200 mV | 1120 to 1300 mV | 3496 to 3756 mV |
| Start Volt | 1150 mV | 1150 mV | 1200 mV | 3626 mV |
| Max Temp | 65 °C | 65 °C | 65 °C | 80 °C |
| Max Watts | 22 W | 100 W | 120 W | 75% of its supply's rating, such as 105 W |
| Max VR Temp | 70 °C | 70 °C | 70 °C | Not used, no sensor |
| Max Err % | 3 | 3 | 3 | 4 |
| Poll Sec | 5 | 5 | 5 | 15 |

- **Max Watts:** a Bitaxe that runs on 5 V gets 22 W, because some are sold with a 25 W power supply. With a stronger one, you can raise it.
- **Max Err % and Poll Sec** are copied from the [Tuner page](#tuner-page) when the miner is added, except on the Nano 3S. Clear a box to let that miner follow the Tuner page.
- **Older firmware** may not report its limits. The program then uses the stock values of the model. It knows the Bitaxe Max, Ultra, Hex, Supra, Supra Hex, Gamma and Gamma Turbo, and the NerdAxe, NerdAxe Gamma, NerdQAxe+, NerdQAxe++ and NerdOCTAXE. Of these, only the Gamma 601 and 602 and the NerdQAxe++ are tested. For other models, clock, voltage and power stay blank when they aren't reported.

A new miner stays off until you tick **Enable**. Miners that are already in the list keep their values.

Only run one copy of the program, and don't use another tuner on the same miners. Two tuners would keep undoing each other's changes.

## Main window

**Top bar:** Settings, Start, Stop and Exit. **Exit** and the window's X stop the tuning, wait until every miner's monitor has finished, and then close. The miners keep their last clock and voltage.

**Table:** one row per miner.
- Frequency, voltage, temperatures, watts and errors each have a box with two columns. **Now** is the miner's current value, and **Max** is the limit set for that miner on the Miners page. A dash means there is no limit, or for the Nano 3S, that Max Watts follows its power supply.
- To change a **Max** value, a nickname or an IP address, right-click it and choose **Change …**, then type in the cell. **Enter** saves, and **Escape** or a click elsewhere cancels. A new limit also works while tuning. After a new address, choose Stop, then Start. The Nano 3S has no Max VR Temp, and its other limits can only be changed while its App Tuning is on.
- Hashrates of 1000 GH/s and more are in TH/s, also in the graph and the console: 1.27 TH/s is 1270 GH/s.
- Click a column title to sort. Drag its edge to change the width. The other columns fit their values.
- Click an IP address to open that miner's own page.
- Click a **Goal** to change it. This also works while tuning.
- **Firmware** shows a link when a newer version is available. The program never installs firmware itself.
- Temperatures, watts and efficiency (J/TH) are colored in the **Now** column, from blue (low) to red (close to the highest for that type of miner).
- Frequency and voltage are colored by where they are in the [suggested range](#first-setup): blue at the bottom, red at the top. A NerdQAxe++ can be close to red in normal use, because its range is small.
- Errors are blue at 0% and red at the miner's Max Err %. There is no color if the firmware doesn't report errors.
- Firmware is green when it is up to date and orange when a newer version is available.
- The bold row at the bottom shows how many miners you have and how many are enabled, and adds up the hashrate and watts of the enabled ones. A miner that doesn't answer is left out until it does.

**Right-click a miner** to change the value you clicked (see above) or all its settings (**Edit Miner Settings** opens the Miners page at that miner), refresh or restart it, open its web page, check its firmware, or remove it.

**Graphs** beside the list of adjustments show clock speed, voltage, temperatures, hashrate, power, efficiency or errors for the last hour, day, week or month. Solid lines are Max Hashrate, dotted lines Best Efficiency.

**Console and Errors** list what the program does and what goes wrong. Both are also [saved to a file](#logs-and-tools), so **Clear** only empties the list on the screen.

The window remembers its size and layout when you close it.

## How tuning works

Every miner has one of two goals:

- **Max Hashrate** climbs step by step to the fastest clock that stays within the limits. When heat or power stops it and there are few errors, it lowers the voltage a little to make room for a faster clock.
- **Best Efficiency** looks for the clock with the lowest energy use per terahash (J/TH), then lowers the voltage a little where the chip allows it. It searches again after an hour by default, and waits longer each time nothing changed, up to 8 hours.

After each change, the program waits for the readings to settle and averages several of them before it decides. It compares settings by their good hashes: a Bitaxe includes failed ones in its hashrate, so the program subtracts them.

[How to tune each miner](docs/tuning-research.md) explains the methods, with measurements and sources.

| When this happens | The program |
|---|---|
| Chip temperature, VR temperature or power goes over its limit | Lowers the clock and voltage right away. Once it reaches your minimum values it can't go lower and only warns you. |
| Too many hardware errors, or less hashrate than expected | Treats the setting as unstable, and tries a bit more voltage or a lower clock |
| A clock turned out too hot or unstable (Max Hashrate only) | Avoids it for an hour by default, and longer each time it fails again, up to 8 hours |
| The supply voltage of a 5 V miner drops below 4.9 V | Stops climbing, and lowers the clock below 4.8 V |
| The miner's own fan control aims for a temperature too close to Max Temp (Max Hashrate only) | Warns you once, because the clock then can't go up. It doesn't change the fan target. |
| The hashrate reading is frozen | Restarts the miner, except a Nano 3S |
| A miner doesn't answer | Keeps trying, while the other miners continue as usual. When it is back, the console says how long it was gone and whether it restarted. |
| A miner loses its connection twice within 30 minutes at the same clock (Max Hashrate only) | Goes one step down and avoids that clock for 8 hours, because some clocks disturb a miner's Wi-Fi. It doesn't blame the clock if the miner restarted or another miner was gone at the same time. |

When you start the program again, each miner carries on from its current clock and voltage. If that is above your limits, it is lowered first and judged after about 20 seconds, once the readings come from the new clock. The memory of clocks that failed starts empty.

## Settings

Choose **Settings** in the top bar. **Save** applies all pages at once. **Cancel** discards what you typed. Scan, Add and Remove take effect right away.

### Miners page

| Column | Meaning |
|---|---|
| Miner | The nickname and the IP address. You can change both here. A miner that hasn't told its type also has a box for that. |
| Min, Max and Start Freq | Clock speed in MHz. The start value is only used when the current clock can't be read or is below the minimum. |
| Min, Max and Start Volt | Core voltage in mV |
| Max Temp | Highest chip temperature in °C |
| Max Watts | Highest power use. Blank means no limit, except on the Nano 3S. |
| Max VR Temp | Highest temperature of the voltage regulator in °C. Blank uses the Max Temp value. The Nano 3S doesn't report it. |
| Max Err %, Poll Sec, Goal | This miner's own values. Blank or Default uses the Tuner page. |

**Copy** and **Paste** copy one miner's values to another, but not its nickname, address or type. An Avalon Nano 3S has [three more switches](#avalon-nano-3s) below its row.

### Tuner page

Each setting has a short explanation beside it. These are the ones you're most likely to need:

| Setting | Default | Meaning |
|---|---|---|
| Default Tuning Goal | Max Hashrate | For miners without a goal of their own |
| Monitor Interval | 5 s | How often each miner is checked |
| Temp Tolerance | 2 °C | Stops climbing this far below Max Temp |
| Settle Time After Change | 180 s | Longest wait after a change |
| Min Hashrate vs Expected | 0.95 | Below this share, a miner counts as unstable |
| Max Hardware Error | 3 % | Above this, a miner counts as unstable |
| Power Headroom | 0.97 | Stops climbing at this share of Max Watts |
| Max Undervolt Below Paired | 50 mV | How far the voltage may go below the usual one for a clock. Half of it when the firmware doesn't report errors. |
| Enforce Safe Frequency/Voltage Tiers | On | Uses the usual voltage for each clock: the pairs in `cpu_voltage_scaling_safeguards.csv` for the BM1370 chip, and values based on the stock settings for older chips |
| Start at Logon | Off | Opens the program when you sign in to Windows. Windows only. |
| Auto Start | Off | Starts tuning when the program opens |
| Keep Message Logs | On | Saves the console and every error to a daily file, to find out later what went wrong |
| Days to Keep Logs | 14 | Older daily files are deleted, both messages and miner readings |
| Log Folder | `logs` | Where the logs are kept. Existing logs move along when you change it. |

### Display page

Theme (system, light or dark), and everything about the table's colors:

| Setting | Meaning |
|---|---|
| Color the Values | Turns all of the table's colors on or off |
| Columns to Color | Turns them on or off for each column |
| Values That Turn Red | Per type of miner: chip temperature, VR temperature, watts, J/TH, frequency, voltage and error rate. Blank uses the built-in value shown beside it. |
| Values That Turn Blue | Per type of miner: frequency and voltage. Errors are blue at 0%. |
| Colors | The five colors, for the light and the dark theme. Click one to change it. |
| Numbers below the colors | How far below red each color is |
| Built-in Colors and Values | Puts everything back. Choose **Save** to keep it. |

These only change colors, not the tuning limits.

### Web Server page

Runs the [web page](#web-version) while the program is open, so you can check and control the miners from a browser. Changes take effect when you choose **Save**.

| Setting | Default | Meaning |
|---|---|---|
| Web Server | Off | Runs the web page |
| Open From | This computer only | **Home network** also lets phones and other computers open it |
| Port | 5000 | The last part of the page's address. Change it if another program uses it. |
| Ask for Password | Off | The browser asks for the user name and password |
| User Name | admin | |
| Password | None | Blank keeps the one you have. `config.json` only holds a scrambled form (a hash). |
| Allow Changes | On | Off makes the page view-only: no Start, Stop, restarts or settings |
| Refresh Every | 15 s | How often the page reads the miners |
| Console Lines | 200 | How many console lines the page shows |

The page's address is shown at the bottom. If you choose Home network, Windows may ask whether Python may use the network. Allow it for private networks only.

> **Warning:** without a password, anyone on your network can change your miners' settings. The page uses plain `http`, so the password isn't encrypted on your network. Use one you don't use anywhere else, and never forward the port to the internet.

### Settings file

Everything is saved in `config.json`, which the program creates on first start. A few options are only in that file. Close the program before you edit it. Start at Logon isn't in it: that is a shortcut in the Windows Startup folder.

| Option | Default | Meaning |
|---|---|---|
| `data_log_enabled` | `true` | Write the daily files with the miners' readings |
| `message_log_enabled` | `true` | Write the daily files with the messages. **Keep Message Logs** in the desktop window. |
| `data_log_dir` | `"logs"` | The log folder, for the web version. In the desktop window, use **Log Folder** in Settings instead: it also moves your existing logs. |
| `data_log_retention_days` | `14` | Delete daily files older than this. **Days to Keep Logs** in the desktop window. |
| `data_log_interval` | `30` | Seconds between log lines while a miner holds steady |
| `firmware_check_hours` | `6` | How often to look for new firmware on GitHub. `0` turns it off, and also the daily look for a new version of this program. |

To keep the settings somewhere else, set the environment variable `MINER_CONFIG` to the path of the file.

## Avalon Nano 3S

The Nano 3S must run [Mujina](https://github.com/IxTechCrypto/mujina) firmware. Add it like any other miner, with **Scan Network** or **Add Miner**. The program recognizes it and fills in its [starting values](#starting-values). If the miner can't tell what its power supply is rated for, **Max Watts** stays blank, which also means 75% of the rating.

These worked on one Nano 3S, so check that they suit yours. Nothing is tuned until you tick **Enable** on the Miners page.

These switches are below the miner on the Miners page. All three start switched on:

| Switch | What it does |
|---|---|
| App Tuning | The program sets the clock and voltage. When it's off, the miner's own AutoTune follows the goal you choose. |
| Fan Control | The program also controls the fan, based on the chip and outlet temperatures. It needs App Tuning. When you switch it off, the miner gets your own fan curve back. |
| Automatic Restart | Restarts the miner when its chips stay offline |

The switches take effect while tuning is running, or else at the next Start.

With App Tuning on, **Best Efficiency** lowers the clock a lot for a small saving: on the one tested, 16% less hashrate for 4% less energy per hash. Raise Min Freq to keep more of the hashrate.

These are the outer limits, not recommendations:

- **Clock:** 130 to 550 MHz.
- **Voltage:** 3300 to 3912 mV, except 3600 mV. The firmware rejects exactly 3600 mV, because the chips stop working properly there. Your range may include it, as the starting values do: the program skips it.
- **Max Watts:** 134 W with a power supply rated at 140 W or more, and 80% of the rating with a smaller one. Above 112 W, use a stronger supply than the one the miner came with. A **Power Profile** chosen on the miner's own dashboard lowers the limit to that profile's watts.

One option is only in `config.json`, in the miner's own entry: `psu_fraction`, the share of the power supply's rating to use when Max Watts is blank (default `0.75`).

### Using the miner's own dashboard

Click the miner's IP address to open its dashboard. While **App Tuning** is on, the program sets the clock and voltage, so leave most of the dashboard's tuning alone:

| On the dashboard | With App Tuning on |
|---|---|
| Auto tuner **Profile** | Leave it **Off**. The program switches it off when tuning starts. |
| **Live Tuning** | Not needed. If you apply something there, the program carries on from it. Core Voltage takes 3300 to 3912 mV, except 3600 mV. |
| **Power Target** | Leave it blank. The program switches it off. |
| **Per-Chip MHz Offsets** | Leave them alone. They work against the clock the program sets. |
| **Power Profile** | **Standard** (112 W) for the supply it came with. **Aggressive** (130 W) or **Custom** only with a strong 140 W adapter or a separate DC supply. |
| **Fan Control** | Leave it on **Auto**. You can still save your own fan curve there: the program's Fan Control uses it as its starting point. |

With **App Tuning** off, the dashboard's auto tuner does the work. The program then picks the profile that fits the miner's goal.

The [Mujina guide](https://github.com/IxTechCrypto/mujina/blob/main/docs/nano3s-install-guide.md) explains the dashboard itself.

## Web version

The desktop program can run the web page too: see [Web Server page](#web-server-page). This part is about running the program without a window, for example on a Raspberry Pi or a server:

```bash
.venv/bin/python main.py headless
```

On Windows, use `python main.py headless`. Then open `http://<address of that computer>:5000` in a browser. Press Ctrl+C in the terminal to stop it.

> **Warning:** the web page has no password unless you set one. Anyone who can open it can change your miners' settings. Use it only on a home network you trust, and never forward its port to the internet.

It uses the options of the [Web Server page](#web-server-page), except **Web Server** itself: without a window, the page always runs. If you never saved any, it opens to your home network on port 5000, without a password. To set them, use the desktop window on any computer and copy the `web_server` part of its `config.json`.

The web page has the miner table with its totals, the graphs, the console, and Start and Stop:

- **Scan Network** and **Add Miner** recognize new miners and fill in their starting values. A scan adds every miner it finds, switched off. To change a nickname, right-click the miner and choose **Edit Miner**.
- **AutoTuner Settings** has each miner's limits, its goal, and the three [switches of a Nano 3S](#avalon-nano-3s).
- **Global Settings** has the main options of the [Tuner page](#tuner-page). Tick **Auto Start** to start tuning by itself when the program starts.
- **Graphs** work like in the desktop window. Click a miner's name to hide its line. Without a window, the program reads each miner every 30 seconds for them, also while tuning is off.

The table's colors, the suggested ranges, the Web Server page, Start at Logon and the settings for the logs are only in the desktop window. The page loads its styles from the internet, so the browser needs a connection.

### Start it with Linux

First follow the [steps for Linux](#linux-and-raspberry-pi). Then create `/etc/systemd/system/miner-autotune.service`, with your own user name instead of `pi`:

```ini
[Unit]
Description=Miner AutoTune
Wants=network-online.target
After=network-online.target

[Service]
User=pi
WorkingDirectory=/home/pi/MinerAutoTune
ExecStart=/home/pi/MinerAutoTune/.venv/bin/python main.py headless
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Then turn it on:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now miner-autotune
```

After an update, run `sudo systemctl restart miner-autotune`. To remove the service, run `sudo systemctl disable --now miner-autotune` and delete the file.

## Docker

In the project folder:

```bash
docker compose up -d --build
```

Then open `http://<address of that computer>:5000`. The same warning applies: there is no password unless you set one. The port comes from `docker-compose.yaml`, not from the settings. Open the page with that address, not `localhost`: **Local** under Scan Network uses it to find your home network.

- **Settings** are kept in the `data` folder and logs in `logs`, so they survive an update.
- **After a restart:** tick **Auto Start** under **Global Settings**, so tuning starts again by itself.
- **Time zone:** the first browser that opens the page sets it, and you can change it under **Global Settings**. To set it yourself instead, add `TZ` with a name such as `America/Chicago` under `environment` in `docker-compose.yaml`.
- **Without building it:** the image of each release is `ghcr.io/gigabitfx/miner-autotune`, with the version as its tag, such as `:1.0.3`. It runs on Intel, AMD and 64-bit ARM.
- **What is tested:** the image with a made-up miner on Intel and ARM: finding it, tuning it, and carrying on after a restart.

| To do this | Run |
|---|---|
| See the output | `docker compose logs -f` |
| Stop it | `docker compose down` |

## Logs and tools

The logs are in the `logs` folder, or in the **Log Folder** you chose in Settings:

- `miner_log_<date>.csv` has the raw readings of every miner, with hashrates always in GH/s.
- `messages_<date>.log` has everything the console and the Errors list said, each start of the program, and the details of unexpected errors. Look here first when something went wrong. It contains your miners' addresses and nicknames, so check it before you share it.
- `clock_history.csv` has 10-minute averages for the week and month graphs.

The files with a date are deleted after 14 days, or after the **Days to Keep Logs** you chose.

When you choose another folder, the program copies the logs there and only then deletes the old ones. If that fails, the old folder stays in use. A folder on the PC itself works best: a network drive that is off can make the program slow to open.

Run the tools from the project folder. On Linux and macOS, write `.venv/bin/python` instead of `python`.

| Command | What it does |
|---|---|
| `python tools/analyze_log.py --days 2` | Shows which limits held each miner back, and what it reached at each clock. It only reads the logs. |
| `python tools/collect_stats.py --duration 7200` | Records readings to a separate file for two hours. It never changes a miner. It skips the Nano 3S. |
| `python -m unittest discover tests` | Tries the tuning on made-up miners, in about a minute. `python tests/compare.py OLD-FOLDER` compares it with an older copy of the program. Not in the zip file of a release. |
| `python tools/make_release.py` | Makes the zip file for a release from the last commit. It needs Git and uploads nothing. |
| `python tools/make_screenshot.py` | Makes the picture at the top of this page again, with made-up miners in the layout and theme your program last saved. It needs Windows and `pip install pillow`. |

## Troubleshooting

| Problem | What to do |
|---|---|
| The program doesn't open | Open a terminal in the folder and run `python main.py`, or `.venv/bin/python main.py` on Linux and macOS, to see the error. If something is missing, run `python -m pip install -r requirements.txt`. |
| "No module named 'tkinter'" | Python's window toolkit is missing. Do step 1 for [Linux](#linux-and-raspberry-pi) or [macOS](#macos) again. |
| "externally-managed-environment" | Linux and Homebrew don't let `pip` change their Python. Use the commands with `.venv` from step 2. |
| No miner is found or answers on a Mac | Open **System Settings**, **Privacy & Security**, **Local Network**, and turn on the entries for Terminal and Python. |
| "python" isn't found, or opens the Microsoft Store | Python isn't installed, or the terminal was opened before you installed it. Do step 1 for [Windows](#windows) and open a new terminal. |
| "AutoTuner settings are incomplete" | Fill in the clock, voltage and temperature limits on the Miners page. |
| A miner doesn't climb any further | Check its temperature, VR temperature and power against its limits. The console says why it is holding. |
| Scan Network doesn't find a miner | It must be on the same network and answer in a browser. With a VPN on, **Local** can show the VPN's addresses. Use **Custom** then. A Nano 3S must run Mujina firmware. You can also add a miner by its IP address. |
| The web page doesn't open | The Web Server page in Settings shows its address, or why it can't start. From another device, **Open From** must be Home network, and the firewall must allow Python on private networks. |
| A miner stays offline | Open its web page. If that doesn't load either, disconnect its power for a moment. |

## Donate

![Bitcoin QR](docs/img/btc-qr.png)

`bc1qcu52y8k8ljryuvc69dqtlf5qr7jxje48lsqkhr`

## Credits and license

Based on [bitaxe-temp-monitor](https://github.com/andewkuehne/bitaxe-temp-monitor), started by Hurllz.

- **Birdman332** (Reddit): GUI management features
- **AndrewKuehne** (GitHub): web interface and Docker support
- **Dean Collier**, <b>~ Kent ~</b>, **mrv777** and **0x00-debug**: other contributors to the original project

Good tools for testing a single miner: [Bitaxe-Hashrate-Benchmark](https://github.com/WhiteyCookie/Bitaxe-Hashrate-Benchmark) by WhiteyCookie, and [its fork](https://github.com/mrv777/bitaxe-hashrate-benchmark) by mrv777.

Released under the [MIT License](LICENSE).
