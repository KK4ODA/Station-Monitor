# Changes

## 1.2.1 (2026-12-09)

- The day's solar yield is in kWh, as the dashboard says. The Victron library gives it in Wh, and versions 1.0.0 to 1.2.0 showed that number under a kWh label: "450 kWh" was 450 Wh. The history is converted once, when 1.2.1 first starts, so the daily summary's bars are right for past days too.

## 1.2.0 (2026-12-07)

- A Windows program: `StationMonitor.exe`, with no window, and `StationMonitorConsole.exe`, which the batch files run. Python is no longer needed. A station that runs 1.1.0 with Python updates as usual, then runs `add_to_startup.bat` once to switch to the program.
- Updates of the program: the new version's own installer waits for the monitor to stop, replaces the files, starts the monitor again as it was started (by the startup task, hidden, or in a console), and puts the earlier version back if the new one is not running steadily within two and a half minutes. Files that did not change are left alone.
- The battery's state of charge comes from the LiTime BMS's own figure. The monitor showed remaining/capacity, which stayed at 100% while the remaining charge read above the battery's rating.
- When the BMS's remaining charge stays put while current flows (on KK4ODA's station it stayed at full all day), the monitor counts the charge itself from the battery current, and the card says "(counted)". The log records the BMS's figures and its whole reply every half hour.
- A Bluetooth read of the battery that hangs is given up after 30 seconds and the monitor connects again; the readings had stopped with no error.
- The history charts mark with a dashed line when the AC charger went silent and came back ("Charger disconnected", "Charger connected"): the IP22 broadcasts only while it has mains power. Its card says since when it has been off. A silent charger no longer raises the "no data" alarm, unless `"charger_silent_alert": true` asks for it.
- The demo runs the charger on a 6 PM to 6 AM timer at an 80 W load, as KK4ODA's station does.
- `update.bat` runs from a copy in `%TEMP%`, so an update can replace it while it runs.
- An empty bar under the dashboard's title is gone.

## 1.1.0 (2026-12-07)

- The dashboard moved from port 8080 to 8642, since Graywolf APRS uses 8080. A config.json that still says 8080 is changed once, when the monitor first starts; the old file is kept as `config.json.v1`. A port chosen later stays as it is.
- Updates from GitHub. The dashboard checks every 6 hours and shows **Update now** when a new version is out; `update.bat` does the same on the station PC. config.json, the history and the log stay. If a new version stops within 90 seconds of starting, the earlier one is put back.
- The monitor starts again by itself if it stops on an error: after 10 s, then after longer waits up to 5 minutes.
- If another program holds the dashboard's port, the monitor keeps watching the battery, alerting and guarding the shutdown, and tries the port again every minute. It used to stop.
- `add_to_startup.bat` sets the startup task to run with no time limit and on battery power. Left to Task Scheduler's defaults, a task stops after 72 hours. Run it once after updating from 1.0.0.
- Windows releases on GitHub: `StationMonitor-<version>.zip`.

## 1.0.0

KK4ODA's first version: Victron Instant Readout and the LiTime BMS over Bluetooth, the dashboard, a 400-day history, ntfy alerts and the low-battery shutdown.
