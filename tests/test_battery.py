from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts the program on the path)

import station_monitor as sm

try:
    from litime_ble.client import parse_payload
except ImportError:  # the library is not installed here
    parse_payload = None

# A LiTime/Redodo BMS reply recorded by aiobmsble (Apache-2.0, its
# tests/bms/test_redodo_bms.py): 26.556 V, -1.435 A, 68.89 of 105 Ah, and the
# BMS's own SOC, 65%, at byte 90.
FRAME = bytes.fromhex(
    "000065019355aa0046660000bc670000f50cf70cfc0cfb0cf80cf20cfa0cf50c"
    "0000000000000000000000000000000065faffff17001600feff00000000e91a"
    "0429000000000000000000000000000000000000000000000000410064000000"
    "030000005f010000a2"
)


def frame(remaining_ah: float, capacity_ah: float, soc: int) -> bytes:
    b = bytearray(FRAME)
    b[62:64] = int(round(remaining_ah * 100)).to_bytes(2, "little")
    b[64:66] = int(round(capacity_ah * 100)).to_bytes(2, "little")
    b[90:92] = soc.to_bytes(2, "little")
    return bytes(b)


@unittest.skipIf(parse_payload is None, "litime-ble is not installed")
class StateOfCharge(unittest.TestCase):
    def test_the_recorded_reply(self):
        v = sm.battery_values(parse_payload(FRAME))
        self.assertEqual(v["soc_bms"], 65)
        self.assertEqual(v["soc_percent"], 65.0)
        self.assertAlmostEqual(v["soc_from_ah"], 65.6, places=1)
        self.assertEqual(v["charge_state"], "discharging")

    def test_remaining_above_the_rating_no_longer_pins_soc_at_100(self):
        v = sm.battery_values(parse_payload(frame(331.0, 320.0, 97)))
        self.assertEqual(v["soc_from_ah"], 100.0)  # litime-ble's figure, capped
        self.assertEqual(v["soc_percent"], 97.0)

    def test_byte_90_far_from_remaining_over_capacity_is_not_trusted(self):
        v = sm.battery_values(parse_payload(frame(192.0, 320.0, 0)))
        self.assertEqual(v["soc_percent"], 60.0)

    def test_a_short_reply_keeps_remaining_over_capacity(self):
        v = sm.battery_values(parse_payload(frame(160.0, 320.0, 50)[:80]))
        self.assertEqual(v["soc_percent"], 50.0)
        self.assertNotIn("soc_bms", v)



def reading(remaining: float, amps: float, capacity: float = 320.0) -> dict:
    return {"remaining_ah": remaining, "capacity_ah": capacity, "current_a": amps,
            "soc_percent": round(min(remaining, capacity) / capacity * 100, 1),
            "voltage_v": 13.2}


class ChargeCount(unittest.TestCase):
    def run_for(self, count, minutes, remaining, amps, start=0.0, every=10):
        t, v = start, None
        for _ in range(int(minutes * 60 / every)):
            v = count.update(reading(remaining, amps), now=t)
            t += every
        return v, t

    def test_a_bms_that_counts_is_shown_as_it_is(self):
        count = sm.ChargeCount()
        t = 0.0
        for i in range(120):  # 6 A out for 20 min, the BMS counting down
            v = count.update(reading(320 - i * 6 * 10 / 3600, -6), now=t)
            t += 10
        self.assertEqual(v["soc_source"], "bms")
        self.assertAlmostEqual(v["remaining_ah"], 320 - 119 / 60, places=2)

    def test_a_bms_stuck_at_full_is_counted_for(self):
        count = sm.ChargeCount()
        v, t = self.run_for(count, 9, 320, -6)  # 0.9 Ah out: not yet
        self.assertEqual(v["soc_source"], "bms")
        self.assertEqual(v["remaining_ah"], 320)
        v, t = self.run_for(count, 51, 320, -6, start=t)  # an hour at 6 A
        self.assertEqual(v["soc_source"], "counted")
        self.assertAlmostEqual(v["remaining_ah"], 314.0, delta=0.05)
        self.assertAlmostEqual(v["soc_percent"], 98.1, delta=0.05)
        self.assertEqual(v["remaining_bms_ah"], 320)
        # The BMS's figure moves again: it is shown, and the count follows it.
        v = count.update(reading(310.0, -6), now=t)
        self.assertEqual((v["soc_source"], v["remaining_ah"]), ("bms", 310.0))

    def test_nothing_is_counted_across_a_gap(self):
        count = sm.ChargeCount()
        v, t = self.run_for(count, 30, 320, -6)
        before = v["remaining_ah"]
        v = count.update(reading(320, -6), now=t + 3600)  # an hour with no readings
        self.assertEqual(v["remaining_ah"], before)

    def test_charging_stops_at_the_capacity(self):
        count = sm.ChargeCount()
        v, t = self.run_for(count, 60, 320, -6)
        v, t = self.run_for(count, 120, 320, 10, start=t)  # 20 Ah back in
        self.assertEqual(v["remaining_ah"], 320.0)
        self.assertEqual(v["soc_percent"], 100.0)

    def test_a_bms_reading_over_its_rating_is_counted_down_from_there(self):
        count = sm.ChargeCount()
        v, t = self.run_for(count, 9, 331, -6)  # 0.9 Ah out: the BMS's 331 still stands
        self.assertEqual(v["soc_source"], "bms")
        v, t = self.run_for(count, 111, 331, -6, start=t)  # 12 Ah out in all
        self.assertEqual(v["soc_source"], "counted")
        self.assertAlmostEqual(v["remaining_ah"], 319.0, delta=0.1)
        self.assertLess(v["soc_percent"], 100)

    def test_a_restart_goes_on_from_the_saved_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "battery_count.json"
            count = sm.ChargeCount(path)
            now = time.time()
            for i in range(360):  # an hour at 6 A, readings every 10 s up to now
                v = count.update(reading(320, -6), now=now - 3600 + i * 10)
            again = sm.ChargeCount(path)
            v2 = again.update(reading(320, -6), now=now + 5)
        self.assertEqual(v2["soc_source"], "counted")
        self.assertAlmostEqual(v2["remaining_ah"], v["remaining_ah"], delta=0.2)


if __name__ == "__main__":
    unittest.main()
