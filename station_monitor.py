"""
KK4ODA Station Power Monitor

Reads, over Bluetooth on a Windows 11 PC:
  * Victron SmartSolar MPPT 100/30      (Victron "Instant Readout" broadcasts)
  * Victron Blue Smart IP22 12/15        (Victron "Instant Readout" broadcasts)
  * Victron inverter                     (Instant Readout, or a VE.Direct USB cable)
  * LiTime 12V 320Ah Mini battery        (LiTime BMS over a Bluetooth connection)

It serves a live dashboard at http://localhost:8080, keeps a history in
SQLite, sends optional phone alerts through ntfy.sh, and can shut the PC
down cleanly when the battery runs low.

Usage:
  python station_monitor.py            run the monitor (reads config.json)
  python station_monitor.py discover   list nearby Victron and LiTime devices
  python station_monitor.py demo       run with simulated data (no Bluetooth)
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import logging.handlers
import math
import random
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from aiohttp import web

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
DB_PATH = HERE / "station_history.db"
LOG_PATH = HERE / "station_monitor.log"
DASHBOARD_PATH = HERE / "dashboard.html"

log = logging.getLogger("station")

DEFAULT_CONFIG: dict[str, Any] = {
    "listen_host": "0.0.0.0",
    "listen_port": 8080,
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
    },
    "shutdown": {
        "enabled": True,
        "dry_run": False,
        "soc_percent": 15,
        "max_voltage": 13.1,
        "confirm_seconds": 120,
    },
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
    if not CONFIG_PATH.exists():
        log.warning("config.json not found; using defaults (no devices configured)")
        return dict(DEFAULT_CONFIG)
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        user = json.load(f)
    return deep_merge(DEFAULT_CONFIG, user)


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
        state.update(addr, role, names[addr], values, rssi=adv.rssi)

    while True:
        try:
            scanner = BleakScanner(detection_callback=on_adv)
            await scanner.start()
            log.info("Victron scanner running for %d device(s)", len(keys))
            while True:
                await asyncio.sleep(60)
        except asyncio.CancelledError:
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
    while True:
        client = BatteryClient(address=address)
        try:
            await client.connect()
            log.info("Connected to LiTime battery %s", address)
            backoff = 10.0
            while True:
                status = await client.read_once_async()
                values = status.to_dict()
                values["charge_state"] = to_plain(values.get("charge_state"))
                if not valid_battery(values):
                    log.warning("Discarded implausible battery reading: %s", values)
                else:
                    state.update("litime", "battery", "LiTime 320Ah", values)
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

async def run_demo(state: State) -> None:
    soc = 72.0
    yield_today = 0.0
    ac_on = False
    while True:
        h = datetime.now().hour + datetime.now().minute / 60
        sun = max(0.0, math.sin((h - 7.5) / 10 * math.pi))
        solar_w = round(185 * sun * random.uniform(0.85, 1.0), 1)
        v = 13.1 + soc / 100 * 0.35 + (0.4 if solar_w > 20 else 0)
        i_solar = solar_w / v
        load_w = 38 + random.uniform(-4, 25)
        if soc < 73 and solar_w < 20:
            ac_on = True
        elif soc > 75 or solar_w > 40:
            ac_on = False
        i_ac = min(15.0, load_w / v + 1.5) if ac_on else 0.0
        ac_state = "bulk" if ac_on else "storage"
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
    ac_on = False
    cloud = 1.0
    while t < now:
        dt = datetime.fromtimestamp(t)
        if dt.date() != last_day:
            yield_today, last_day = 0.0, dt.date()
            cloud = random.uniform(0.3, 1.0)
        h = dt.hour + dt.minute / 60
        sun = max(0.0, math.sin((h - 7.5) / 10 * math.pi))
        solar_w = 185 * sun * cloud
        load_w = 40 + random.uniform(-5, 20)
        v = 13.1 + soc / 100 * 0.35
        if soc < 73 and solar_w < 20:
            ac_on = True
        elif soc > 75 or solar_w > 40:
            ac_on = False
        ac_a = min(15.0, load_w / v + 1.5) if ac_on else 0.0
        batt_a = solar_w / v + ac_a - load_w / v
        soc = max(5.0, min(100.0, soc + batt_a * 300 / 3600 / 320 * 100))
        yield_today += solar_w * 300 / 3600 / 1000
        rows.append((int(t), round(soc, 1), round(v, 3), round(batt_a, 2), round(solar_w, 1),
                     round(yield_today, 3), round(ac_a, 2), round(load_w, 1),
                     round(v / 4 - 0.004, 3), round(v / 4 + 0.004, 3), 18.0, 24.0))
        t += 300
    db.insert_many(rows)


# --------------------------------------------------------------------------
# History (SQLite)
# --------------------------------------------------------------------------

COLUMNS = ["ts", "soc", "batt_v", "batt_a", "solar_w", "solar_yield_kwh", "ac_a",
           "load_w", "cell_min", "cell_max", "batt_temp_c", "inv_va"]


class History:
    def __init__(self, path: Path) -> None:
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS samples (" + ", ".join(
                f"{c} {'INTEGER PRIMARY KEY' if c == 'ts' else 'REAL'}" for c in COLUMNS) + ")")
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
        # Thin to at most ~720 points per series for the browser
        step = max(1, len(rows) // 720)
        rows = rows[::step]
        return {c: [r[i] for r in rows] for i, c in enumerate(COLUMNS)}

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
# Web server
# --------------------------------------------------------------------------

def make_app(state: State, db: History) -> web.Application:
    app = web.Application()

    async def index(_):
        return web.FileResponse(DASHBOARD_PATH)

    async def api_state(_):
        return web.json_response(state.snapshot())

    async def api_history(request):
        hours = min(24 * 31, max(1.0, float(request.query.get("hours", 24))))
        return web.json_response(await asyncio.to_thread(db.query, hours))

    async def api_daily(request):
        days = min(400, max(1, int(request.query.get("days", 14))))
        return web.json_response(await asyncio.to_thread(db.daily, days))

    app.router.add_get("/", index)
    app.router.add_get("/api/state", api_state)
    app.router.add_get("/api/history", api_history)
    app.router.add_get("/api/daily", api_daily)
    return app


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


async def main(mode: str) -> None:
    cfg = load_config()
    state = State()
    demo = mode == "demo"
    if demo:
        (HERE / "demo_history.db").unlink(missing_ok=True)
    db = History(HERE / "demo_history.db" if demo else DB_PATH)
    if demo:
        seed_demo_history(db)

    runner = web.AppRunner(make_app(state, db))
    await runner.setup()
    site = web.TCPSite(runner, cfg["listen_host"], int(cfg["listen_port"]))
    try:
        await site.start()
    except OSError as e:
        log.critical("Port %s is in use (is the monitor already running?): %s",
                     cfg["listen_port"], e)
        return
    log.info("Dashboard at http://localhost:%s", cfg["listen_port"])

    tasks = [
        asyncio.create_task(run_history(cfg, state, db)),
        asyncio.create_task(run_watchdog(cfg, state, demo)),
    ]
    if demo:
        tasks.append(asyncio.create_task(run_demo(state)))
    else:
        tasks.append(asyncio.create_task(run_victron(cfg, state)))
        tasks.append(asyncio.create_task(run_litime(cfg, state)))
        if cfg["vedirect_inverter"]["enabled"]:
            threading.Thread(target=vedirect_thread, args=(cfg, state), daemon=True).start()
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    arg = sys.argv[1].lower() if len(sys.argv) > 1 else "run"
    if arg == "discover":
        asyncio.run(discover())
    elif arg in ("run", "demo"):
        setup_logging()
        try:
            asyncio.run(main(arg))
        except KeyboardInterrupt:
            pass
    else:
        print(__doc__)
