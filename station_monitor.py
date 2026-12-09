"""
KK4ODA Station Power Monitor

Reads, over Bluetooth on a Windows 11 PC:
  * Victron SmartSolar MPPT 100/30      (Victron "Instant Readout" broadcasts)
  * Victron Blue Smart IP22 12/15        (Victron "Instant Readout" broadcasts)
  * Victron inverter                     (Instant Readout, or a VE.Direct USB cable)
  * LiTime 12V 320Ah Mini battery        (LiTime BMS over a Bluetooth connection)

It serves a live dashboard at http://localhost:8642, keeps a history in
SQLite, sends optional phone alerts through ntfy.sh, and can shut the PC
down cleanly when the battery runs low. It checks GitHub for new versions
and installs one when asked.

Usage (StationMonitorConsole.exe takes the same commands as
station_monitor.py; StationMonitor.exe is the same without a window):
  StationMonitorConsole.exe start      run the monitor, restarted if it stops
                                       and updated in place (reads config.json)
  StationMonitorConsole.exe run        run the monitor alone, with no restarts
  StationMonitorConsole.exe discover   list nearby Victron and LiTime devices
  StationMonitorConsole.exe demo       run with simulated data (no Bluetooth)
  StationMonitorConsole.exe update     check for a new version and install it
  StationMonitorConsole.exe version    print the version
  StationMonitorConsole.exe url        print the dashboard's address
  StationMonitorConsole.exe selftest   check that the build has everything it loads
Add --open to open the dashboard in the browser once it is up. With no
command, station_monitor.py runs "start" (the startup task of 1.1.0 runs it
that way) and the exe runs "start --open" (it was double-clicked).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import logging.handlers
import math
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import updater

VERSION = "1.2.1"

# Built with PyInstaller, the program is StationMonitor.exe in the folder
# that holds config.json; run with Python, it is station_monitor.py there.
FROZEN = updater.FROZEN
HERE = Path(sys.executable if FROZEN else __file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
DB_PATH = HERE / "station_history.db"
COUNT_PATH = HERE / "battery_count.json"
LOG_PATH = HERE / "station_monitor.log"
DASHBOARD_PATH = HERE / "dashboard.html"

log = logging.getLogger("station")

# 8080 was the first default; Graywolf APRS and Pat use it too.
DEFAULT_PORT = 8642
OLD_DEFAULT_PORT = 8080
CONFIG_VERSION = 2

# The supervisor sets this for the monitor it runs; only then can the
# dashboard install an update (the supervisor finishes the job).
SUPERVISED_ENV = "STATION_MONITOR_SUPERVISED"

DEFAULT_CONFIG: dict[str, Any] = {
    "listen_host": "0.0.0.0",
    "listen_port": DEFAULT_PORT,
    "victron_devices": [],
    "litime_battery": {"address": "", "poll_seconds": 10},
    "vedirect_inverter": {"enabled": False, "com_port": "COM3"},
    "history_interval_seconds": 60,
    "history_keep_days": 400,
    "alerts": {
        "ntfy_topic": "",
        "low_soc_percent": 30,
        "cold_battery_c": 3,
        "cell_spread_v": 0.08,
        "stale_minutes": 5,
        "repeat_minutes": 60,
        "charger_silent_alert": False,
    },
    "shutdown": {
        "enabled": True,
        "dry_run": False,
        "soc_percent": 15,
        "max_voltage": 13.1,
        "confirm_seconds": 120,
    },
    "updates": {"check": True},
}


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict:
    example = HERE / "config.example.json"
    if not CONFIG_PATH.exists() and example.exists():
        try:  # the first start of a new install
            shutil.copyfile(example, CONFIG_PATH)
            log.info("config.json made from config.example.json; edit it for your devices")
        except OSError:
            pass
    if not CONFIG_PATH.exists():
        log.warning("config.json not found; using defaults (no devices configured)")
        return dict(DEFAULT_CONFIG)
    for line in migrate_config(CONFIG_PATH):
        log.info("config.json: %s", line)
    with CONFIG_PATH.open("r", encoding="utf-8-sig") as f:  # Notepad may add a BOM
        user = json.load(f)
    return deep_merge(DEFAULT_CONFIG, user)


def migrate_config(path: Path) -> list[str]:
    """Bring a config.json written for an earlier version up to date, once.

    Edits the text in place, so the file keeps its layout. Version 2 moves
    the dashboard off 8080, the first default, which Graywolf APRS uses.
    A port chosen later, 8080 included, is left alone: config_version marks
    the file as done.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = json.loads(text)
    except (OSError, ValueError):
        return []  # load_config reports a broken file
    if not isinstance(data, dict) or data.get("config_version", 1) >= CONFIG_VERSION:
        return []
    notes = []
    if data.get("listen_port") == OLD_DEFAULT_PORT:
        text = re.sub(r'("listen_port"\s*:\s*)8080\b', rf"\g<1>{DEFAULT_PORT}", text, count=1)
        notes.append(f"dashboard moved from port {OLD_DEFAULT_PORT} to {DEFAULT_PORT}")
    text = re.sub(r"^(\s*)\{", rf'\1{{\n  "config_version": {CONFIG_VERSION},', text, count=1)
    try:
        updated = json.loads(text)
    except ValueError:  # an unusual layout; write it plainly instead
        data["config_version"] = CONFIG_VERSION
        if data.get("listen_port") == OLD_DEFAULT_PORT:
            data["listen_port"] = DEFAULT_PORT
        updated, text = data, json.dumps(data, indent=2) + "\n"
    if updated.get("config_version") != CONFIG_VERSION:
        return []
    backup = path.with_name(path.name + ".v1")
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return notes + [f"brought up to config_version {CONFIG_VERSION}; the old file is {backup.name}"]


# --------------------------------------------------------------------------
# Live state shared between readers, web server, alerts, and history
# --------------------------------------------------------------------------

@dataclass
class DeviceReading:
    role: str
    name: str
    values: dict[str, Any] = field(default_factory=dict)
    updated: float = 0.0
    rssi: Optional[int] = None

    def age(self) -> Optional[float]:
        return None if not self.updated else time.time() - self.updated


