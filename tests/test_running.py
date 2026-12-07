# The monitor as a station runs it: the dashboard, the supervisor, and an
# update from a stand-in for GitHub, end to end. Each test runs its own copy
# in a temporary folder on a free port; no Bluetooth is used.

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

from helpers import (FakeGitHub, free_port, get_state, install_copy, output_of, post,
                     release_zip, start, stop, wait_for)

import updater


class Running(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.port = free_port()
        self.station = install_copy(self.work / "station", self.port)
        self.version = updater.version_in(self.station)
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self.procs:
            stop(p)
        self.tmp.cleanup()

    def run_station(self, *args: str, env: dict | None = None) -> subprocess.Popen:
        proc = start([sys.executable, str(self.station / "station_monitor.py"), *args],
                     self.station, env)
        self.procs.append(proc)
        return proc

    def up(self, what="the dashboard", timeout=60) -> dict:
        try:
            return wait_for(lambda: get_state(self.port), timeout, what)
        except AssertionError:
            print(output_of(self.station))
            raise

    def test_demo_serves_the_dashboard_and_its_data(self):
        self.run_station("demo")
        # The demo's AC charger is on a timer, as the station's is: silent by day.
        want = {"solar", "battery", "inverter"}
        state = wait_for(lambda: (s := get_state(self.port))
                         and want <= {d["role"] for d in s["devices"].values()} and s,
                         60, "the demo's devices")
        self.assertEqual(state["version"], self.version)
        self.assertFalse(state["update"]["can_install"])
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/") as r:
            self.assertIn(b"update", r.read())
        for path in ("/api/history?hours=24", "/api/daily?days=14"):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as r:
                self.assertEqual(r.status, 200)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/update/install",
                                     data=b"", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 403)  # no header: not from the dashboard

    def test_a_port_held_by_another_program_does_not_stop_the_monitor(self):
        holder = socket.socket()
        holder.bind(("127.0.0.1", self.port))
        holder.listen()
        try:
            proc = self.run_station("run")
            wait_for(lambda: "in use by another program" in output_of(self.station), 60,
                     "the port message")
            self.assertIsNone(proc.poll(), output_of(self.station))
        finally:
            holder.close()
        wait_for(lambda: get_state(self.port), 90, "the dashboard once the port is free")

    def test_a_second_copy_stops(self):
        self.run_station()
        self.up()
        second = self.run_station("run")
        self.assertEqual(second.wait(timeout=60), updater.EXIT_ALREADY_RUNNING)

    def test_update_from_the_dashboard_and_rollback_of_a_broken_release(self):
        github = FakeGitHub(self.work / "github")
        self.addCleanup(github.close)
        config = (self.station / "config.json").read_bytes()
        self.run_station(env={updater.RELEASES_URL_ENV: github.url})
        state = self.up()
        self.assertTrue(state["update"]["can_install"])

        # A good release installs and comes back up.
        github.publish(release_zip(self.work, "9.0.0"), "9.0.0")
        status, body = post(self.port, "/api/update/check")
        self.assertEqual((status, body["latest"], body["available"]), (200, "9.0.0", True))
        status, body = post(self.port, "/api/update/install")
        self.assertEqual(status, 202, body)
        try:
            state = wait_for(lambda: (s := get_state(self.port)) and s["version"] == "9.0.0" and s,
                             120, "version 9.0.0")
        except AssertionError:
            print(output_of(self.station))
            raise
        self.assertTrue(state["update"]["last"]["ok"])
        self.assertEqual(updater.version_in(self.station), "9.0.0")
        self.assertEqual((self.station / "config.json").read_bytes(), config)

        # A release that stops at once is rolled back to 9.0.0.
        github.publish(release_zip(self.work, "9.1.0", "raise SystemExit(4)"), "9.1.0")
        post(self.port, "/api/update/check")
        status, body = post(self.port, "/api/update/install")
        self.assertEqual(status, 202, body)
        try:
            state = wait_for(lambda: (s := get_state(self.port)) and s["update"]["last"]
                             and s["update"]["last"]["to"] == "9.1.0" and s, 180,
                             "the rollback from 9.1.0")
        except AssertionError:
            print(output_of(self.station))
            raise
        self.assertEqual(state["version"], "9.0.0")
        self.assertFalse(state["update"]["last"]["ok"])
        self.assertIn("put back", state["update"]["last"]["message"])
        self.assertEqual(updater.version_in(self.station), "9.0.0")

    def test_update_bat_when_the_monitor_is_not_running(self):
        github = FakeGitHub(self.work / "github")
        self.addCleanup(github.close)
        github.publish(release_zip(self.work, "9.0.0"), "9.0.0")
        done = subprocess.run(
            [sys.executable, str(self.station / "station_monitor.py"), "update", "--yes"],
            cwd=self.station, capture_output=True, text=True, timeout=300,
            env={**__import__("os").environ, updater.RELEASES_URL_ENV: github.url})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Updated to 9.0.0", done.stdout)
        self.assertEqual(updater.version_in(self.station), "9.0.0")

    def test_update_bat_asks_the_running_monitor(self):
        github = FakeGitHub(self.work / "github")
        self.addCleanup(github.close)
        env = {updater.RELEASES_URL_ENV: github.url}
        self.run_station(env=env)
        self.up()
        github.publish(release_zip(self.work, "9.0.0"), "9.0.0")
        done = subprocess.run(
            [sys.executable, str(self.station / "station_monitor.py"), "update", "--yes"],
            cwd=self.station, capture_output=True, text=True, timeout=300,
            env={**__import__("os").environ, **env})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr + output_of(self.station))
        self.assertEqual(get_state(self.port)["version"], "9.0.0")


if __name__ == "__main__":
    unittest.main()
