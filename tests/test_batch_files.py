# The batch files as a release ships them (CRLF). cmd.exe reads a batch file
# line by line from where it left off, so a file an update replaces while it
# runs goes on at the same byte of the new file.

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from helpers import ROOT

import build_release


class BatchFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        with zipfile.ZipFile(build_release.build(ROOT, Path(tmp.name))) as z:
            cls.files = {n: z.read(n) for n in z.namelist() if n.endswith(".bat")}

    def test_crlf(self):
        for name, data in self.files.items():
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""), name)

    def test_update_bat_1_1_0_reads_on_into_a_stop(self):
        # update.bat 1.1.0 is 306 bytes; its update runs from the line that
        # ends at byte 299. After installing this one, cmd reads on there.
        data = self.files["update.bat"]
        self.assertTrue(data[299:].startswith(b"pause & exit /b\r\n"), data[280:330])

    def test_no_file_is_read_again_after_its_long_command(self):
        # Each command that may outlast an update ends its own line with
        # "& pause & exit /b", so cmd never reads on in a replaced file.
        for name in ("run_monitor.bat", "run_demo.bat", "discover.bat"):
            runs = [line for line in self.files[name].decode().splitlines()
                    if line.startswith("if exist ") and " (" in line]
            self.assertEqual(len(runs), 2, name)  # the exe, else Python
            for line in runs:
                self.assertTrue(line.endswith("& pause & exit /b)"), f"{name}: {line}")


if __name__ == "__main__":
    unittest.main()
