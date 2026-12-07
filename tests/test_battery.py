from __future__ import annotations

import unittest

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


if __name__ == "__main__":
    unittest.main()
