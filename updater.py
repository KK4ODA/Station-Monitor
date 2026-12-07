"""
Station Monitor updates: find the newest release on GitHub, download it,
check it, and install it with the previous files kept for a rollback.

Standard library only, so it runs before the monitor's packages are
installed and while they are being replaced.

Usage (the monitor and update.bat call it; you rarely need to):
  python updater.py apply    [--target DIR]   install the release staged in DIR\\_update\\staged
  python updater.py rollback [--target DIR]   put back the files the last update replaced

StationMonitorConsole.exe takes the same two commands. An installed exe
cannot be replaced while it runs, so the running monitor hands an update to
the staged release's own exe, which waits for it to stop, installs, starts
the new version, and puts the old one back if the new one does not run:
  StationMonitorConsole.exe apply --target DIR --after PID --restart MODE
Older versions call it with exactly these arguments; keep them working.
"""

from __future__ import annotations

import argparse
import filecmp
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
KEPT = {"config.json", "station_history.db", "demo_history.db", "battery_count.json"}
KEPT_DIRS = {".venv", "_update", "__pycache__"}

UPDATE_DIR = "_update"
STAGED = "staged"
PREVIOUS = "previous"
RESULT = "result.json"
LOG = "update.log"
RUNNING = "running.json"        # the monitor says it runs (written in its first minute)
SUPERVISOR = "supervisor.json"  # the supervisor's process, so a failed update can stop it
APPLYING = "applying.json"      # an installer is at work; its files are not cleaned up

# The Windows build: one folder, two programs sharing _internal.
FROZEN = bool(getattr(sys, "frozen", False))
SUFFIX = ".exe" if os.name == "nt" else ""
GUI_EXE = "StationMonitor" + SUFFIX                 # no window: the startup task runs it
CONSOLE_EXE = "StationMonitorConsole" + SUFFIX      # a console: the batch files run it
STARTUP_TASK = "KK4ODA Station Monitor"

TRIAL_START_S = 150  # a new version must be running within this, after an update...
TRIAL_UP_S = 30      # ...and keep running this long, or the old one is put back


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


def releases_url(configured: Optional[str] = None) -> str:
    """Where to look: the environment's choice, config.json's, or GitHub."""
    return os.environ.get(RELEASES_URL_ENV) or configured or RELEASES_URL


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
            mode = (z.getinfo(name).external_attr >> 16) & 0o777
            if mode and os.name != "nt":  # a program built on Linux keeps its execute bit
                os.chmod(out, mode)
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
    write_json(target / UPDATE_DIR / RESULT, result)


ASIDE = ".replaced-"


def _copy_in(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".new")
    shutil.copy2(src, tmp)
    try:
        os.replace(tmp, dest)
    except PermissionError:
        # Windows will not overwrite a running program or a loaded DLL, but
        # it lets one be renamed. cleanup() deletes it once it is free.
        n = 1
        while dest.with_name(f"{dest.name}{ASIDE}{n}").exists():
            n += 1
        os.replace(dest, dest.with_name(f"{dest.name}{ASIDE}{n}"))
        os.replace(tmp, dest)


def _same(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_size == b.stat().st_size and filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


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
    """Install target/_update/staged over target. Rolls back on failure.

    A file the same as the one installed is left alone: most of the build's
    libraries do not change from one version to the next."""
    staged = target / UPDATE_DIR / STAGED
    previous = target / UPDATE_DIR / PREVIOUS
    old = version_in(target) or "unknown"
    new = version_in(staged)
    if not new:
        raise SystemExit("nothing staged to install")
    note(target, f"installing {new} over {old}")

    files = [rel for rel in _files(staged) if not _same(staged / rel, target / rel)]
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

    if not _runs_from(staged):  # the staged exe installing itself cannot delete itself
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


# --------------------------------------------------------------------------
# The Windows build: handing over, starting again, watching, cleaning up
# --------------------------------------------------------------------------

RESTART_MODES = {
    "hidden",   # through the startup task when it runs this folder's monitor, else StationMonitor.exe
    "console",  # StationMonitorConsole.exe in a new console window (it was run from run_monitor.bat)
    "task",     # through the startup task only, when there is one (update.bat)
}
HANDOVER_WAIT_S = 30  # the staged installer must say it started within this


def _runs_from(folder: Path) -> bool:
    """Whether this process is a frozen exe inside folder."""
    if not FROZEN:
        return False
    try:
        Path(sys.executable).resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return True


def wait_for_exit(pid: int, timeout: float) -> bool:
    """Wait up to timeout seconds for process pid to end. True once it has."""
    if pid <= 0:
        return True
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return True  # gone already
        try:
            return k32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
        finally:
            k32.CloseHandle(handle)
    deadline = time.time() + timeout
    while True:
        try:
            os.kill(pid, 0)
            with open(f"/proc/{pid}/stat", "rb") as f:  # an exited child not yet reaped
                if f.read().rsplit(b")", 1)[1].split()[0] == b"Z":
                    return True
        except (ProcessLookupError, FileNotFoundError):
            return True
        except (OSError, IndexError):
            pass
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def pid_alive(pid: int) -> bool:
    return not wait_for_exit(pid, 0)


def kill_tree(pid: int) -> None:
    if pid <= 0 or not pid_alive(pid):
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                       creationflags=_no_window())
    else:
        import signal
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            pass
    wait_for_exit(pid, 15)


