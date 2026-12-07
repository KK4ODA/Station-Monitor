# KK4ODA Station Power Monitor

A small Windows 11 program that reads the station's power system over Bluetooth and shows it on a live web dashboard at http://localhost:8080.

| Device | How it is read |
| --- | --- |
| Victron SmartSolar MPPT 100/30 | Victron Instant Readout (encrypted Bluetooth broadcasts) |
| Victron Blue Smart IP22 12/15 | Victron Instant Readout |
| Victron inverter | Instant Readout if it has Bluetooth, otherwise a VE.Direct to USB cable |
| LiTime 12V 320Ah Mini | Bluetooth connection to the battery's BMS |

It also keeps a 400-day history, sends optional phone alerts, and shuts the PC down cleanly when the battery reaches 15%.

## 1. Install (once, about 10 minutes)

1. Install Python 3.12 or newer from python.org. Tick "Add python.exe to PATH".
2. Unzip this folder somewhere permanent, for example `C:\StationMonitor`.
3. Double-click `install.bat`.
4. Optional: double-click `run_demo.bat` to see the dashboard with simulated data. Close the window when done.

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

1. Double-click `run_monitor.bat`. The dashboard opens in your browser, and the window shows the log. Check that all four cards fill in within about 30 seconds.
2. Close the window, then double-click `add_to_startup.bat`. The monitor now starts hidden every time you log in.
3. For a power outage, the PC must come back on its own: enable "Restore on AC power loss" (or similar) in the mini PC's BIOS, and set Windows to sign in automatically.

From a phone or another computer on your home network, open `http://<mini PC name or IP>:8080`. Windows asks once whether to allow network access; choose Private networks.

## 5. Alerts and automatic shutdown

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
| `station_monitor.py` | The monitor |
| `dashboard.html` | The web page; works offline |
| `config.json` | Your devices, alerts, and shutdown settings |
| `station_history.db` | History (SQLite); about 50 MB per year |
| `station_monitor.log` | Log, capped at 8 MB |

## Troubleshooting

- **A Victron card stays grey:** wrong key, Instant Readout off, or VictronConnect is connected to that device. The log says "Could not decode" for a wrong key.
- **Battery card stays grey:** the LiTime app is connected, the Bluetooth password is on, or the address is wrong. The log shows the retry reason.
- **"Port 8080 is in use":** the monitor is already running from the startup task. Use `remove_from_startup.bat` or change `listen_port`.
- **Station load looks wrong:** it is calculated as solar current plus AC charger current minus battery current. It needs the solar charger, the IP22, and the battery all reporting.
