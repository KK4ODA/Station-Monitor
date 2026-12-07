"""
Station Monitor updates: find the newest release on GitHub, download it,
check it, and install it with the previous files kept for a rollback.

Standard library only, so it runs before the monitor's packages are
installed and while they are being replaced.

Usage (the monitor and update.bat call it; you rarely need to):
  python updater.py apply    [--target DIR]   install the release staged in DIR\\_update\\staged
  python updater.py rollback [--target DIR]   put back the files the last update replaced
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

REPO = "KK4ODA/Station-Monitor"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_URL_ENV = "STATION_MONITOR_RELEASES_URL"  # tests point this at a local server
ASSET_PREFIX = "StationMonitor-"
ASSET_SUFFIX = ".zip"

# Exit codes shared by the monitor and its supervisor.
EXIT_UPDATE = 75           # the monitor staged an update; install it, then start again
EXIT_ALREADY_RUNNING = 3   # another copy of the monitor holds the dashboard port

# What an update never writes, whatever a release contains.
KEPT = {"config.json", "station_history.db", "demo_history.db"}
KEPT_DIRS = {".venv", "_update", "__pycache__"}

UPDATE_DIR = "_update"
STAGED = "staged"
PREVIOUS = "previous"
RESULT = "result.json"
LOG = "update.log"


# --------------------------------------------------------------------------
# Versions
# --------------------------------------------------------------------------

def parse_version(text: str) -> tuple[int, ...]:
    """'v1.2.0' -> (1, 2, 0). Anything after '-' or '+' is ignored."""
    core = text.strip().lstrip("vV").split("-")[0].split("+")[0]
    parts = []
    for p in core.split("."):
        if not p.isdigit():
            raise ValueError(f"not a version: {text!r}")
        parts.append(int(p))
    return tuple(parts)


def is_newer(candidate: str, current: str) -> bool:
    try:
        return parse_version(candidate) > parse_version(current)
    except ValueError:
        return False


def version_in(folder: Path) -> Optional[str]:
    """The VERSION written in folder/station_monitor.py, read without importing it."""
    try:
        text = (folder / "station_monitor.py").read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return m.group(1) if m else None


# --------------------------------------------------------------------------
# Finding and fetching a release
# --------------------------------------------------------------------------

@dataclass
class Release:
    version: str
    page_url: str
    asset_name: str
    asset_url: str
    size: int
    digest: Optional[str]  # "sha256:<hex>" when GitHub gives one


def releases_url() -> str:
    return os.environ.get(RELEASES_URL_ENV) or RELEASES_URL


def _request(url: str, accept: str = "*/*") -> urllib.request.Request:
    return urllib.request.Request(url, headers={
        "User-Agent": "StationMonitor-updater",
        "Accept": accept,
    })


def latest_release(url: Optional[str] = None, timeout: float = 20) -> Optional[Release]:
    """The newest published release, or None when there is none with a zip."""
    try:
        with urllib.request.urlopen(_request(url or releases_url(),
                                             "application/vnd.github+json"),
                                    timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:  # no release published yet
            return None
        raise
    tag = data.get("tag_name") or ""
    for asset in data.get("assets") or []:
        name = asset.get("name") or ""
        if name.startswith(ASSET_PREFIX) and name.endswith(ASSET_SUFFIX):
            return Release(
                version=tag.lstrip("vV"),
                page_url=data.get("html_url") or "",
                asset_name=name,
                asset_url=asset["browser_download_url"],
                size=int(asset.get("size") or 0),
                digest=asset.get("digest"),
            )
    return None


def download(release: Release, folder: Path,
             progress: Optional[Callable[[int, int], None]] = None,
             timeout: float = 60) -> Path:
    """Download the release's zip into folder and check its size and SHA-256."""
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / release.asset_name
    part = dest.with_name(dest.name + ".part")
    sha = hashlib.sha256()
    got = 0
    with urllib.request.urlopen(_request(release.asset_url), timeout=timeout) as r, \
            part.open("wb") as f:
        while True:
            block = r.read(64 * 1024)
            if not block:
                break
            f.write(block)
            sha.update(block)
            got += len(block)
            if progress:
                progress(got, release.size)
    if release.size and got != release.size:
        part.unlink(missing_ok=True)
        raise ValueError(f"download stopped at {got} of {release.size} bytes")
    if release.digest and release.digest.startswith("sha256:"):
        if sha.hexdigest() != release.digest.split(":", 1)[1].lower():
            part.unlink(missing_ok=True)
            raise ValueError("the download does not match the release's SHA-256")
    os.replace(part, dest)
    return dest


