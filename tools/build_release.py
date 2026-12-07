"""
Builds a release zip, dist/StationMonitor-<version>.zip, from the files a
station runs. config.json is never in it, so an update cannot overwrite a
station's settings. The published release is tools/build_exe.py's, which adds
the Windows program to these files; this one alone makes a zip for stations
that run the monitor with Python (the tests use it).

  python tools/build_release.py              build the zip, print its path
  python tools/build_release.py --version    print the version in station_monitor.py
  python tools/build_release.py --notes      print the release notes from CHANGELOG.md
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Every file a station gets. A new top-level file must be put here or in
# NOT_SHIPPED, or the build stops: nothing is left out by accident.
SHIPPED = [
    "station_monitor.py",
    "updater.py",
    "dashboard.html",
    "requirements.txt",
    "config.example.json",
    "README.md",
    "CHANGELOG.md",
    "run_monitor.bat",
    "run_demo.bat",
    "discover.bat",
    "update.bat",
    "add_to_startup.bat",
    "add_to_startup.ps1",
    "remove_from_startup.bat",
]
NOT_SHIPPED = {
    "config.json",  # KK4ODA's station; each station keeps its own
    "install.bat",  # makes a Python environment, to run the monitor from a copy of the repository
    "requirements-build.txt",  # what tools/build_exe.py needs
    "battery_count.json",  # the monitor's count of the battery's charge, made on the station
}
CRLF = {".bat", ".ps1"}  # cmd.exe misreads some batch files with LF line ends


def version_of(source: Path) -> str:
    text = (source / "station_monitor.py").read_text(encoding="utf-8")
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not m:
        raise SystemExit("station_monitor.py names no VERSION")
    return m.group(1)


def notes_of(source: Path, version: str) -> str:
    text = (source / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(rf"^## {re.escape(version)}\b.*?$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if not m:
        raise SystemExit(f"CHANGELOG.md has no section for {version}")
    return (m.group(1).strip() + "\n\n"
            "**Installing:** download the zip below, unzip it into a folder such as "
            "`C:\\StationMonitor`, and follow README.md. Python is not needed. "
            "**Updating:** press **Update now** on the dashboard, or run `update.bat`; "
            "config.json and the history stay.\n")


def unlisted(source: Path) -> list[str]:
    known = set(SHIPPED) | NOT_SHIPPED
    return sorted(p.name for p in source.iterdir()
                  if p.is_file() and not p.name.startswith(".") and p.name not in known
                  and p.suffix not in (".db", ".log") and not p.name.startswith("config.json"))


def build(source: Path = ROOT, out: Path | None = None, program: Path | None = None) -> Path:
    """The zip of SHIPPED from source, and with program (PyInstaller's
    output folder) every file in it as well."""
    stray = unlisted(source)
    if stray:
        raise SystemExit("not in SHIPPED or NOT_SHIPPED: " + ", ".join(stray))
    version = version_of(source)
    out = out or source / "dist"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"StationMonitor-{version}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in SHIPPED:
            data = (source / name).read_bytes()
            if Path(name).suffix in CRLF:
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            z.writestr(name, data)
        if program is not None:
            for file in sorted(program.rglob("*")):
                rel = file.relative_to(program).as_posix()
                if file.is_file() and rel not in SHIPPED:
                    z.write(file, rel)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="store_true")
    ap.add_argument("--notes", action="store_true")
    args = ap.parse_args()
    if args.version:
        print(version_of(ROOT))
    elif args.notes:
        sys.stdout.write(notes_of(ROOT, version_of(ROOT)))
    else:
        print(build())
    return 0


if __name__ == "__main__":
    sys.exit(main())