class State:
    def __init__(self) -> None:
        self.devices: dict[str, DeviceReading] = {}
        self.alerts_active: dict[str, str] = {}
        self.shutdown_status: str = "armed"
        self.started = time.time()
        self.lock = threading.Lock()

    def update(self, key: str, role: str, name: str, values: dict, rssi=None) -> None:
        with self.lock:
            dev = self.devices.get(key)
            if dev is None:
                dev = DeviceReading(role=role, name=name)
                self.devices[key] = dev
            dev.values = values
            dev.updated = time.time()
            dev.rssi = rssi

    def by_role(self, role: str) -> Optional[DeviceReading]:
        with self.lock:
            for d in self.devices.values():
                if d.role == role:
                    return d
        return None

    def fresh(self, role: str, max_age: float = 120.0) -> Optional[dict]:
        d = self.by_role(role)
        if d is None or d.age() is None or d.age() > max_age:
            return None
        return d.values

    def derived(self) -> dict:
        """Station load and runtime, computed at the battery terminals."""
        batt = self.fresh("battery")
        solar = self.fresh("solar")
        ac = self.fresh("ac_charger")
        out: dict[str, Any] = {}
        if batt:
            v = batt.get("voltage_v") or 0.0
            i_batt = batt.get("current_a") or 0.0
            i_solar = (solar or {}).get("battery_charging_current") or 0.0
            i_ac = (ac or {}).get("output_current1") or 0.0
            load_a = max(0.0, i_solar + i_ac - i_batt)
            out["load_a"] = round(load_a, 2)
            out["load_w"] = round(load_a * v, 1)
            out["charge_in_w"] = round((i_solar + i_ac) * v, 1)
            if i_batt < -0.2 and batt.get("remaining_ah"):
                out["runtime_h"] = round(batt["remaining_ah"] / -i_batt, 1)
            cells = batt.get("cell_volts_v") or []
            if cells:
                out["cell_spread_v"] = round(max(cells) - min(cells), 3)
        return out

    def snapshot(self) -> dict:
        with self.lock:
            devices = {
                k: {
                    "role": d.role,
                    "name": d.name,
                    "values": d.values,
                    "age_s": None if d.age() is None else round(d.age(), 1),
                    "rssi": d.rssi,
                }
                for k, d in self.devices.items()
            }
            alerts = dict(self.alerts_active)
        return {
            "now": time.time(),
            "devices": devices,
            "derived": self.derived(),
            "alerts": alerts,
            "shutdown": self.shutdown_status,
        }


def to_plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.name.lower()
    if isinstance(value, float):
        return round(value, 3)
    return value


# --------------------------------------------------------------------------
# Victron Instant Readout (MPPT, IP22, inverter)
# --------------------------------------------------------------------------

ROLE_BY_CLASS = {
    "SolarChargerData": "solar",
    "AcChargerData": "ac_charger",
    "InverterData": "inverter",
}


def victron_values(values: dict) -> dict:
    """victron_ble gives the day's solar yield in Wh, in 10 Wh steps. The
    dashboard and the history keep it in kWh, as they say."""
    if values.get("yield_today") is not None:
        values["yield_today"] = round(values["yield_today"] / 1000, 3)
    return values


async def run_victron(cfg: dict, state: State) -> None:
    from bleak import BleakScanner
    from victron_ble.devices import detect_device_type

    keys = {}
    names = {}
    for d in cfg["victron_devices"]:
        addr = d["address"].lower()
        keys[addr] = d["key"]
        names[addr] = d.get("name") or addr
    if not keys:
        log.info("No Victron devices in config.json; Victron reader idle")
        return

    parsers: dict[str, Any] = {}
    last_raw: dict[str, bytes] = {}

    def on_adv(device, adv) -> None:
        data = adv.manufacturer_data.get(0x02E1)
        if not data or not data.startswith(b"\x10"):
            return
        addr = device.address.lower()
        if addr not in keys or last_raw.get(addr) == data:
            return
        last_raw[addr] = data
        try:
            if addr not in parsers:
                klass = detect_device_type(data)
                if klass is None:
                    log.warning("Unknown Victron record type from %s", addr)
                    return
                parsers[addr] = klass(keys[addr])
            parsed = parsers[addr].parse(data)
        except Exception as e:  # wrong key, truncated packet, etc.
            log.warning("Could not decode %s: %s", names[addr], e)
            return
        values = {}
        for attr, method in inspect.getmembers(parsed, predicate=inspect.ismethod):
            if attr.startswith("get_"):
                try:
                    values[attr[4:]] = to_plain(method())
                except Exception:
                    pass
        role = ROLE_BY_CLASS.get(type(parsed).__name__, "other")
        state.update(addr, role, names[addr], victron_values(values), rssi=adv.rssi)

    while True:
        scanner = None
        try:
            scanner = BleakScanner(detection_callback=on_adv)
            await scanner.start()
            log.info("Victron scanner running for %d device(s)", len(keys))
            while True:
                await asyncio.sleep(60)
        except asyncio.CancelledError:
            if scanner is not None:
                try:
                    await scanner.stop()
                except Exception:
                    pass
            raise
        except Exception as e:
            log.error("Victron scanner error: %s; restarting in 15 s", e)
            await asyncio.sleep(15)


# --------------------------------------------------------------------------
# LiTime battery (Bluetooth connection, polled)
# --------------------------------------------------------------------------

async def run_litime(cfg: dict, state: State) -> None:
    bcfg = cfg["litime_battery"]
    address = (bcfg.get("address") or "").strip()
    if not address:
        log.info("No LiTime battery address in config.json; battery reader idle")
        return
    from litime_ble import BatteryClient

    poll = float(bcfg.get("poll_seconds", 10))
    backoff = 10.0
    noted = BatteryNote()
    count = ChargeCount(COUNT_PATH)
    while True:
        client = BatteryClient(address=address)
        try:
            await asyncio.wait_for(client.connect(), BATTERY_TIMEOUT_S)
            log.info("Connected to LiTime battery %s", address)
            backoff = 10.0
            while True:
                # A Bluetooth read that never returns would freeze the readings
                # with no error; give up on it and connect again.
                status = await asyncio.wait_for(client.read_once_async(), BATTERY_TIMEOUT_S)
                values = battery_values(status)
                if not valid_battery(values):
                    log.warning("Discarded implausible battery reading: %s", values)
                else:
                    values = count.update(values)
                    state.update("litime", "battery", "LiTime 320Ah", values)
                    noted.maybe_log(values, bytes(getattr(status, "raw", b"") or b""))
                await asyncio.sleep(poll)
        except asyncio.CancelledError:
            await client.disconnect()
            raise
        except Exception as e:
            log.warning("LiTime battery: %s; retrying in %.0f s", e, backoff)
            try:
                await client.disconnect()
            except Exception:
                pass
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 120.0)


BATTERY_TIMEOUT_S = 30
BMS_SOC_AT = 90  # the BMS's own state of charge in its reply: 2 bytes, little-endian, %
SOC_AGREEMENT = 15  # points; further apart, byte 90 is not trusted


def battery_values(status) -> dict:
    """The battery's readings, with the state of charge its BMS works out.

    litime-ble works the SOC out as remaining Ah over the rated capacity and
    caps it at 100%. After a long charge the remaining Ah can stand above the
    rated capacity, so that figure stays at 100% while the battery discharges.
    The BMS also sends its own SOC, the figure the LiTime app shows, at byte 90
    (as aiobmsble reads it). That one is used unless it is more than
    SOC_AGREEMENT points from remaining/capacity below 100%, which would mean
    byte 90 holds something else on this battery.
    """
    values = status.to_dict()
    values["charge_state"] = to_plain(values.get("charge_state"))
    from_ah = values.get("soc_percent")
    values["soc_from_ah"] = from_ah
    raw = bytes(getattr(status, "raw", b"") or b"")
    if len(raw) >= BMS_SOC_AT + 2:
        bms = int.from_bytes(raw[BMS_SOC_AT:BMS_SOC_AT + 2], "little")
        values["soc_bms"] = bms
        if 0 <= bms <= 100 and (from_ah is None or from_ah >= 99.5
                                or abs(bms - from_ah) <= SOC_AGREEMENT):
            values["soc_percent"] = float(bms)
    return values