# --------------------------------------------------------------------------
# Staging: unpack and check, touching nothing installed
# --------------------------------------------------------------------------

def _kept(rel: str) -> bool:
    parts = rel.split("/")
    return parts[0] in KEPT_DIRS or rel in KEPT or rel.endswith(".log")


def stage(zip_path: Path, target: Path, expected: Optional[str] = None) -> str:
    """Unpack zip_path into target/_update/staged. Returns the staged version."""
    staged = target / UPDATE_DIR / STAGED
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as z:
        bad = z.testzip()
        if bad:
            raise ValueError(f"the zip is damaged at {bad}")
        names = [n for n in z.namelist() if not n.endswith("/")]
        for name in names:
            parts = name.replace("\\", "/").split("/")
            if name.startswith(("/", "\\")) or ".." in parts or ":" in name:
                raise ValueError(f"unsafe path in the zip: {name}")
        # A zip made with a top folder: take what is inside it.
        tops = {n.split("/")[0] for n in names}
        prefix = ""
        if len(tops) == 1 and all("/" in n for n in names):
            prefix = tops.pop() + "/"
        for name in names:
            rel = name[len(prefix):]
            if _kept(rel):
                continue
            out = staged / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(name) as src, out.open("wb") as dst:
                shutil.copyfileobj(src, dst)
    for need in ("station_monitor.py", "updater.py", "dashboard.html"):
        if not (staged / need).is_file():
            raise ValueError(f"the release has no {need}")
    version = version_in(staged)
    if not version:
        raise ValueError("the release's station_monitor.py names no VERSION")
    if expected and version != expected:
        raise ValueError(f"the release says {version}, its page says {expected}")
    return version


# --------------------------------------------------------------------------
# Installing and rolling back (run after the monitor has stopped)
# --------------------------------------------------------------------------

def note(target: Path, message: str) -> None:
    """One line in update.log, and on the console when there is one."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    try:
        with (target / LOG).open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def trim_log(target: Path, keep: int = 500_000) -> None:
    path = target / LOG
    try:
        if path.stat().st_size > 2 * keep:
            data = path.read_bytes()[-keep:]
            path.write_bytes(data[data.find(b"\n") + 1:])
    except OSError:
        pass


def console_python() -> str:
    """python.exe beside a pythonw.exe, so pip has somewhere to write."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        return str(exe.with_name("python.exe"))
    return str(exe)


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                  if p.is_file() and not _kept(p.relative_to(folder).as_posix()))


def _write_result(target: Path, result: dict) -> None:
    path = target / UPDATE_DIR / RESULT
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _copy_in(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".new")
    shutil.copy2(src, tmp)
    os.replace(tmp, dest)


