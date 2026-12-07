# The built program, as a station runs it: StationMonitor.exe and an update
# from one build to the next, with a rollback. Runs when STATION_MONITOR_BUILDS
# names a folder holding three zips from tools/build_exe.py: this version, the
# same program as 9.0.0, and 9.1.0 built with --break-run. CI builds them.
#
# STATION_MONITOR_OLD_RELEASE, when set, is the 1.1.0 release's zip: the
# monitor run with Python updates from it to this build.
#
# The startup-task test changes the real "KK4ODA Station Monitor" task, so it
# runs only where STATION_MONITOR_CI is set.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from helpers import FakeGitHub, free_port, get_state, output_of, post, start, wait_for

import updater

BUILDS = os.environ.get("STATION_MONITOR_BUILDS")
OLD_RELEASE = os.environ.get("STATION_MONITOR_OLD_RELEASE")
WINDOWS = os.name == "nt"
GUI = updater.GUI_EXE
CONSOLE = updater.CONSOLE_EXE


def builds() -> dict[str, Path]:
    """{'current': zip, '9.0.0': zip, '9.1.0': zip}"""
    found = {}
    for z in Path(BUILDS).glob("StationMonitor-*.zip"):
        v = z.stem.split("-", 1)[1]
        found[v if v in ("9.0.0", "9.1.0") else "current"] = z
    return found


def unpack(zip_path: Path, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(folder)
    for exe in (GUI, CONSOLE):
        if (folder / exe).exists():
            (folder / exe).chmod(0o755)
    return folder


def configure(folder: Path, port: int, releases_url: str = "") -> None:
    (folder / "config.json").write_text(
        '{"config_version": 2, "listen_host": "127.0.0.1", "listen_port": %d,'
        ' "victron_devices": [], "litime_battery": {"address": ""},'
        ' "updates": {"check": false, "releases_url": "%s"}}' % (port, releases_url),
        encoding="utf-8")


def kill_station(folder: Path) -> None:
    """Every process running a program from folder: an update restarts the
    monitor outside the process the test started."""
    folder = folder.resolve()
    if WINDOWS:
        script = (f"Get-CimInstance Win32_Process | Where-Object {{ ($_.ExecutablePath -and "
                  f"$_.ExecutablePath.StartsWith('{folder}\\', 'OrdinalIgnoreCase')) -or "
                  f"($_.CommandLine -and $_.CommandLine.Contains('{folder}\\station_monitor.py')) }}"
                  f" | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force "
                  f"-ErrorAction SilentlyContinue }}")
        subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True)
        return
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        try:
            exe = os.readlink(proc / "exe")
            cmd = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if exe.startswith(str(folder) + "/") or f"{folder}/station_monitor.py" in cmd:
            try:
                os.kill(int(proc.name), 9)
            except OSError:
                pass


