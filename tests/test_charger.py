from __future__ import annotations

import copy
import tempfile
import time
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts the program on the path)

import station_monitor as sm


class ChargerEvents(unittest.TestCase):
    def test_off_and_on_again(self):
        samples = [(0, 12.0), (60, 11.5), (120, None), (180, None), (240, 9.0)]
        self.assertEqual(sm.charger_events(samples), [
            {"ts": 60, "on": False},  # the last sample that had it
            {"ts": 240, "on": True},  # the first one that has it again
        ])

    def test_a_charger_at_zero_amps_is_still_connected(self):
        self.assertEqual(sm.charger_events([(0, 2.0), (60, 0.0), (120, 0.0)]), [])

    def test_nothing_is_said_across_a_gap_in_the_history(self):
        # The monitor was off from 60 to 3600: no telling when the charger went.
        samples = [(0, 5.0), (60, 5.0), (3600, None), (3660, None), (3720, 4.0)]
        self.assertEqual(sm.charger_events(samples), [{"ts": 3720, "on": True}])

    def test_the_history_carries_the_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sm.History(Path(tmp) / "h.db")
            now = int(time.time())
            cols = len(sm.COLUMNS)
            rows = []
            for i in range(10):
                ts = now - 600 + i * 60
                ac = None if 3 <= i <= 6 else 4.0
                row = [ts] + [None] * (cols - 1)
                row[sm.COLUMNS.index("ac_a")] = ac
                rows.append(tuple(row))
            db.insert_many(rows)
            got = db.query(1)["charger"]
            db.conn.close()
        self.assertEqual(got, [{"ts": now - 600 + 120, "on": False},
                               {"ts": now - 600 + 420, "on": True}])

    def test_the_demo_history_marks_the_timer(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sm.History(Path(tmp) / "h.db")
            sm.seed_demo_history(db)
            events = db.query(7 * 24)["charger"]
            db.conn.close()
        self.assertGreaterEqual(len(events), 10)  # twice a day for a week
        self.assertEqual({e["on"] for e in events}, {False, True})


class ChargerAlarm(unittest.TestCase):
    def silent_charger(self) -> sm.State:
        state = sm.State()
        state.update("ac", "ac_charger", "Blue Smart IP22", {"output_current1": 5.0})
        state.devices["ac"].updated = time.time() - 3600
        return state

    def test_a_silent_charger_raises_no_alarm(self):
        cfg = copy.deepcopy(sm.DEFAULT_CONFIG)
        self.assertEqual(sm.evaluate_alerts(cfg, self.silent_charger()), {})

    def test_unless_asked_for(self):
        cfg = copy.deepcopy(sm.DEFAULT_CONFIG)
        cfg["alerts"]["charger_silent_alert"] = True
        self.assertIn("stale_ac", sm.evaluate_alerts(cfg, self.silent_charger()))

    def test_other_devices_still_raise_it(self):
        state = sm.State()
        state.update("solar", "solar", "SmartSolar", {"solar_power": 0})
        state.devices["solar"].updated = time.time() - 3600
        cfg = copy.deepcopy(sm.DEFAULT_CONFIG)
        self.assertIn("stale_solar", sm.evaluate_alerts(cfg, state))



class SolarYield(unittest.TestCase):
    def test_victron_ble_gives_wh_and_the_monitor_keeps_kwh(self):
        self.assertEqual(sm.victron_values({"yield_today": 450, "solar_power": 120}),
                         {"yield_today": 0.45, "solar_power": 120})
        self.assertEqual(sm.victron_values({"yield_today": None}), {"yield_today": None})

    def test_a_history_kept_in_wh_is_converted_once(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "station_history.db"
            old = sqlite3.connect(path)  # as 1.2.0 left it: Wh, user_version 0
            old.execute("CREATE TABLE samples (" + ", ".join(
                f"{c} {'INTEGER PRIMARY KEY' if c == 'ts' else 'REAL'}" for c in sm.COLUMNS) + ")")
            row = [None] * len(sm.COLUMNS)
            for ts, wh in ((1, 450.0), (2, None)):
                row[0], row[sm.COLUMNS.index("solar_yield_kwh")] = ts, wh
                old.execute(f"INSERT INTO samples VALUES ({','.join('?' * len(row))})", row)
            old.commit()
            old.close()
            for _ in range(2):  # the second opening changes nothing
                db = sm.History(path)
                got = [r[0] for r in db.conn.execute(
                    "SELECT solar_yield_kwh FROM samples ORDER BY ts")]
                db.conn.close()
                self.assertEqual(got, [0.45, None])


if __name__ == "__main__":
    unittest.main()
