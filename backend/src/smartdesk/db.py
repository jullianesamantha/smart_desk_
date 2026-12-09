"""SQLite storage: settings, study sessions and error episodes. No raw readings are kept."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

from .settings import Contract, Settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    device_id TEXT NOT NULL,
    boot_id INTEGER NOT NULL,
    session_no INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    ended_at TEXT,
    ended_reason TEXT,
    planned_s INTEGER NOT NULL,
    focus_s REAL NOT NULL DEFAULT 0,
    paused_s REAL NOT NULL DEFAULT 0,
    present_s REAL NOT NULL DEFAULT 0,
    alert_s TEXT NOT NULL DEFAULT '{}',
    last_alert_before_end TEXT,
    sensor_stats TEXT NOT NULL DEFAULT '{}',
    UNIQUE (device_id, boot_id, session_no)
);
CREATE TABLE IF NOT EXISTS error_episodes (
    id INTEGER PRIMARY KEY,
    device_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    boot_id INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_episode
    ON error_episodes (device_id, kind) WHERE ended_at IS NULL;
"""


def connect(path: Path, contract: Contract) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Autocommit; every caller holds the app lock, so one connection is shared across threads.
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO settings (id, version, data) VALUES (1, 1, ?)",
        (json.dumps(contract.defaults),),
    )
    return conn


def get_settings(conn: sqlite3.Connection, contract: Contract) -> tuple[int, Settings]:
    row = conn.execute("SELECT version, data FROM settings WHERE id = 1").fetchone()
    stored = json.loads(row["data"])
    # Keys added to defaults.json later get their default; keys removed from it are dropped.
    return row["version"], {k: stored.get(k, v) for k, v in contract.defaults.items()}


def save_settings(conn: sqlite3.Connection, data: Settings) -> int:
    conn.execute("UPDATE settings SET version = version + 1, data = ? WHERE id = 1", (json.dumps(data),))
    return conn.execute("SELECT version FROM settings WHERE id = 1").fetchone()["version"]


def backup(conn: sqlite3.Connection, folder: Path, today: date, keep: int = 7) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"desk-{today:%Y%m%d}.db"
    target = sqlite3.connect(dest)
    try:
        conn.backup(target)
    finally:
        target.close()
    for old in sorted(folder.glob("desk-*.db"))[:-keep]:
        old.unlink()
    return dest