class BatteryNote:
    """Logs the battery's figures when its SOC moves, and every half hour,
    with the BMS's whole reply, so a report can be read byte by byte."""

    def __init__(self) -> None:
        self.soc: Optional[float] = None
        self.at = 0.0
        self.warned = False

    def maybe_log(self, v: dict, raw: bytes = b"") -> None:
        soc = round(v.get("soc_percent") or 0)
        if soc == self.soc and time.time() - self.at < 1800:
            return
        self.soc, self.at = soc, time.time()
        log.info("Battery %.0f%% (%s; BMS SOC %s, BMS remaining %.1f of %.0f Ah): %.1f Ah shown, "
                 "%+.2f A, %.2f V. BMS reply %s", soc, v.get("soc_source", "bms"),
                 v.get("soc_bms", "not sent"), v.get("remaining_bms_ah", v.get("remaining_ah")) or 0,
                 v.get("capacity_ah") or 0, v.get("remaining_ah") or 0, v.get("current_a") or 0,
                 v.get("voltage_v") or 0, raw.hex() or "not kept")
        bms = v.get("soc_bms")
        if bms is not None and v.get("soc_source") != "counted" and soc != bms and not self.warned:
            self.warned = True
            log.warning("The BMS's SOC (%s%%) is far from remaining/capacity; using %.0f%%",
                        bms, soc)


COUNT_GAP_S = 120         # readings further apart: nothing is counted across the gap
COUNT_MISSED_AH = 1.0     # the BMS's remaining has missed this much: show the monitor's count
COUNT_KEPT_S = 3600       # a saved count older than this is not taken up again


class ChargeCount:
    """The monitor's own count of the charge in the battery, from the current
    the BMS measures, for when the BMS's remaining-charge figure stays put
    while current flows (KK4ODA's station, 2026-12: it stayed at full all day
    on 80 W). While the BMS's figure moves, it is shown and the count follows
    it; once the count has moved COUNT_MISSED_AH away from a figure that has
    not moved, the count is shown, marked "counted", until the BMS's figure
    moves again. A full charge brings the count back to the top: it never
    goes above the capacity.
    """

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path
        self.ah: Optional[float] = None   # the count
        self.bms_ah: Optional[float] = None
        self.at: Optional[float] = None
        self.counting = False
        self.saved = 0.0
        saved = updater.read_json(path) if path else None
        if saved and time.time() - float(saved.get("at") or 0) < COUNT_KEPT_S:
            try:
                self.ah, self.bms_ah = float(saved["ah"]), float(saved["bms_ah"])
                self.at, self.counting = float(saved["at"]), bool(saved.get("counting"))
            except (KeyError, TypeError, ValueError):
                self.ah = self.bms_ah = self.at = None

    def update(self, v: dict, now: Optional[float] = None) -> dict:
        now = time.time() if now is None else now
        bms, cap, amps = v.get("remaining_ah"), v.get("capacity_ah"), v.get("current_a")
        if bms is None or not cap or amps is None:
            return v
        if self.ah is None or self.bms_ah is None or abs(bms - self.bms_ah) >= 0.05:
            if self.counting and self.bms_ah is not None:
                log.info("The BMS's remaining charge moves again (%.1f Ah); showing it", bms)
            self.ah, self.bms_ah, self.counting = bms, bms, False
        else:
            if self.at is not None and 0 < now - self.at <= COUNT_GAP_S:
                # Never above full, nor above what the BMS says when it reads over its rating.
                top = max(cap, bms)
                self.ah = max(0.0, min(top, self.ah + amps * (now - self.at) / 3600))
            if not self.counting and abs(self.ah - bms) >= COUNT_MISSED_AH:
                self.counting = True
                log.warning("The BMS's remaining charge has stayed at %.1f Ah while %.1f Ah "
                            "went %s; the dashboard shows the monitor's own count",
                            bms, abs(self.ah - bms), "out" if self.ah < bms else "in")
        self.at = now
        if self.counting:
            shown = min(self.ah, cap)
            v = dict(v, remaining_bms_ah=bms, remaining_ah=round(shown, 2),
                     soc_percent=round(shown / cap * 100, 1), soc_source="counted")
        else:
            v = dict(v, soc_source="bms")
        if self.path and now - self.saved >= 60:
            self.saved = now
            try:
                updater.write_json(self.path, {"ah": self.ah, "bms_ah": self.bms_ah, "at": now,
                                               "counting": self.counting})
            except OSError:
                pass
        return v


def valid_battery(v: dict) -> bool:
    try:
        return (
            9.0 <= v["voltage_v"] <= 15.5
            and v["capacity_ah"] > 0
            and 0 <= v["soc_percent"] <= 100
        )
    except (KeyError, TypeError):
        return False


# --------------------------------------------------------------------------
# Optional: Victron inverter over a VE.Direct to USB cable
# --------------------------------------------------------------------------

VEDIRECT_STATE = {"0": "off", "1": "low_power", "2": "fault", "9": "inverting"}


def vedirect_thread(cfg: dict, state: State) -> None:
    import serial  # pyserial

    port = cfg["vedirect_inverter"]["com_port"]
    while True:
        try:
            with serial.Serial(port, 19200, timeout=2) as ser:
                log.info("VE.Direct inverter connected on %s", port)
                block: dict[str, str] = {}
                while True:
                    line = ser.readline().decode("latin-1", errors="ignore").strip()
                    if not line or "\t" not in line:
                        continue
                    label, _, value = line.partition("\t")
                    if label == "Checksum":
                        if block:
                            state.update("vedirect", "inverter", "Inverter (VE.Direct)",
                                         parse_vedirect(block))
                        block = {}
                    else:
                        block[label] = value
        except Exception as e:
            log.warning("VE.Direct on %s: %s; retrying in 30 s", port, e)
            time.sleep(30)


def parse_vedirect(b: dict[str, str]) -> dict:
    def num(key, scale=1.0):
        try:
            return round(int(b[key]) * scale, 3)
        except (KeyError, ValueError):
            return None

    return {
        "device_state": VEDIRECT_STATE.get(b.get("CS", ""), b.get("CS")),
        "battery_voltage": num("V", 0.001),
        "ac_voltage": num("AC_OUT_V", 0.01),
        "ac_current": num("AC_OUT_I", 0.1),
        "ac_apparent_power": num("AC_OUT_S"),
        "alarm": num("AR"),
    }


# --------------------------------------------------------------------------
# Simulated data for previewing the dashboard without hardware
# --------------------------------------------------------------------------

def demo_charger_on(hour: float) -> bool:
    """The demo's AC charger has mains power from 6 PM to 6 AM, on a timer."""
    return hour >= 18 or hour < 6


