from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from helpers import ROOT, FakeGitHub, install_copy, release_zip

import build_release
import updater


class Versions(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(updater.parse_version("v1.2.10"), (1, 2, 10))
        self.assertEqual(updater.parse_version("1.2.0-beta.3"), (1, 2, 0))

    def test_newer(self):
        self.assertTrue(updater.is_newer("1.10.0", "1.9.9"))
        self.assertFalse(updater.is_newer("1.1.0", "1.1.0"))
        self.assertFalse(updater.is_newer("1.0.9", "1.1.0"))
        self.assertFalse(updater.is_newer("not-a-version", "1.0.0"))

    def test_version_in_the_program(self):
        self.assertRegex(updater.version_in(ROOT), r"^\d+\.\d+\.\d+$")


class Build(unittest.TestCase):
    def test_zip_holds_what_is_shipped_and_no_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = build_release.build(ROOT, Path(tmp))
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
                self.assertEqual(names, set(build_release.SHIPPED))
                self.assertNotIn("config.json", names)
                bat = z.read("run_monitor.bat")
                self.assertIn(b"\r\n", bat)
                self.assertNotIn(b"\n", bat.replace(b"\r\n", b""))

    def test_notes_come_from_the_changelog(self):
        version = build_release.version_of(ROOT)
        notes = build_release.notes_of(ROOT, version)
        section = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split(f"## {version}")[1]
        first = section.split("\n- ", 1)[1].split("\n")[0]
        self.assertTrue(notes.startswith("- " + first))
        self.assertIn("**Updating:**", notes)


class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.github = FakeGitHub(self.work / "github")

    def tearDown(self):
        self.github.close()
        self.tmp.cleanup()

    def test_latest_release_and_download(self):
        zip_path = release_zip(self.work, "9.0.0")
        self.github.publish(zip_path, "9.0.0")
        rel = updater.latest_release(self.github.url)
        self.assertEqual(rel.version, "9.0.0")
        got = updater.download(rel, self.work / "dl")
        self.assertEqual(got.read_bytes(), zip_path.read_bytes())

    def test_no_release_yet(self):
        self.assertIsNone(updater.latest_release(self.github.url))  # 404

    def test_a_download_that_does_not_match_is_refused(self):
        zip_path = release_zip(self.work, "9.0.0")
        self.github.publish(zip_path, "9.0.0", digest="sha256:" + "0" * 64)
        rel = updater.latest_release(self.github.url)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            updater.download(rel, self.work / "dl")
        self.assertFalse((self.work / "dl" / zip_path.name).exists())


class StageApplyRestore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.target = install_copy(self.work / "station", 8642)
        self.config = (self.target / "config.json").read_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    def _zip(self, entries: dict[str, bytes]) -> Path:
        path = self.work / "custom.zip"
        with zipfile.ZipFile(path, "w") as z:
            for name, data in entries.items():
                z.writestr(name, data)
        return path

    def test_stage_refuses_a_path_outside_the_folder(self):
        path = self._zip({"../evil.py": b"x"})
        with self.assertRaisesRegex(ValueError, "unsafe"):
            updater.stage(path, self.target)

    def test_stage_drops_config_and_reads_a_top_folder(self):
        inner = {f"StationMonitor/{n}": (ROOT / n).read_bytes() for n in build_release.SHIPPED}
        inner["StationMonitor/config.json"] = b"{}"
        version = updater.stage(self._zip(inner), self.target)
        staged = self.target / "_update" / "staged"
        self.assertEqual(version, updater.version_in(ROOT))
        self.assertTrue((staged / "station_monitor.py").exists())
        self.assertFalse((staged / "config.json").exists())

    def test_stage_checks_the_version_against_the_release(self):
        with self.assertRaisesRegex(ValueError, "says"):
            updater.stage(release_zip(self.work, "9.0.0"), self.target, expected="9.0.1")

    def test_apply_replaces_program_files_and_keeps_settings(self):
        updater.stage(release_zip(self.work, "9.0.0"), self.target, "9.0.0")
        with mock.patch.object(updater, "install_packages") as pip:
            result = updater.apply(self.target)
        pip.assert_not_called()  # requirements.txt did not change
        self.assertTrue(result["ok"], result)
        self.assertEqual(updater.version_in(self.target), "9.0.0")
        self.assertEqual((self.target / "config.json").read_bytes(), self.config)
        self.assertEqual(updater.read_result(self.target)["to"], "9.0.0")
        self.assertFalse((self.target / "_update" / "staged").exists())

        self.assertEqual(updater.restore(self.target), updater.version_in(ROOT))
        self.assertEqual(updater.version_in(self.target), updater.version_in(ROOT))

    def test_new_packages_are_installed_and_a_failure_puts_back_the_old_files(self):
        source = install_copy(self.work / "src", 1, "9.0.0")
        (source / "config.json").unlink()
        with (source / "requirements.txt").open("a") as f:
            f.write("some-new-package>=1\n")
        (source / "new_file.txt").write_text("new")
        build_release.SHIPPED.append("new_file.txt")
        try:
            path = build_release.build(source, self.work / "dist")
        finally:
            build_release.SHIPPED.remove("new_file.txt")
        updater.stage(path, self.target, "9.0.0")
        with mock.patch.object(updater, "install_packages",
                               return_value=(False, "pip failed")) as pip:
            result = updater.apply(self.target)
        pip.assert_called_once()
        self.assertFalse(result["ok"])
        self.assertIn("was put back", result["message"])
        self.assertEqual(updater.version_in(self.target), updater.version_in(ROOT))
        self.assertFalse((self.target / "new_file.txt").exists())
        self.assertNotIn("some-new-package", (self.target / "requirements.txt").read_text())

    def test_dismissed_result_is_no_longer_read(self):
        updater._write_result(self.target, {"ok": True, "at": 0})
        updater.dismiss_result(self.target)
        self.assertIsNone(updater.read_result(self.target))
        self.assertTrue(json.loads((self.target / "_update" / "result.seen.json").read_text()))


if __name__ == "__main__":
    unittest.main()