@unittest.skipUnless(BUILDS, "set STATION_MONITOR_BUILDS to test the built program")
class Built(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name).resolve()
        self.zips = builds()
        self.port = free_port()
        self.github = FakeGitHub(self.work / "github")
        self.station = self.work / "station"
        self.procs = []

    def tearDown(self):
        kill_station(self.station)
        for p in self.procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        self.github.close()
        # Windows lets go of a folder a moment after its programs end.
        for _ in range(20):
            try:
                self.tmp.cleanup()
                break
            except OSError:
                time.sleep(0.5)

    def install(self, which: str = "current") -> Path:
        unpack(self.zips[which], self.station)
        configure(self.station, self.port, self.github.url)
        return self.station

    def run_exe(self, exe: str, *args: str) -> subprocess.Popen:
        proc = start([str(self.station / exe), *args], self.station)
        self.procs.append(proc)
        return proc

    def wait_version(self, version: str, timeout: float = 240) -> dict:
        try:
            return wait_for(lambda: (s := get_state(self.port)) and s["version"] == version
                            and s, timeout, f"version {version}")
        except AssertionError:
            print(output_of(self.station))
            raise

    def test_selftest(self):
        self.install()
        done = subprocess.run([str(self.station / CONSOLE), "selftest"], cwd=self.station,
                              capture_output=True, text=True, timeout=120)
        print(done.stdout, done.stderr)
        self.assertEqual(done.returncode, 0)
        self.assertIn(": ok", done.stdout)

    def test_a_new_station_gets_a_config_and_serves_the_dashboard(self):
        self.install()
        (self.station / "config.json").unlink()
        done = subprocess.run([str(self.station / CONSOLE), "url"], cwd=self.station,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "http://localhost:8642")
        self.assertTrue((self.station / "config.json").exists())
        configure(self.station, self.port)
        self.run_exe(CONSOLE, "demo")
        state = wait_for(lambda: get_state(self.port), 60, "the demo's dashboard")
        self.assertEqual(state["update"]["runs"], "exe")
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/") as r:
            self.assertIn(b"Station", r.read())

    def test_update_from_the_dashboard_and_rollback_of_a_broken_release(self):
        self.install()
        current = updater.version_in(self.station)
        config = (self.station / "config.json").read_bytes()
        self.run_exe(GUI, "start")
        state = self.wait_version(current, 60)
        self.assertTrue(state["update"]["can_install"])

        self.github.publish(self.zips["9.0.0"], "9.0.0")
        status, body = post(self.port, "/api/update/check")
        self.assertEqual((status, body["latest"]), (200, "9.0.0"))
        status, body = post(self.port, "/api/update/install")
        self.assertEqual(status, 202, body)
        state = self.wait_version("9.0.0")
        self.assertEqual(updater.version_in(self.station), "9.0.0")
        self.assertEqual((self.station / "config.json").read_bytes(), config)
        # The installer watches the new version for half a minute before it is done.
        last = wait_for(lambda: (r := updater.read_result(self.station)) and r.get("ok") and
                        "is running" in (self.station / "update.log").read_text() and r,
                        120, "the installer to finish")
        self.assertEqual((last["from"], last["to"]), (current, "9.0.0"))

        self.github.publish(self.zips["9.1.0"], "9.1.0")
        post(self.port, "/api/update/check")
        status, body = post(self.port, "/api/update/install")
        self.assertEqual(status, 202, body)
        try:
            state = wait_for(lambda: (s := get_state(self.port)) and s["update"]["last"]
                             and s["update"]["last"]["to"] == "9.1.0" and s, 400,
                             "the rollback from 9.1.0")
        except AssertionError:
            print(output_of(self.station))
            raise
        self.assertEqual(state["version"], "9.0.0")
        self.assertFalse(state["update"]["last"]["ok"])
        self.assertIn("put back", state["update"]["last"]["message"])
        self.assertEqual(updater.version_in(self.station), "9.0.0")
        print(output_of(self.station))

    def test_a_release_whose_installer_cannot_run_leaves_the_old_version_running(self):
        self.install()
        current = updater.version_in(self.station)
        self.run_exe(GUI, "start")
        self.wait_version(current, 60)
        (self.work / "broken").mkdir()
        broken = self.work / "broken" / self.zips["9.0.0"].name
        with zipfile.ZipFile(self.zips["9.0.0"]) as src, \
                zipfile.ZipFile(broken, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename != CONSOLE:  # no installer in it
                    dst.writestr(item, src.read(item))
        self.github.publish(broken, "9.0.0")
        post(self.port, "/api/update/check")
        status, body = post(self.port, "/api/update/install")
        self.assertEqual(status, 202, body)
        state = wait_for(lambda: (s := get_state(self.port)) and s["update"]["last"] and s,
                         120, "the update's result")
        self.assertEqual(state["version"], current)
        self.assertIn(f"{current} stays", state["update"]["last"]["message"])

    @unittest.skipUnless(WINDOWS, "update.bat is for Windows")
    def test_update_bat_when_the_monitor_is_not_running(self):
        self.install()
        self.github.publish(self.zips["9.0.0"], "9.0.0")
        done = subprocess.run(["cmd", "/c", str(self.station / "update.bat")], cwd=self.station,
                              input="y\n\n\n", capture_output=True, text=True, timeout=300)
        print(done.stdout, done.stderr)
        self.assertEqual(updater.version_in(self.station), "9.0.0", output_of(self.station))
        self.assertIn("updated from", done.stdout)
        self.assertNotIn("is not recognized", done.stdout + done.stderr)

    @unittest.skipUnless(WINDOWS and os.environ.get("STATION_MONITOR_CI"),
                         "changes the real startup task; CI only")
    def test_update_under_the_startup_task(self):
        self.install()
        current = updater.version_in(self.station)
        task = updater.STARTUP_TASK
        ps = (f"$a = New-ScheduledTaskAction -Execute '{self.station / GUI}' -Argument 'start' "
              f"-WorkingDirectory '{self.station}'; "
              f"$p = New-ScheduledTaskPrincipal -UserId \"$env:USERDOMAIN\\$env:USERNAME\" "
              f"-LogonType S4U -RunLevel Limited; "
              f"$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) "
              f"-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew; "
              f"Register-ScheduledTask -TaskName '{task}' -Action $a -Principal $p -Settings $s "
              f"-Force | Out-Null; Start-ScheduledTask -TaskName '{task}'")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
        self.addCleanup(subprocess.run, ["powershell", "-NoProfile", "-Command",
                                         f"Stop-ScheduledTask -TaskName '{task}'; "
                                         f"Unregister-ScheduledTask -TaskName '{task}' "
                                         f"-Confirm:$false"], capture_output=True)
        self.wait_version(current, 90)
        self.github.publish(self.zips["9.0.0"], "9.0.0")
        post(self.port, "/api/update/check")
        status, body = post(self.port, "/api/update/install")
        self.assertEqual(status, 202, body)
        self.wait_version("9.0.0")
        wait_for(lambda: "is running" in (self.station / "update.log").read_text(), 120,
                 "the installer to finish")
        info = subprocess.run(["powershell", "-NoProfile", "-Command",
                               f"(Get-ScheduledTask -TaskName '{task}').State"],
                              capture_output=True, text=True)
        print("task state after the update:", info.stdout.strip())
        print(output_of(self.station))


@unittest.skipUnless(BUILDS and OLD_RELEASE, "set STATION_MONITOR_BUILDS and "
                     "STATION_MONITOR_OLD_RELEASE to test the update from 1.1.0")
class FromPython(unittest.TestCase):
    """A station of 1.1.0, which runs the monitor with Python, updates to the
    built release with its own (1.1.0) code."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name).resolve()
        self.port = free_port()
        self.github = FakeGitHub(self.work / "github")
        self.station = unpack(Path(OLD_RELEASE), self.work / "station")
        configure(self.station, self.port)
        self.new = builds()["current"]
        self.version = self.new.stem.split("-", 1)[1]
        self.github.publish(self.new, self.version)
        self.env = {updater.RELEASES_URL_ENV: self.github.url}

    def tearDown(self):
        kill_station(self.station)
        self.github.close()
        for _ in range(20):
            try:
                self.tmp.cleanup()
                break
            except OSError:
                time.sleep(0.5)

    def test_from_the_dashboard(self):
        proc = start([sys.executable, str(self.station / "station_monitor.py"), "start"],
                     self.station, self.env)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        wait_for(lambda: get_state(self.port), 60, "1.1.0's dashboard")
        post(self.port, "/api/update/check")
        status, body = post(self.port, "/api/update/install")
        self.assertEqual(status, 202, body)
        try:
            state = wait_for(lambda: (s := get_state(self.port)) and s["version"] == self.version
                             and s, 300, f"version {self.version}")
        except AssertionError:
            print(output_of(self.station))
            raise
        # It goes on with Python until add_to_startup.bat is run once.
        self.assertEqual(state["update"]["runs"], "python")
        self.assertTrue(state["update"]["exe_here"])
        self.assertTrue((self.station / GUI).exists())

    @unittest.skipUnless(WINDOWS, "update.bat is for Windows")
    def test_update_bat(self):
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages",
                        str(self.station / ".venv")], check=True)
        done = subprocess.run(["cmd", "/c", str(self.station / "update.bat")], cwd=self.station,
                              input="y\n\n\n", capture_output=True, text=True, timeout=600,
                              env={**os.environ, **self.env})
        print(done.stdout, done.stderr)
        self.assertEqual(updater.version_in(self.station), self.version, output_of(self.station))
        self.assertIn(f"Updated to {self.version}", done.stdout)
        # update.bat 1.1.0 reads on in the new update.bat once it is installed:
        # nothing there may run as a command.
        self.assertNotIn("is not recognized", done.stdout + done.stderr)
        self.assertEqual(done.returncode, 0)
        shutil.rmtree(self.station / ".venv", ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
