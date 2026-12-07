from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT

import station_monitor as sm

OLD = """{
  "listen_host": "0.0.0.0",
  "listen_port": 8080,

  "victron_devices": [
    { "name": "SmartSolar MPPT 100/30", "address": "AA:BB:CC:DD:EE:01", "key": "00" }
  ],

  "alerts": { "ntfy_topic": "" }
}
"""


class Migration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_port_8080_moves_once_and_the_layout_stays(self):
        self.path.write_text(OLD, encoding="utf-8")
        notes = sm.migrate_config(self.path)
        self.assertIn("dashboard moved from port 8080 to 8642", notes)
        text = self.path.read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual(data["listen_port"], 8642)
        self.assertEqual(data["config_version"], 2)
        self.assertIn('{ "name": "SmartSolar MPPT 100/30", "address"', text)
        self.assertEqual(text.replace('  "config_version": 2,\n', "").replace("8642", "8080"), OLD)
        self.assertEqual((self.path.parent / "config.json.v1").read_text(), OLD)
        self.assertEqual(sm.migrate_config(self.path), [])

    def test_8080_chosen_after_the_move_stays(self):
        self.path.write_text('{"config_version": 2, "listen_port": 8080}', encoding="utf-8")
        self.assertEqual(sm.migrate_config(self.path), [])
        self.assertEqual(json.loads(self.path.read_text())["listen_port"], 8080)

    def test_another_port_stays_and_the_file_is_marked(self):
        self.path.write_text('{"listen_port": 9000}', encoding="utf-8")
        sm.migrate_config(self.path)
        data = json.loads(self.path.read_text())
        self.assertEqual((data["listen_port"], data["config_version"]), (9000, 2))

    def test_a_file_notepad_saved_with_a_bom(self):
        self.path.write_bytes(b"\xef\xbb\xbf" + OLD.encode())
        sm.migrate_config(self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8-sig"))["listen_port"], 8642)

    def test_an_empty_object(self):
        self.path.write_text("{}", encoding="utf-8")
        sm.migrate_config(self.path)
        self.assertEqual(json.loads(self.path.read_text()), {"config_version": 2})

    def test_the_shipped_files_need_no_migration(self):
        for name in ("config.example.json", "config.json"):
            path = ROOT / name
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data["config_version"], sm.CONFIG_VERSION, name)
                self.assertNotEqual(data["listen_port"], sm.OLD_DEFAULT_PORT, name)


if __name__ == "__main__":
    unittest.main()
