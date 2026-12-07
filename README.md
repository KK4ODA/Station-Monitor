# KK4ODA Station Power Monitor

A small Windows 11 program that reads the station's power system over Bluetooth and shows it on a live web dashboard at http://localhost:8642.

| Device | How it is read |
| --- | --- |
| Victron SmartSolar MPPT 100/30 | Victron Instant Readout (encrypted Bluetooth broadcasts) |
| Victron Blue Smart IP22 12/15 | Victron Instant Readout |
| Victron inverter | Instant Readout if it has Bluetooth, otherwise a VE.Direct to USB cable |
| LiTime 12V 320Ah Mini | Bluetooth connection to the battery's BMS |

It also keeps a 400-day history, sends optional phone alerts, and shuts the PC down cleanly when the battery reaches 15%. It updates itself from this repository's releases with one click. It is a Windows program, `StationMonitor.exe`; Python is not needed.

## 1. Install (once, about 5 minutes)

1. Download the newest `StationMonitor-<version>.zip` from [Releases](https://github.com/KK4ODA/Station-Monitor/releases/latest).
2. Right-click the zip, choose **Properties**, tick **Unblock** at the bottom, and click **OK**. Without this, Windows asks about every file you open from it.
3. Unzip it somewhere permanent, for example `C:\StationMonitor`. Keep the whole folder together: `StationMonitor.exe` needs the `_internal` folder beside it.
4. Optional: double-click `run_demo.bat` to see the dashboard with simulated data. Close the window when done.

If Windows shows "Windows protected your PC" when a program starts, click **More info**, then **Run anyway**. The program is not signed with a paid certificate, so Windows does not know it yet. `add_to_startup.bat` removes the download mark from every file in the folder.

## 2. Turn on Instant Readout and copy the keys

For each Victron device, in VictronConnect on your phone:

1. Open the device, tap the gear icon, then Product info.
2. Turn on "Instant readout via Bluetooth".
3. Tap Show next to "Instant readout details" and copy the encryption key (32 characters).

If the IP22 has no Instant Readout switch, update its firmware in VictronConnect first. If it still has none, its card on the dashboard will stay empty, and the "Station load" figure will count its charging current as zero.

For the LiTime battery, turn off the Bluetooth password in the LiTime app if one is set. Users report that the password blocks third-party readers.

## 3. Find the addresses and fill in config.json

1. Close VictronConnect and the LiTime app on every phone nearby. While an app is connected, the devices stop broadcasting or refuse a second connection.
2. Double-click `discover.bat`. After 20 seconds it lists each Victron device and any possible LiTime battery with its address.
3. Open `config.json` in Notepad and replace the placeholder addresses and keys. Delete the inverter line if it does not appear in the scan.

If the inverter has no Bluetooth but has a VE.Direct port: plug in a Victron VE.Direct to USB cable, find its COM port in Device Manager under "Ports (COM & LPT)", and set `"vedirect_inverter": { "enabled": true, "com_port": "COM5" }` with your port number.

## 4. Test, then run it at every login

1. Double-click `run_monitor.bat`. The dashboard opens in your browser, and the window shows the log. Check that all four cards fill in within about 30 seconds. (Double-clicking `StationMonitor.exe` does the same without the log window.)
2. Close the window, then double-click `add_to_startup.bat`. The monitor starts now, hidden, and again every time you log in. If it stops on an error, it starts again by itself.
3. For a power outage, the PC must come back on its own: enable "Restore on AC power loss" (or similar) in the mini PC's BIOS, and set Windows to sign in automatically.

From a phone or another computer on your home network, open `http://<mini PC name or IP>:8642`. Windows asks once whether to allow network access; choose Private networks.

## 5. Updates

The dashboard checks this repository for a new version every 6 hours. When one is out, a blue bar says so, with **What's new** and **Update now**. **Update now** downloads the release, checks it, and restarts the monitor on the new version; the page reloads by itself after about a minute. `update.bat` on the station PC does the same and shows each step.

An update replaces the program files only. `config.json`, the history and the logs stay. The files it replaced are kept in `_update\previous`. The new version's installer starts the monitor and watches it: if it is not running steadily within two and a half minutes, the earlier version is put back and the dashboard says why. `update.log` records every update.

To stop the automatic check, set `"updates": { "check": false }` in `config.json`. **Check for updates** at the bottom of the dashboard still works.

**Coming from 1.0.0, once.** Version 1.0.0 had no updater, so this first step is by hand:

1. Download `StationMonitor-<version>.zip` from [Releases](https://github.com/KK4ODA/Station-Monitor/releases/latest).
2. Unzip it into the monitor's folder, for example `C:\StationMonitor`, and let it replace the files there. The zip has no `config.json`, so yours stays.
3. Double-click `add_to_startup.bat`. It stops the old monitor, sets up the new startup task and starts the new version. The dashboard is now at port 8642; the monitor changes `config.json` from 8080 to 8642 by itself.

From then on, use **Update now** or `update.bat`.

**Coming from 1.1.0 (with Python), once.** **Update now** installs 1.2.0, which still runs with Python after the update, and the bottom of the dashboard says so. Double-click `add_to_startup.bat` once: it stops the Python monitor, points the startup task at `StationMonitor.exe` and starts it. Then the `.venv` folder can be deleted.

## 6. Alerts and automatic shutdown

**Phone alerts (optional).** Install the free ntfy app, subscribe to a topic name only you know (for example `kk4oda-station-7q2x`), and put the same name in `"ntfy_topic"`. Alerts need internet; during an outage with internet down, they appear on the dashboard only.

| Alert | Default trigger |
| --- | --- |
| Low battery | 30% or less |
| Cold battery | 3 °C or less (the battery stops charging below 0 °C) |
| Cell imbalance | 80 mV spread or more while above 13.6 V |
| Charger error or inverter alarm | Any error code |
| Device silent | No data for 5 minutes |

Each alert repeats at most once an hour while it stays active.

**Automatic shutdown.** The PC shuts down with a 60-second warning when all of these hold for 2 minutes: charge at 15% or less, voltage at 13.1 V or less, and the battery discharging. The voltage check guards against a bad charge reading. The example config ships with `"dry_run": true`, which logs the shutdown without running it. After a week of normal operation, change it to `false`. To cancel a shutdown in progress, run `shutdown /a` in a Command Prompt.

## Files

| File | Purpose |
| --- | --- |
| `StationMonitor.exe` | The monitor, with no window: the startup task runs it, and a double-click opens the dashboard |
| `StationMonitorConsole.exe` | The same program in a console; the batch files run it |
| `_internal\` | Python and the libraries both programs use |
| `station_monitor.py`, `updater.py` | The program's source, for a station that runs it with Python |
| `dashboard.html` | The web page; works offline |
| `config.json` | Your devices, alerts, and shutdown settings; never part of a release |
| `config.json.v1` | Your `config.json` as it was before the move to port 8642 |
| `station_history.db` | History (SQLite); about 50 MB per year |
| `battery_count.json` | The monitor's own count of the battery's charge (see below) |
| `station_monitor.log` | Log, capped at 8 MB |
| `update.log` | Each update, restart and rollback |
| `_update\` | A downloaded release, and the files the last update replaced |
| `update.bat` | Checks for a new version and installs it |
| `add_to_startup.bat`, `add_to_startup.ps1` | Start the monitor at login, with no time limit |

The `config.json` in this repository is KK4ODA's station. Releases do not contain it.

## Troubleshooting

- **A Victron card stays grey:** wrong key, Instant Readout off, or VictronConnect is connected to that device. The log says "Could not decode" for a wrong key.
- **Battery card stays grey:** the LiTime app is connected, the Bluetooth password is on, or the address is wrong. The log shows the retry reason.
- **"The monitor is already running":** the startup task runs it. `run_monitor.bat` then opens the running copy's dashboard; `remove_from_startup.bat` stops it.
- **"Port 8642 is in use by another program":** the monitor keeps watching the battery without its dashboard and tries the port again every minute. Set `listen_port` in `config.json` to a free port and restart it.
- **An update failed:** the dashboard shows the reason, and `update.log` has the details. The earlier version is running again.
- **The battery's SOC or "Remaining" does not fall while the station runs on the battery:** the LiTime BMS keeps the remaining charge as a count of its own, and on some batteries that figure stays at full. When it stays put while 1 Ah has gone in or out, the monitor counts the charge itself from the battery's current, and the card says **(counted)**. The count goes back to the BMS's figure when that moves again, and to full when the charger fills the battery. `station_monitor.log` records the BMS's figures and its whole reply every half hour.
- **The AC charger card says "disconnected since 6:00 AM":** the IP22 broadcasts only while it has mains power, so a timer that cuts the mains silences it. The history charts mark each time it went and came back with a dashed line. This raises no alarm; set `"charger_silent_alert": true` under `alerts` in `config.json` for one.
- **Station load looks wrong:** it is calculated as solar current plus AC charger current minus battery current. It needs the solar charger, the IP22, and the battery all reporting.

## Running it with Python

From a copy of this repository: install Python 3.12 or newer, double-click `install.bat` (it makes `.venv` and installs `requirements.txt`), then use the batch files as above. Each runs `StationMonitorConsole.exe` when it is in the folder and the Python program otherwise. `python tools/build_exe.py` builds the Windows program and its release zip into `dist\`; it needs `requirements-build.txt` as well.

## Making a release

1. Raise `VERSION` in `station_monitor.py`, for example to `1.3.0`.
2. Add a `## 1.3.0` section at the top of `CHANGELOG.md`; it becomes the release notes.
3. Push to `main`. GitHub Actions runs the tests on Windows with Python 3.12, 3.13 and 3.14, builds the Windows program, and tests it: an update from the previous version through the dashboard, through `update.bat` and under a real startup task, a rollback of a broken release, and the update from 1.1.0. Then it publishes `StationMonitor-1.3.0.zip` as release `v1.3.0`. Stations offer it within 6 hours.

A push that leaves `VERSION` unchanged runs the tests and publishes nothing.