def spawn(cmd: list[str], cwd: Path, console: bool = False,
          stderr_to: Optional[Path] = None) -> subprocess.Popen:
    """Start a program that outlives this one: its own process group and, on
    Windows, out of this one's job (the startup task runs us in a job) when
    Windows allows it."""
    kw: dict = {"cwd": cwd}
    if not console:
        kw.update(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL)
    if stderr_to is not None and not console:
        kw["stderr"] = open(stderr_to, "ab")
    try:
        if os.name != "nt":
            return subprocess.Popen(cmd, start_new_session=True, **kw)
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | (
            subprocess.CREATE_NEW_CONSOLE if console else subprocess.CREATE_NO_WINDOW)
        try:
            return subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                                    **kw)
        except OSError:  # the job does not allow it
            return subprocess.Popen(cmd, creationflags=flags, **kw)
    finally:
        if hasattr(kw.get("stderr"), "close"):
            kw["stderr"].close()


def _task_runs(target: Path) -> bool:
    """Whether the startup task exists and runs the monitor in target."""
    if os.name != "nt":
        return False
    done = subprocess.run(["schtasks", "/query", "/tn", STARTUP_TASK, "/xml"],
                          capture_output=True, creationflags=_no_window())
    if done.returncode != 0:
        return False
    raw = done.stdout
    text = raw.decode("utf-16", "replace") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") or \
        raw[1:2] == b"\0" else raw.decode("mbcs" if os.name == "nt" else "utf-8", "replace")
    return str(target).lower().rstrip("\\") in text.lower()


def start_monitor(target: Path, mode: str) -> Optional[subprocess.Popen]:
    """Start the installed monitor as mode says. Returns the process when this
    started it directly, None when the task did or nothing was started."""
    if mode == "console":
        return spawn([str(target / CONSOLE_EXE), "start"], target, console=True)
    if _task_runs(target):
        since = time.time()
        subprocess.run(["schtasks", "/run", "/tn", STARTUP_TASK], capture_output=True,
                       creationflags=_no_window())
        # The task does not start while Windows still counts the last run as
        # running; then start it directly.
        if _supervisor_since(target, since - 2, 20):
            return None
        note(target, "the startup task did not start the monitor; starting it directly")
    elif mode == "task":
        return None
    return spawn([str(target / GUI_EXE), "start"], target)


def _supervisor_since(target: Path, since: float, wait: float) -> Optional[dict]:
    deadline = time.time() + wait
    while True:
        sup = read_json(target / UPDATE_DIR / SUPERVISOR)
        if sup and float(sup.get("at") or 0) >= since:
            return sup
        if time.time() >= deadline:
            return None
        time.sleep(0.5)


def watch(target: Path, version: str, since: float) -> tuple[bool, str]:
    """Whether the monitor started at since runs version and keeps running."""
    deadline = since + TRIAL_START_S
    while time.time() < deadline:
        r = read_json(target / UPDATE_DIR / RUNNING)
        if r and r.get("version") == version and float(r.get("started") or 0) >= since - 2:
            if r.get("other_copy"):
                return True, "another copy of the monitor holds the dashboard's port"
            if float(r.get("beat") or 0) - float(r["started"]) >= TRIAL_UP_S:
                return True, ""
        time.sleep(1)
    return False, f"did not keep running for {TRIAL_UP_S} s within {TRIAL_START_S} s of its start"


