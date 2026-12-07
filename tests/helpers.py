# Shared by the tests: copies of the program in temporary folders, a local
# stand-in for GitHub's releases, and processes started and stopped cleanly.

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import build_release  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def install_copy(folder: Path, port: int, version: str | None = None,
                 extra_code: str = "") -> Path:
    """The shipped files in folder, with a config.json for this test."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in build_release.SHIPPED:
        shutil.copy2(ROOT / name, folder / name)
    if version or extra_code:
        path = folder / "station_monitor.py"
        text = path.read_text(encoding="utf-8")
        if version:
            text = re.sub(r'^VERSION = "[^"]+"', f'VERSION = "{version}"', text, count=1,
                          flags=re.MULTILINE)
        if extra_code:
            text = text.replace("\nHERE = Path(", f"\n{extra_code}\nHERE = Path(", 1)
        path.write_text(text, encoding="utf-8")
    (folder / "config.json").write_text(json.dumps({
        "config_version": 2,
        "listen_host": "127.0.0.1",
        "listen_port": port,
        "victron_devices": [],
        "litime_battery": {"address": ""},
        "updates": {"check": False},
    }, indent=2), encoding="utf-8")
    return folder


def release_zip(work: Path, version: str, extra_code: str = "") -> Path:
    source = install_copy(work / f"src-{version}", 1, version, extra_code)
    (source / "config.json").unlink()
    return build_release.build(source, work / "dist")


class FakeGitHub:
    """Serves releases/latest and the release's zip, as GitHub does."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(  # noqa: E731
            *a, directory=str(folder), **k)
        http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/latest.json"

    def publish(self, zip_path: Path, version: str, digest: str | None = None) -> None:
        shutil.copy2(zip_path, self.folder / zip_path.name)
        data = zip_path.read_bytes()
        (self.folder / "latest.json").write_text(json.dumps({
            "tag_name": f"v{version}",
            "html_url": f"https://github.com/KK4ODA/Station-Monitor/releases/tag/v{version}",
            "assets": [{
                "name": zip_path.name,
                "size": len(data),
                "digest": digest or "sha256:" + hashlib.sha256(data).hexdigest(),
                "browser_download_url": f"http://127.0.0.1:{self.port}/{zip_path.name}",
            }],
        }), encoding="utf-8")

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def start(cmd: list[str], cwd: Path, env: dict | None = None) -> subprocess.Popen:
    """A process with its own group, so stop() ends its children too."""
    kw: dict = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    with open(cwd / "test-output.txt", "ab") as log:
        return subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **(env or {})},
                                stdout=log, stderr=subprocess.STDOUT, **kw)


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


def get_state(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=3) as r:
            return json.load(r)
    except Exception:
        return None


def post(port: int, path: str) -> tuple[int, dict]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"", method="POST",
                                 headers={"X-Station-Monitor": "1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def wait_for(check, timeout: float, what: str, every: float = 0.5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = check()
        if value:
            return value
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout:.0f} s waiting for {what}")


def output_of(folder: Path) -> str:
    parts = []
    for name in ("test-output.txt", "update.log", "station_monitor.log"):
        path = folder / name
        if path.exists():
            parts.append(f"--- {name}\n" + path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(parts)