def install_packages(target: Path) -> tuple[bool, str]:
    cmd = [console_python(), "-m", "pip", "install", "--disable-pip-version-check",
           "-r", str(target / "requirements.txt")]
    note(target, "installing packages: " + " ".join(cmd[1:]))
    try:
        with (target / LOG).open("a", encoding="utf-8") as log:
            done = subprocess.run(cmd, cwd=target, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=_no_window(), timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"pip did not run: {e}"
    if done.returncode != 0:
        return False, f"pip failed with exit code {done.returncode}; see update.log"
    return True, ""


def apply(target: Path) -> dict:
    """Install target/_update/staged over target. Rolls back on failure."""
    staged = target / UPDATE_DIR / STAGED
    previous = target / UPDATE_DIR / PREVIOUS
    old = version_in(target) or "unknown"
    new = version_in(staged)
    if not new:
        raise SystemExit("nothing staged to install")
    note(target, f"installing {new} over {old}")

    files = _files(staged)
    if previous.exists():
        shutil.rmtree(previous)
    previous.mkdir(parents=True)
    added = []
    for rel in files:
        here = target / rel
        if here.is_file():
            _copy_in(here, previous / rel)
        else:
            added.append(rel)
    (previous / "_added.json").write_text(json.dumps(added), encoding="utf-8")
    (previous / "_version.txt").write_text(old, encoding="utf-8")

    old_reqs = (target / "requirements.txt").read_bytes() \
        if (target / "requirements.txt").exists() else b""
    try:
        for rel in files:
            _copy_in(staged / rel, target / rel)
    except OSError as e:
        restore(target)
        result = {"ok": False, "from": old, "to": new, "at": time.time(),
                  "message": f"could not copy the new files ({e}); {old} was put back"}
        _write_result(target, result)
        note(target, result["message"])
        return result

    if (target / "requirements.txt").read_bytes() != old_reqs:
        ok, why = install_packages(target)
        if not ok:
            restore(target)
            result = {"ok": False, "from": old, "to": new, "at": time.time(),
                      "message": f"{why}; {old} was put back"}
            _write_result(target, result)
            note(target, result["message"])
            return result

    shutil.rmtree(staged, ignore_errors=True)
    result = {"ok": True, "from": old, "to": new, "at": time.time(),
              "message": f"updated from {old} to {new}"}
    _write_result(target, result)
    note(target, result["message"])
    return result


def restore(target: Path) -> Optional[str]:
    """Put back the files the last update replaced. Returns the version restored."""
    previous = target / UPDATE_DIR / PREVIOUS
    if not (previous / "_version.txt").exists():
        return None
    for path in previous.rglob("*"):
        rel = path.relative_to(previous).as_posix()
        if path.is_file() and rel not in ("_added.json", "_version.txt"):
            _copy_in(path, target / rel)
    for rel in json.loads((previous / "_added.json").read_text(encoding="utf-8")):
        (target / rel).unlink(missing_ok=True)
    return (previous / "_version.txt").read_text(encoding="utf-8")


def rollback(target: Path, why: str) -> dict:
    failed = version_in(target) or "unknown"
    back = restore(target)
    if back is None:
        note(target, "rollback asked, but no earlier version is kept")
        return {"ok": False, "message": "no earlier version is kept"}
    result = {"ok": False, "from": back, "to": failed, "at": time.time(),
              "message": f"{failed} {why}; {back} was put back"}
    _write_result(target, result)
    note(target, result["message"])
    return result


def read_result(target: Path) -> Optional[dict]:
    try:
        return json.loads((target / UPDATE_DIR / RESULT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def dismiss_result(target: Path) -> None:
    path = target / UPDATE_DIR / RESULT
    if path.exists():
        os.replace(path, path.with_name("result.seen.json"))


def run_staged_apply(target: Path, echo: bool = False) -> bool:
    """Install the staged release with the staged release's own updater.

    Its lines go to update.log (and to this console when echo is set); an
    error's traceback goes to update.log.
    """
    script = target / UPDATE_DIR / STAGED / "updater.py"
    with (target / LOG).open("a", encoding="utf-8") as log:
        done = subprocess.run([console_python(), str(script), "apply", "--target", str(target)],
                              cwd=target, stdout=None if echo else subprocess.DEVNULL,
                              stderr=log, creationflags=_no_window(), timeout=1200)
    result = read_result(target)
    return done.returncode == 0 and bool(result and result.get("ok"))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["apply", "rollback"])
    ap.add_argument("--target", type=Path, default=Path(__file__).resolve().parent)
    args = ap.parse_args(argv)
    target = args.target.resolve()
    if args.action == "apply":
        return 0 if apply(target).get("ok") else 1
    return 0 if rollback(target, "was undone by hand").get("from") else 1


if __name__ == "__main__":
    sys.exit(main())