async def run_demo(state: State) -> None:
    soc = 72.0
    yield_today = 0.0
    while True:
        h = datetime.now().hour + datetime.now().minute / 60
        sun = max(0.0, math.sin((h - 7.5) / 10 * math.pi))
        solar_w = round(185 * sun * random.uniform(0.85, 1.0), 1)
        v = 13.1 + soc / 100 * 0.35 + (0.4 if solar_w > 20 else 0)
        i_solar = solar_w / v
        load_w = 72 + random.uniform(-6, 20)  # radios, PC, inverter
        ac_on = demo_charger_on(h)
        i_ac = (min(15.0, load_w / v + 8) if soc < 99 else load_w / v) if ac_on else 0.0
        ac_state = "bulk" if soc < 99 else "storage"
        i_batt = i_solar + i_ac - load_w / v
        soc = max(5.0, min(100.0, soc + i_batt * 2 / 3600 / 320 * 100 * 30))
        yield_today += solar_w * 2 / 3600 / 1000
        base = v / 4
        cells = [round(base + random.uniform(-0.006, 0.006), 3) for _ in range(4)]
        state.update("demo_solar", "solar", "SmartSolar MPPT 100/30", {
            "charge_state": "absorption" if v > 14.0 else ("bulk" if solar_w > 5 else "off"),
            "charger_error": "no_error",
            "battery_voltage": round(v, 2),
            "battery_charging_current": round(i_solar, 1),
            "solar_power": solar_w,
            "yield_today": round(yield_today, 2),
        }, rssi=-62)
        if ac_on:  # without mains the IP22 is silent
            state.update("demo_ac", "ac_charger", "Blue Smart IP22 12/15", {
                "charge_state": ac_state,
                "charger_error": "no_error",
                "output_voltage1": round(v, 2),
                "output_current1": round(i_ac, 1),
                "temperature": 24,
            }, rssi=-58)
        state.update("demo_inv", "inverter", "Phoenix Inverter", {
            "device_state": "inverting",
            "alarm": 0,
            "battery_voltage": round(v - 0.05, 2),
            "ac_voltage": 120.1,
            "ac_current": 0.2,
            "ac_apparent_power": 24,
        }, rssi=-66)
        rem = round(soc / 100 * 320, 2)
        state.update("demo_batt", "battery", "LiTime 320Ah", {
            "voltage_v": round(v, 3),
            "current_a": round(i_batt, 2),
            "power_w": round(v * i_batt, 1),
            "remaining_ah": rem,
            "capacity_ah": 320.0,
            "soc_percent": round(soc, 1),
            "cell_volts_v": cells,
            "cell_temp_c": 18,
            "bms_temp_c": 20,
            "charge_state": "charging" if i_batt > 0 else "discharging",
        })
        await asyncio.sleep(2)


def seed_demo_history(db: "History") -> None:
    """Fill 7 days of plausible history so the charts have something to show."""
    now = time.time()
    soc = 75.0
    rows = []
    t = now - 7 * 86400
    yield_today = 0.0
    last_day = None
    cloud = 1.0
    while t < now:
        dt = datetime.fromtimestamp(t)
        if dt.date() != last_day:
            yield_today, last_day = 0.0, dt.date()
            cloud = random.uniform(0.3, 1.0)
        h = dt.hour + dt.minute / 60
        sun = max(0.0, math.sin((h - 7.5) / 10 * math.pi))
        solar_w = 185 * sun * cloud
        load_w = 72 + random.uniform(-6, 20)
        v = 13.1 + soc / 100 * 0.35
        ac_on = demo_charger_on(h)
        ac_a = (min(15.0, load_w / v + 8) if soc < 99 else load_w / v) if ac_on else 0.0
        batt_a = solar_w / v + ac_a - load_w / v
        soc = max(5.0, min(100.0, soc + batt_a * 300 / 3600 / 320 * 100))
        yield_today += solar_w * 300 / 3600 / 1000
        rows.append((int(t), round(soc, 1), round(v, 3), round(batt_a, 2), round(solar_w, 1),
                     round(yield_today, 3), round(ac_a, 2) if ac_on else None, round(load_w, 1),
                     round(v / 4 - 0.004, 3), round(v / 4 + 0.004, 3), 18.0, 24.0))
        t += 300
    db.insert_many(rows)


# --------------------------------------------------------------------------
# History (SQLite)
# --------------------------------------------------------------------------

COLUMNS = ["ts", "soc", "batt_v", "batt_a", "solar_w", "solar_yield_kwh", "ac_a",
           "load_w", "cell_min", "cell_max", "batt_temp_c", "inv_va"]


HISTORY_VERSION = 1  # 1: solar_yield_kwh in kWh; 1.0.0 to 1.2.0 kept Wh there


class History:
    def __init__(self, path: Path) -> None:
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS samples (" + ", ".join(
                f"{c} {'INTEGER PRIMARY KEY' if c == 'ts' else 'REAL'}" for c in COLUMNS) + ")")
        if self.conn.execute("PRAGMA user_version").fetchone()[0] < 1:
            n = self.conn.execute("UPDATE samples SET solar_yield_kwh = solar_yield_kwh / 1000.0 "
                                  "WHERE solar_yield_kwh IS NOT NULL").rowcount
            if n:
                log.info("History: the day's solar yield was kept in Wh under a kWh label; "
                         "%d samples converted to kWh", n)
        self.conn.execute(f"PRAGMA user_version = {HISTORY_VERSION}")
        self.conn.commit()
        self.lock = threading.Lock()

    def insert_many(self, rows: list[tuple]) -> None:
        with self.lock:
            self.conn.executemany(
                f"INSERT OR REPLACE INTO samples VALUES ({','.join('?' * len(COLUMNS))})", rows)
            self.conn.commit()

    def record(self, state: State) -> None:
        b = state.fresh("battery") or {}
        s = state.fresh("solar") or {}
        a = state.fresh("ac_charger") or {}
        inv = state.fresh("inverter") or {}
        if not (b or s or a or inv):
            return
        d = state.derived()
        cells = b.get("cell_volts_v") or []
        self.insert_many([(
            int(time.time()), b.get("soc_percent"), b.get("voltage_v"), b.get("current_a"),
            s.get("solar_power"), s.get("yield_today"), a.get("output_current1"),
            d.get("load_w"), min(cells) if cells else None, max(cells) if cells else None,
            b.get("cell_temp_c"), inv.get("ac_apparent_power"),
        )])

    def query(self, hours: float) -> dict:
        since = int(time.time() - hours * 3600)
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM samples WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
        charger = charger_events([(r[0], r[COLUMNS.index("ac_a")]) for r in rows])
        # Thin to at most ~720 points per series for the browser
        step = max(1, len(rows) // 720)
        rows = rows[::step]
        out: dict[str, Any] = {c: [r[i] for r in rows] for i, c in enumerate(COLUMNS)}
        out["charger"] = charger
        return out

    def daily(self, days: int = 14) -> list[dict]:
        since = int(time.time() - days * 86400)
        with self.lock:
            rows = self.conn.execute(
                "SELECT date(ts, 'unixepoch', 'localtime') AS day, MAX(solar_yield_kwh), "
                "MIN(soc), MAX(soc), AVG(load_w) FROM samples WHERE ts >= ? "
                "GROUP BY day ORDER BY day", (since,)).fetchall()
        return [{"day": r[0], "solar_kwh": r[1], "soc_min": r[2], "soc_max": r[3],
                 "load_avg_w": None if r[4] is None else round(r[4], 1)} for r in rows]

    def prune(self, keep_days: int) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM samples WHERE ts < ?",
                              (int(time.time() - keep_days * 86400),))
            self.conn.commit()


