"""Shared test builders. Kept as plain functions so the core tests need no fixtures beyond tmp_path."""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path
from typing import Any

from smartdesk import db
from smartdesk.settings import Contract, load_contract
from smartdesk.tracker import Tracker

T0 = 1_780_000_000.0  # a fixed start time; tests move it forward by hand

BASE: dict[str, Any] = {
    "device_id": "desk-01",
    "boot_id": 111,
    "seq": 1,
    "uptime_s": 10,
    "readings": {"temp_c": 22.0, "humidity_pct": 50.0, "noise_db_est": 31.0, "distance_cm": 40.0, "present": True},
    "health": {"dht": "ok", "ultrasonic": "ok", "noise": "ok"},
    "alerts": [],
    "timer": {"state": "ready", "remaining_s": 1500, "planned_s": 1500, "session_no": 0},
    "alarm_active": False,
    "settings_version": 1,
}


def report(seq: int, state: str = "running", session_no: int = 1, **changes: Any) -> dict[str, Any]:
    r = copy.deepcopy(BASE)
    r["seq"] = seq
    r["timer"]["state"] = state
    r["timer"]["session_no"] = session_no
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(r.get(key), dict):
            r[key].update(value)
        else:
            r[key] = value
    return r


def setup(tmp_path: Path) -> tuple[sqlite3.Connection, Contract, Tracker]:
    contract = load_contract()
    conn = db.connect(tmp_path / "desk.db", contract)
    return conn, contract, Tracker(conn, contract, "desk-01", T0)


def run(tracker: Tracker, reports: list[dict[str, Any]], start: float = T0, every: float = 3.0) -> float:
    """Feed reports at a fixed interval. Returns the time of the last one."""
    now = start
    for r in reports:
        tracker.ingest(r, now)
        now += every
    return now - every


def sessions(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM sessions ORDER BY id").fetchall()
