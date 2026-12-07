"""
Builds the Windows release with PyInstaller: dist/StationMonitor-<version>.zip
holds StationMonitor.exe, StationMonitorConsole.exe, their _internal folder,
and the files a station reads or runs (dashboard.html, the batch files, ...).
Python is not needed on the station.

The zip also carries station_monitor.py, updater.py and requirements.txt, so a
station that runs the monitor with Python (1.1.0, or one run from a copy of the
repository) installs it as before.

  python tools/build_exe.py                   build it; prints the zip's path
  python tools/build_exe.py --version 9.0.0   the same program under another version (tests)
  python tools/build_exe.py --break-run       a release whose monitor stops as it starts (tests)

Needs the packages in requirements.txt and requirements-build.txt.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import build_release  # noqa: E402

BROKEN = "    raise SystemExit(4)  # a broken release, for the tests\n"


def source_copy(folder: Path, version: str | None, break_run: bool) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in build_release.SHIPPED:
        shutil.copy2(ROOT / name, folder / name)
    path = folder / "station_monitor.py"
    text = path.read_text(encoding="utf-8")
    if version:
        text, n = re.subn(r'^VERSION = "[^"]+"', f'VERSION = "{version}"', text, count=1,
                          flags=re.MULTILINE)
        assert n == 1
    if break_run:
        head = "def run_monitor(mode: str, open_browser: bool) -> int:\n"
        assert head in text
        text = text.replace(head, head + BROKEN, 1)
    path.write_text(text, encoding="utf-8")
    return folder


def build(out: Path, version: str | None = None, break_run: bool = False) -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        source = source_copy(work / "source", version, break_run)
        env = {**os.environ, "STATION_MONITOR_SOURCE": str(source)}
        subprocess.run([sys.executable, "-m", "PyInstaller", str(ROOT / "tools" /
                        "station_monitor.spec"), "--noconfirm", "--clean",
                        "--distpath", str(work / "dist"), "--workpath", str(work / "build")],
                       check=True, env=env)
        program = work / "dist" / "StationMonitor"
        return build_release.build(source, out, program)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", help="build under this version instead")
    ap.add_argument("--break-run", action="store_true")
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    args = ap.parse_args()
    print(build(args.out, args.version, args.break_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