HISTORY_GAP_S = 600  # samples further apart: the monitor was not running between them


def charger_events(samples: list[tuple[int, Optional[float]]]) -> list[dict]:
    """When the AC charger went silent and came back, from (ts, ac_a) samples.

    The IP22 runs from the mains, so it stops broadcasting when its power is
    cut (on this station, by a timer) and ac_a is then empty. "Disconnected"
    is placed at the last sample that had it, "connected" at the first one.
    Across a gap in the history nothing is said: the monitor was not running.
    """
    events: list[dict] = []
    prev_ts: Optional[int] = None
    prev_on: Optional[bool] = None
    for ts, ac in samples:
        on = ac is not None
        if prev_ts is not None and ts - prev_ts > HISTORY_GAP_S:
            prev_on = None
        if prev_on is not None and on != prev_on:
            events.append({"ts": ts if on else prev_ts, "on": on})
        prev_ts, prev_on = ts, on
    return events


async def run_history(cfg: dict, state: State, db: History) -> None:
    interval = int(cfg["history_interval_seconds"])
    while True:
        await asyncio.sleep(interval)
        try:
            db.record(state)
            if int(time.time()) % 86400 < interval:
                db.prune(int(cfg["history_keep_days"]))
        except Exception as e:
            log.error("History write failed: %s", e)


# --------------------------------------------------------------------------
# Alerts and low-battery shutdown
# --------------------------------------------------------------------------

def send_ntfy(topic: str, title: str, message: str) -> None:
    if not topic:
        return
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{topic}", data=message.encode("utf-8"),
            headers={"Title": title, "Tags": "battery"})
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        log.warning("ntfy alert not sent (%s); internet may be down", e)


def evaluate_alerts(cfg: dict, state: State) -> dict[str, str]:
    a = cfg["alerts"]
    active: dict[str, str] = {}
    stale_s = a["stale_minutes"] * 60
    for key, dev in list(state.devices.items()):
        if dev.role == "ac_charger" and not a.get("charger_silent_alert"):
            continue  # its mains power is switched off on purpose; the charts mark it
        age = dev.age()
        if age is not None and age > stale_s:
            active[f"stale_{key}"] = f"No data from {dev.name} for {int(age // 60)} min"
    b = state.fresh("battery")
    if b:
        if b["soc_percent"] <= a["low_soc_percent"]:
            active["low_soc"] = f"Battery at {b['soc_percent']:.0f}% ({b['voltage_v']:.2f} V)"
        if b.get("cell_temp_c") is not None and b["cell_temp_c"] <= a["cold_battery_c"]:
            active["cold"] = (f"Battery at {b['cell_temp_c']} °C; charging stops "
                              f"below 0 °C")
        spread = state.derived().get("cell_spread_v")
        if spread is not None and spread >= a["cell_spread_v"] and b["voltage_v"] >= 13.6:
            active["cells"] = f"Cell spread {spread * 1000:.0f} mV at {b['voltage_v']:.2f} V"
    for role in ("solar", "ac_charger"):
        v = state.fresh(role)
        if v and v.get("charger_error") not in (None, "no_error"):
            active[f"err_{role}"] = f"{role.replace('_', ' ')} error: {v['charger_error']}"
    inv = state.fresh("inverter")
    if inv and inv.get("alarm") not in (None, 0):
        active["inverter_alarm"] = f"Inverter alarm code {inv['alarm']}"
    return active


async def run_watchdog(cfg: dict, state: State, demo: bool) -> None:
    a = cfg["alerts"]
    sd = cfg["shutdown"]
    last_sent: dict[str, float] = {}
    low_since: Optional[float] = None
    fired = False
    await asyncio.sleep(30)
    while True:
        active = evaluate_alerts(cfg, state)
        with state.lock:
            state.alerts_active = active
        for k, msg in active.items():
            if time.time() - last_sent.get(k, 0) >= a["repeat_minutes"] * 60:
                last_sent[k] = time.time()
                log.warning("ALERT: %s", msg)
                await asyncio.to_thread(send_ntfy, a["ntfy_topic"], "KK4ODA station", msg)
        for k in list(last_sent):
            if k not in active:
                del last_sent[k]

        # Low-battery shutdown: SOC low, voltage confirms it, battery discharging,
        # condition held for confirm_seconds. Fires once.
        b = state.fresh("battery", max_age=60)
        if not sd["enabled"] or demo:
            state.shutdown_status = "disabled" if not sd["enabled"] else "demo (disabled)"
        elif fired:
            pass
        elif (b and b["soc_percent"] <= sd["soc_percent"]
              and b["voltage_v"] <= sd["max_voltage"] and b["current_a"] < 0):
            low_since = low_since or time.time()
            held = time.time() - low_since
            state.shutdown_status = f"low battery, shutdown in {max(0, sd['confirm_seconds'] - held):.0f} s"
            if held >= sd["confirm_seconds"]:
                fired = True
                msg = (f"Battery at {b['soc_percent']:.0f}% ({b['voltage_v']:.2f} V). "
                       "Shutting down the station PC.")
                log.critical(msg)
                await asyncio.to_thread(send_ntfy, a["ntfy_topic"], "KK4ODA station SHUTDOWN", msg)
                if sd["dry_run"]:
                    state.shutdown_status = "dry run: shutdown would have run"
                else:
                    state.shutdown_status = "shutting down"
                    subprocess.run(["shutdown", "/s", "/t", "60", "/c", msg], check=False)
        else:
            low_since = None
            state.shutdown_status = f"armed at {sd['soc_percent']}%"
        await asyncio.sleep(10)


# --------------------------------------------------------------------------
# Updates from GitHub releases
# --------------------------------------------------------------------------

CHECK_EVERY_S = 6 * 3600
RESULT_SHOWN_S = 24 * 3600