def install_and_restart(target: Path, after: int, mode: Optional[str]) -> bool:
    """The staged release's exe installs itself: after process `after` (the
    old monitor) has stopped, install, start the monitor as `mode` says, and
    put the old version back if the new one does not run."""
    write_json(target / UPDATE_DIR / APPLYING, {"pid": os.getpid(), "at": time.time()})
    try:
        if after and not wait_for_exit(after, 60):
            note(target, f"the old monitor (process {after}) has not stopped after 60 s; "
                         f"installing anyway")
        try:
            result = apply(target)
        except Exception as e:  # before any file was replaced: the old version stands
            result = {"ok": False, "from": version_in(target) or "unknown",
                      "to": version_in(target / UPDATE_DIR / STAGED) or "unknown",
                      "at": time.time(), "message": f"the install stopped: {e}"}
            _write_result(target, result)
            note(target, result["message"])
        if not mode:
            return bool(result.get("ok"))
        if not result.get("ok"):
            start_monitor(target, mode)  # the old version, put back by apply
            return False
        since = time.time()
        proc = start_monitor(target, mode)
        if proc is None and mode == "task" and not _task_runs(target):
            note(target, f"{result['to']} is installed; start it with run_monitor.bat")
            return True
        ok, why = watch(target, result["to"], since)
        if ok:
            note(target, f"{result['to']} is running" + (f" ({why})" if why else ""))
            return True
        sup = read_json(target / UPDATE_DIR / SUPERVISOR)
        if sup and float(sup.get("at") or 0) >= since - 2:
            kill_tree(int(sup.get("pid") or 0))
        if proc is not None:
            kill_tree(proc.pid)
        if os.name == "nt" and _task_runs(target):
            subprocess.run(["schtasks", "/end", "/tn", STARTUP_TASK], capture_output=True,
                           creationflags=_no_window())
        rollback(target, why)
        start_monitor(target, mode)
        return False
    finally:
        (target / UPDATE_DIR / APPLYING).unlink(missing_ok=True)


def hand_over(target: Path, mode: str) -> bool:
    """For the frozen monitor's supervisor, which has just seen the monitor
    stop to be updated: start the staged release's installer, which waits for
    this process to stop. False when it could not start; the old version then
    keeps running."""
    staged = target / UPDATE_DIR / STAGED
    exe = staged / CONSOLE_EXE
    new = version_in(staged) or "the new version"
    old = version_in(target) or "unknown"

    def failed(why: str) -> bool:
        result = {"ok": False, "from": old, "to": new, "at": time.time(),
                  "message": f"{why}; {old} stays"}
        _write_result(target, result)
        note(target, result["message"])
        return False

    if not exe.is_file():
        return failed(f"the release has no {CONSOLE_EXE}")
    (target / UPDATE_DIR / APPLYING).unlink(missing_ok=True)
    since = time.time()
    try:
        proc = spawn([str(exe), "apply", "--target", str(target), "--after", str(os.getpid()),
                      "--restart", mode], target, stderr_to=target / LOG)
    except OSError as e:
        return failed(f"its installer did not start ({e})")
    deadline = since + HANDOVER_WAIT_S
    while time.time() < deadline:
        a = read_json(target / UPDATE_DIR / APPLYING)
        if a and a.get("pid") == proc.pid and float(a.get("at") or 0) >= since - 2:
            note(target, f"{new}'s installer is at work (process {proc.pid}); this monitor stops")
            return True
        code = proc.poll()
        if code is not None:
            return failed(f"its installer stopped with exit code {code}")
        time.sleep(0.2)
    kill_tree(proc.pid)
    return failed(f"its installer did not start within {HANDOVER_WAIT_S} s")


def cleanup(target: Path) -> None:
    """Delete what earlier updates left behind and nothing holds any more."""
    for folder, deep in ((target, False), (target / "_internal", True)):
        if folder.is_dir():
            for path in (folder.rglob if deep else folder.glob)(f"*{ASIDE}*"):
                try:
                    path.unlink()
                except OSError:
                    pass
    staged = target / UPDATE_DIR / STAGED
    applying = read_json(target / UPDATE_DIR / APPLYING)
    if staged.exists() and not (applying and pid_alive(int(applying.get("pid") or 0))):
        shutil.rmtree(staged, ignore_errors=True)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["apply", "rollback"])
    ap.add_argument("--target", type=Path, default=Path(__file__).resolve().parent)
    ap.add_argument("--after", type=int, default=0,
                    help="wait for this process to stop before installing")
    ap.add_argument("--restart", choices=sorted(RESTART_MODES),
                    help="then start the monitor, watch it, and roll back if it does not run")
    args = ap.parse_args(argv)
    target = args.target.resolve()
    if args.action == "apply":
        if args.after or args.restart:
            return 0 if install_and_restart(target, args.after, args.restart) else 1
        return 0 if apply(target).get("ok") else 1
    return 0 if rollback(target, "was undone by hand").get("from") else 1


if __name__ == "__main__":
    sys.exit(main())
