# Changes

## 1.1.0 (2026-12-07)

- The dashboard moved from port 8080 to 8642, since Graywolf APRS uses 8080. A config.json that still says 8080 is changed once, when the monitor first starts; the old file is kept as `config.json.v1`. A port chosen later stays as it is.
- Updates from GitHub. The dashboard checks every 6 hours and shows **Update now** when a new version is out; `update.bat` does the same on the station PC. config.json, the history and the log stay. If a new version stops within 90 seconds of starting, the earlier one is put back.
- The monitor starts again by itself if it stops on an error: after 10 s, then after longer waits up to 5 minutes.
- If another program holds the dashboard's port, the monitor keeps watching the battery, alerting and guarding the shutdown, and tries the port again every minute. It used to stop.
- `add_to_startup.bat` sets the startup task to run with no time limit and on battery power. Left to Task Scheduler's defaults, a task stops after 72 hours. Run it once after updating from 1.0.0.
- Windows releases on GitHub: `StationMonitor-<version>.zip`.

## 1.0.0

KK4ODA's first version: Victron Instant Readout and the LiTime BMS over Bluetooth, the dashboard, a 400-day history, ntfy alerts and the low-battery shutdown.