class Updates:
    """What the dashboard says about new versions, and getting one ready.

    The monitor downloads and checks a release, unpacks it beside the
    installed files, and exits with updater.EXIT_UPDATE. Its supervisor then
    installs it, starts the new version, and puts the old one back if the
    new one stops within a minute and a half.
    """

    def __init__(self, cfg: dict, demo: bool) -> None:
        self.auto_check = bool(cfg["updates"].get("check", True)) and not demo
        self.url = updater.releases_url(cfg["updates"].get("releases_url"))
        self.supervised = os.environ.get(SUPERVISED_ENV) == "1" and not demo
        self.latest: Optional[updater.Release] = None
        self.checked: Optional[float] = None
        self.check_error = ""
        self.status = ""   # what an install is doing now
        self.error = ""    # why the last install stopped short
        self.busy = False
        self.request_exit = lambda code: None

    def available(self) -> bool:
        return bool(self.latest and updater.is_newer(self.latest.version, VERSION))

    def snapshot(self) -> dict:
        last = updater.read_result(HERE)
        if last and time.time() - float(last.get("at") or 0) > RESULT_SHOWN_S:
            last = None
        return {
            "current": VERSION,
            "latest": self.latest.version if self.latest else None,
            "available": self.available(),
            "page": self.latest.page_url if self.latest else None,
            "checked": self.checked,
            "check_error": self.check_error,
            "can_install": self.supervised,
            "status": self.status,
            "error": self.error,
            "last": last,
            # A station updated from 1.1.0 runs on Python until add_to_startup.bat
            # is run once; the dashboard says so.
            "runs": "exe" if FROZEN else "python",
            "exe_here": (HERE / updater.GUI_EXE).is_file(),
        }

    async def check(self) -> None:
        try:
            self.latest = await asyncio.to_thread(updater.latest_release, self.url)
            self.check_error = ""
            if self.available():
                log.info("Version %s is available (this is %s)", self.latest.version, VERSION)
        except Exception as e:  # offline, GitHub busy, ...
            self.check_error = str(e) or type(e).__name__
            log.info("Could not check for updates: %s", self.check_error)
        self.checked = time.time()

    async def run(self) -> None:
        if not self.auto_check:
            return
        await asyncio.sleep(20)
        while True:
            await self.check()
            await asyncio.sleep(CHECK_EVERY_S)

    def refusal(self) -> Optional[str]:
        if not self.supervised:
            return ("this monitor was started on its own; close it, then run update.bat "
                    "or start it with run_monitor.bat")
        if self.busy:
            return "an update is already under way"
        if not self.available():
            return "no newer version is known; check for updates first"
        return None

    async def install(self) -> None:
        release = self.latest
        assert release is not None
        self.busy, self.error, self.status = True, "", "downloading"

        def progress(got: int, size: int) -> None:
            if size:
                self.status = f"downloading {100 * got // size}%"

        try:
            path = await asyncio.to_thread(
                updater.download, release, HERE / updater.UPDATE_DIR, progress)
            self.status = "checking the download"
            await asyncio.to_thread(updater.stage, path, HERE, release.version)
            path.unlink(missing_ok=True)
        except Exception as e:
            self.busy, self.status = False, ""
            self.error = f"could not get {release.version}: {e}"
            log.error("Update: %s", self.error)
            return
        self.status = "restarting"
        updater.note(HERE, f"{release.version} downloaded and checked; restarting to install it")
        await asyncio.sleep(2)  # the page sees "restarting" before the monitor goes
        self.request_exit(updater.EXIT_UPDATE)


# --------------------------------------------------------------------------
# Web server
# --------------------------------------------------------------------------

def make_app(state: State, db: History, updates: Updates) -> "web.Application":
    from aiohttp import web

    app = web.Application()
    background: set[asyncio.Task] = set()

    def from_page(request) -> bool:
        # The dashboard sends this header. A page on another site cannot
        # send it without the browser asking first, which this server
        # refuses, so no other site can start an update.
        return request.headers.get("X-Station-Monitor") == "1"

    async def index(_):
        return web.FileResponse(DASHBOARD_PATH, headers={"Cache-Control": "no-cache"})

    async def api_state(_):
        snap = state.snapshot()
        snap["version"] = VERSION
        snap["update"] = updates.snapshot()
        return web.json_response(snap)

    async def api_history(request):
        hours = min(24 * 31, max(1.0, float(request.query.get("hours", 24))))
        return web.json_response(await asyncio.to_thread(db.query, hours))

    async def api_daily(request):
        days = min(400, max(1, int(request.query.get("days", 14))))
        return web.json_response(await asyncio.to_thread(db.daily, days))

    async def api_update_check(request):
        if not from_page(request):
            return web.json_response({"error": "missing X-Station-Monitor header"}, status=403)
        await updates.check()
        return web.json_response(updates.snapshot())

    async def api_update_install(request):
        if not from_page(request):
            return web.json_response({"error": "missing X-Station-Monitor header"}, status=403)
        why = updates.refusal()
        if why:
            return web.json_response({"error": why}, status=409)
        updates.busy = True
        task = asyncio.create_task(updates.install())
        background.add(task)
        task.add_done_callback(background.discard)
        return web.json_response(updates.snapshot(), status=202)

    async def api_update_dismiss(request):
        if not from_page(request):
            return web.json_response({"error": "missing X-Station-Monitor header"}, status=403)
        updater.dismiss_result(HERE)
        return web.json_response(updates.snapshot())

    app.router.add_get("/", index)
    app.router.add_get("/api/state", api_state)
    app.router.add_get("/api/history", api_history)
    app.router.add_get("/api/daily", api_daily)
    app.router.add_post("/api/update/check", api_update_check)
    app.router.add_post("/api/update/install", api_update_install)
    app.router.add_post("/api/update/dismiss", api_update_dismiss)
    return app


def local_host(cfg: dict) -> str:
    host = str(cfg.get("listen_host") or "")
    return "127.0.0.1" if host in ("", "0.0.0.0", "::") else host


def monitor_state(host: str, port: int, timeout: float = 3) -> Optional[dict]:
    """/api/state from a monitor answering at host:port, or None."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/state", timeout=timeout) as r:
            data = json.load(r)
    except Exception:
        return None
    return data if isinstance(data, dict) and "devices" in data else None


def open_dashboard(port: int) -> None:
    import webbrowser
    webbrowser.open(f"http://localhost:{port}")


async def start_dashboard(runner, cfg: dict, open_browser: bool,
                          quiet: bool = False) -> Optional[bool]:
    """Serve the dashboard. True when serving, False when another program
    holds the port, None when another copy of the monitor does."""
    from aiohttp import web

    port = int(cfg["listen_port"])
    site = web.TCPSite(runner, cfg["listen_host"], port)
    try:
        await site.start()
    except OSError as e:
        await site.stop()
        other = await asyncio.to_thread(monitor_state, local_host(cfg), port)
        if other is not None:
            log.critical("The monitor (version %s) is already running at http://localhost:%s; "
                         "this copy stops.", other.get("version", "1.0.0"), port)
            if open_browser:
                open_dashboard(port)
            return None
        if not quiet:
            log.error("Port %s is in use by another program (%s). The monitor keeps watching "
                      "the battery without its dashboard and tries the port again every "
                      "minute. Set \"listen_port\" in config.json to a free port.", port, e)
        return False
    log.info("Dashboard at http://localhost:%s", port)
    if open_browser:
        open_dashboard(port)
    return True


async def retry_dashboard(runner, cfg: dict) -> None:
    while not await start_dashboard(runner, cfg, False, quiet=True):
        await asyncio.sleep(60)


# --------------------------------------------------------------------------
# Discovery helper
# --------------------------------------------------------------------------

async def discover(seconds: float = 20.0) -> None:
    from bleak import BleakScanner

    print(f"Scanning for {seconds:.0f} s. Close VictronConnect and the LiTime app first.\n")
    found: dict[str, tuple[str, str, int]] = {}

    def on_adv(device, adv):
        name = device.name or adv.local_name or ""
        kind = ""
        mdata = adv.manufacturer_data.get(0x02E1)
        if mdata is not None:
            kind = "Victron, Instant Readout ON" if mdata.startswith(b"\x10") else "Victron, Instant Readout OFF"
        elif any(s in name.lower() for s in ("litime", "li-time", "l-", "battery")) or \
                "0000ffe0-0000-1000-8000-00805f9b34fb" in [u.lower() for u in adv.service_uuids]:
            kind = "Possible LiTime battery"
        if kind:
            found[device.address] = (name or "(no name)", kind, adv.rssi)

    scanner = BleakScanner(detection_callback=on_adv)
    await scanner.start()
    await asyncio.sleep(seconds)
    await scanner.stop()
    if not found:
        print("Nothing found. Check that Bluetooth is on and you are within about 30 ft.")
    for addr, (name, kind, rssi) in sorted(found.items(), key=lambda x: x[1][1]):
        print(f"{addr}   {name:<28} {kind:<30} {rssi} dBm")
    print("\nCopy the addresses into config.json. Victron encryption keys are in "
          "VictronConnect > device > gear > Product info > Instant readout details > Show.")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def setup_logging() -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=2_000_000, backupCount=3)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(fh)
    root.addHandler(sh)
    for noisy in ("bleak", "litime_ble", "aiohttp.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


async def main(mode: str, open_browser: bool = False) -> int:
    from aiohttp import web

    cfg = load_config()
    state = State()
    demo = mode == "demo"
    if demo:
        (HERE / "demo_history.db").unlink(missing_ok=True)
    db = History(HERE / "demo_history.db" if demo else DB_PATH)
    if demo:
        seed_demo_history(db)

    stopping = asyncio.Event()
    exit_code = 0

    def request_exit(code: int) -> None:
        nonlocal exit_code
        exit_code = code
        stopping.set()

    updates = Updates(cfg, demo)
    updates.request_exit = request_exit

    runner = web.AppRunner(make_app(state, db, updates), shutdown_timeout=5)
    await runner.setup()
    serving = await start_dashboard(runner, cfg, open_browser)
    if serving is None:
        await runner.cleanup()
        if not demo:
            say_running(time.time(), other_copy=True)
        return updater.EXIT_ALREADY_RUNNING

    tasks = [
        asyncio.create_task(run_history(cfg, state, db)),
        asyncio.create_task(run_watchdog(cfg, state, demo)),
        asyncio.create_task(updates.run()),
    ]
    if not serving:
        tasks.append(asyncio.create_task(retry_dashboard(runner, cfg)))
    if not demo:
        tasks.append(asyncio.create_task(announce_running()))
    if demo:
        tasks.append(asyncio.create_task(run_demo(state)))
    else:
        tasks.append(asyncio.create_task(run_victron(cfg, state)))
        tasks.append(asyncio.create_task(run_litime(cfg, state)))
        if cfg["vedirect_inverter"]["enabled"]:
            threading.Thread(target=vedirect_thread, args=(cfg, state), daemon=True).start()

    # Run until asked to stop or until a task fails. A reader with nothing
    # configured returns at once; that is not a failure.
    stop_wait = asyncio.create_task(stopping.wait())
    pending: set[asyncio.Task] = set(tasks) | {stop_wait}
    try:
        while True:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            if stop_wait in done:
                break
            failed = [t for t in done if not t.cancelled() and t.exception()]
            if failed:
                log.error("A part of the monitor failed; stopping so it can be started again",
                          exc_info=failed[0].exception())
                exit_code = 1
                break
    finally:
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await runner.cleanup()
    return exit_code


def say_running(started: float, other_copy: bool = False) -> None:
    try:
        updater.write_json(HERE / updater.UPDATE_DIR / updater.RUNNING, {
            "version": VERSION, "pid": os.getpid(), "started": started, "beat": time.time(),
            "other_copy": other_copy})
    except OSError:
        pass


async def announce_running() -> None:
    """For an update's installer, which watches that a new version keeps
    running before it lets the old one go: the version and a heartbeat,
    through the monitor's first minutes."""
    started = time.time()
    while time.time() - started <= 2 * updater.TRIAL_UP_S:
        say_running(started)
        await asyncio.sleep(5)
    say_running(started)


def run_monitor(mode: str, open_browser: bool) -> int:
    setup_logging()
    log.info("Station Monitor %s starting%s", VERSION, " (demo)" if mode == "demo" else "")
    try:
        return asyncio.run(main(mode, open_browser))
    except KeyboardInterrupt:
        return 0
    except Exception:
        log.exception("The monitor stopped on an error")
        return 1


# --------------------------------------------------------------------------
# Supervisor: keeps the monitor running and installs updates
# --------------------------------------------------------------------------

RESTART_DELAYS_S = (10, 30, 60, 120, 300)
UPDATE_TRIAL_S = 90  # a new version that stops this soon is rolled back


def supervise(open_browser: bool) -> int:
    """Run the monitor as a child process and start it again if it stops.

    This is what the startup task and run_monitor.bat run. Between runs it
    installs an update the monitor staged; its own code stays loaded until
    it is started again, so what it does between runs is kept simple.
    """
    updater.trim_log(HERE)
    updater.cleanup(HERE)
    updater.write_json(HERE / updater.UPDATE_DIR / updater.SUPERVISOR, {
        "pid": os.getpid(), "version": VERSION, "at": time.time(), "exe": sys.executable})
    # How an update starts the monitor again: as it was started.
    restart = ("console" if Path(sys.executable).name.lower() == updater.CONSOLE_EXE.lower()
               else "hidden")
    env = dict(os.environ)
    env[SUPERVISED_ENV] = "1"
    first, failures, trial = True, 0, False
    while True:
        cmd = ([sys.executable, "run"] if FROZEN
               else [sys.executable, str(HERE / "station_monitor.py"), "run"])
        if first and open_browser:
            cmd.append("--open")
        first = False
        started = time.monotonic()
        child = subprocess.Popen(cmd, cwd=HERE, env=env)
        try:
            while True:
                try:
                    code = child.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    continue
        except KeyboardInterrupt:
            try:
                child.wait(timeout=15)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                child.kill()
            return 0
        ran = time.monotonic() - started

        if code == updater.EXIT_UPDATE:
            updater.note(HERE, "the monitor stopped to be updated")
            failures = 0
            if FROZEN:
                # This exe cannot be replaced while it runs: the new version's
                # own installer takes over, and this supervisor stops.
                if updater.hand_over(HERE, restart):
                    return 0
                continue
            trial = updater.run_staged_apply(HERE)
            continue
        if trial and code not in (0, updater.EXIT_ALREADY_RUNNING) and ran < UPDATE_TRIAL_S:
            updater.rollback(HERE, f"stopped {ran:.0f} s after it started (exit code {code})")
            trial = False
            continue
        trial = False
        if code == updater.EXIT_ALREADY_RUNNING:
            updater.note(HERE, "another copy of the monitor is running; this one stops")
            return code
        if code == 0:
            return 0
        failures = failures + 1 if ran < 600 else 1
        delay = RESTART_DELAYS_S[min(failures, len(RESTART_DELAYS_S)) - 1]
        updater.note(HERE, f"the monitor stopped (exit code {code}) after {ran:.0f} s; "
                           f"starting it again in {delay} s")
        time.sleep(delay)


# --------------------------------------------------------------------------
# update.bat: check for a new version and install it
# --------------------------------------------------------------------------

def _post(host: str, port: int, path: str) -> tuple[int, dict]:
    req = urllib.request.Request(f"http://{host}:{port}{path}", data=b"", method="POST",
                                 headers={"X-Station-Monitor": "1"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except ValueError:
            return e.code, {}


def startup_task_exists() -> bool:
    if os.name != "nt":
        return False
    done = subprocess.run(["schtasks", "/query", "/tn", STARTUP_TASK],
                          capture_output=True, creationflags=updater._no_window())
    return done.returncode == 0


def update_command(assume_yes: bool) -> int:
    cfg = load_config()
    host, port = local_host(cfg), int(cfg["listen_port"])
    print(f"Station Monitor {VERSION} in {HERE}")
    running = monitor_state(host, port)
    if running is not None and "update" not in running:
        print("A monitor from before updates were built in is running. Close it "
              "(remove_from_startup.bat ends it), then run update.bat again.")
        return 1

    print("Checking GitHub for a newer version...")
    try:
        release = updater.latest_release(updater.releases_url(cfg["updates"].get("releases_url")))
    except Exception as e:
        print(f"Could not reach GitHub: {e}")
        return 1
    current = running["version"] if running else VERSION
    if release is None or not updater.is_newer(release.version, current):
        print(f"This is the newest version ({current}).")
        return 0
    print(f"Version {release.version} is available. What is new: {release.page_url}")
    if not assume_yes:
        try:
            answer = input("Install it now? [Y/n] ").strip().lower()
        except EOFError:
            answer = "n"
        if answer not in ("", "y", "yes"):
            return 0

    if running is not None:
        return update_running_monitor(host, port, release.version)

    def progress(got: int, size: int) -> None:
        if size:
            print(f"\rDownloading {100 * got // size}%", end="", flush=True)

    try:
        path = updater.download(release, HERE / updater.UPDATE_DIR, progress)
        print()
        updater.stage(path, HERE, release.version)
        path.unlink(missing_ok=True)
    except Exception as e:
        print(f"\nCould not get {release.version}: {e}")
        return 1
    if FROZEN:
        # This exe cannot replace itself while it runs. update.bat runs the
        # staged release's installer once this program has stopped.
        if os.environ.get(FROM_UPDATE_BAT_ENV) == "1":
            print(f"Installing {release.version}...")
            return updater.EXIT_UPDATE
        if not updater.hand_over(HERE, "task"):
            print(f"The update did not start: {(updater.read_result(HERE) or {}).get('message')}")
            return 1
        print(f"{release.version} is being installed in the background; update.log says when "
              f"it is done.")
        return 0
    if not updater.run_staged_apply(HERE, echo=True):
        result = updater.read_result(HERE) or {}
        print(f"The update did not install: {result.get('message', 'see update.log')}")
        return 1
    if startup_task_exists():
        subprocess.run(["schtasks", "/run", "/tn", STARTUP_TASK], capture_output=True)
        print(f"Updated to {release.version}. The monitor is starting: http://localhost:{port}")
    else:
        print(f"Updated to {release.version}. Start it with run_monitor.bat.")
    return 0


def update_running_monitor(host: str, port: int, version: str) -> int:
    status, body = _post(host, port, "/api/update/check")
    status, body = _post(host, port, "/api/update/install")
    if status != 202:
        print(f"The monitor did not start the update: {body.get('error', status)}")
        return 1
    print("The running monitor is downloading the update; it restarts by itself.")
    said = ""
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(2)
        state = monitor_state(host, port)
        if state is None:
            line = "restarting..."
        else:
            u = state.get("update") or {}
            if state.get("version") == version:
                print(f"Updated to {version}. The monitor is running again: "
                      f"http://localhost:{port}")
                return 0
            if u.get("error"):
                print(f"The update stopped: {u['error']}")
                return 1
            last = u.get("last") or {}
            if last.get("to") == version and not last.get("ok"):
                print(f"The update did not install: {last.get('message')}")
                return 1
            line = u.get("status") or "waiting..."
        if line != said:
            print(line)
            said = line
    print("The monitor has not come back with the new version after 10 minutes; "
          "see update.log and station_monitor.log.")
    return 1


STARTUP_TASK = updater.STARTUP_TASK
FROM_UPDATE_BAT_ENV = "STATION_MONITOR_UPDATE_BAT"  # update.bat installs what `update` stages


def selftest() -> int:
    """For the build: everything the monitor loads only when it needs it is
    in the exe. Bluetooth itself may be missing (the build machine has none)."""
    import aiohttp.web  # noqa: F401
    import bleak
    import litime_ble
    import serial  # noqa: F401
    import victron_ble.devices
    from Crypto.Cipher import AES  # noqa: F401  (victron_ble decrypts with it)
    assert hasattr(litime_ble, "BatteryClient") and hasattr(victron_ble.devices,
                                                             "detect_device_type")
    if os.name == "nt":
        import bleak.backends.winrt.client  # noqa: F401
        import bleak.backends.winrt.scanner  # noqa: F401

    async def scan() -> None:
        scanner = bleak.BleakScanner(lambda device, adv: None)
        await scanner.start()
        await asyncio.sleep(1)
        await scanner.stop()

    try:
        asyncio.run(scan())
        print("Bluetooth: scanning works")
    except ImportError:
        raise
    except Exception as e:
        print(f"Bluetooth: {type(e).__name__}: {e} (no adapter on this machine is fine)")
    page = (HERE / "dashboard.html").is_file()
    print(f"dashboard.html: {'found' if page else 'missing'} in {HERE}")
    print(f"selftest of {VERSION}: {'ok' if page else 'failed'}")
    return 0 if page else 1


def cli(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a for a in argv[1:] if a.startswith("--")}
    command = args[0].lower() if args else "start"
    open_browser = "--open" in flags or (FROZEN and not args)  # the exe was double-clicked
    if command in ("apply", "rollback"):  # the installer, for StationMonitorConsole.exe
        return updater.main(argv[1:])
    if command == "selftest":
        return selftest()
    if command == "start":
        try:
            return supervise(open_browser)
        except KeyboardInterrupt:
            return 0
    if command in ("run", "demo"):
        return run_monitor(command, open_browser)
    if command == "discover":
        asyncio.run(discover())
        return 0
    if command == "update":
        return update_command("--yes" in flags)
    if command == "version":
        print(VERSION)
        return 0
    if command == "url":  # also brings an older config.json up to date
        print(f"http://localhost:{int(load_config()['listen_port'])}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(cli(sys.argv))
