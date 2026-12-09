"""Turns the board's reports into live state, study sessions and error episodes.

Plain Python on purpose: no web framework here, so the rules are testable on their own.
Every method expects the caller to hold the app lock.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import db
from .settings import Contract, Settings

Report = dict[str, Any]

SENSOR_EPISODES = {"dht": "dht_failure", "ultrasonic": "ultrasonic_failure", "noise": "noise_failure"}
OFFLINE = "device_offline"
OFFLINE_AFTER_INTERVALS = 5
INTERRUPT_AFTER_S = 300
ABANDON_AFTER_S = 600
END_WINDOW_S = 120
FLUSH_EVERY_S = 30
STAT_FIELDS = ("temp_c", "humidity_pct", "noise_db_est", "distance_cm")


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def from_iso(s: str) -> float:
    return datetime.fromisoformat(s).timestamp()


@dataclass
class OpenSession:
    boot_id: int
    session_no: int
    started: float
    planned_s: int
    focus_s: float = 0.0
    paused_s: float = 0.0
    present_s: float = 0.0
    alert_s: dict[str, float] = field(default_factory=dict)
    alert_last: dict[str, float] = field(default_factory=dict)
    stats: dict[str, dict[str, float]] = field(default_factory=dict)
    paused_since: float | None = None


class Tracker:
    def __init__(self, conn: sqlite3.Connection, contract: Contract, device_id: str, now: float) -> None:
        self.conn = conn
        self.contract = contract
        self.device_id = device_id
        self.last_report: Report | None = None
        self.last_seen: float | None = None
        self.boot_id: int | None = None
        self.max_seq = 0
        self.applied_interval = float(contract.defaults["report_every_s"])
        self.open: OpenSession | None = None
        self.closed: set[tuple[int, int]] = set()
        self.last_flush = now
        self.open_kinds = {
            r["kind"]
            for r in conn.execute(
                "SELECT kind FROM error_episodes WHERE device_id = ? AND ended_at IS NULL", (device_id,)
            )
        }
        self._recover(now)

    # ----- settings and timing -----

    def settings(self) -> tuple[int, Settings]:
        return db.get_settings(self.conn, self.contract)

    def interval(self, settings: Settings) -> float:
        # Until the board confirms a new interval, allow for the slower of old and new.
        return max(self.applied_interval, float(settings["report_every_s"]))

    def is_online(self, now: float, settings: Settings) -> bool:
        return self.last_seen is not None and now - self.last_seen <= OFFLINE_AFTER_INTERVALS * self.interval(settings)

    # ----- reports -----

    def ingest(self, report: Report, now: float) -> tuple[dict[str, Any], bool]:
        """Process one validated report. Returns (reply for the board, was_duplicate)."""
        version, settings = self.settings()
        boot, seq = report["boot_id"], report["seq"]
        reply: dict[str, Any] = {"ok": True, "settings_version": version}
        if report["settings_version"] != version:
            reply["settings"] = settings
        if boot == self.boot_id and seq <= self.max_seq:
            return reply, True

        if report["settings_version"] == version:
            self.applied_interval = float(settings["report_every_s"])
        same_boot = boot == self.boot_id
        prev = self.last_report if same_boot else None
        gap = 0.0
        if prev is not None and self.last_seen is not None:
            gap = max(0.0, min(now - self.last_seen, 2 * self.interval(settings)))

        if self.open is not None and self.open.boot_id != boot:
            self._close("interrupted", self.last_seen or now)
        if self.open is not None and prev is not None:
            self._accumulate(prev, gap)
        self._transition(report, now)

        self._episode(OFFLINE, False, now, boot)
        for sensor, kind in SENSOR_EPISODES.items():
            self._episode(kind, report["health"][sensor] == "fail", now, boot)

        self.boot_id, self.max_seq = boot, seq
        self.last_report, self.last_seen = report, now
        if self.open is not None and now - self.last_flush >= FLUSH_EVERY_S:
            self._flush(now)
        return reply, False

    def tick(self, now: float) -> None:
        """Called every few seconds: offline detection and periodic flush."""
        _, settings = self.settings()
        if self.last_seen is not None and not self.is_online(now, settings):
            self._episode(OFFLINE, True, now, self.boot_id)
            if self.open is not None and now - self.last_seen > INTERRUPT_AFTER_S:
                self._close("interrupted", self.last_seen)
        if self.open is not None and now - self.last_flush >= FLUSH_EVERY_S:
            self._flush(now)

    def flush(self, now: float) -> None:
        if self.open is not None:
            self._flush(now)

    # ----- sessions -----

    def _transition(self, report: Report, now: float) -> None:
        timer = report["timer"]
        state, no = timer["state"], timer["session_no"]
        if self.open is not None and no != self.open.session_no:
            self._close("restarted", now)
        if self.open is None:
            if (
                state == "running"
                and (report["boot_id"], no) not in self.closed
                and not self._already_closed(report["boot_id"], no)
            ):
                self.open = OpenSession(report["boot_id"], no, now, timer["planned_s"])
                self._flush(now)
            return

        s = self.open
        s.planned_s = timer["planned_s"]
        for kind in report["alerts"]:
            s.alert_last[kind] = now
        if state == "finished":
            self._close("completed", now)
        elif state in ("ready", "idle"):
            self._close("reset", now)
        elif state == "paused":
            if s.paused_since is None:
                s.paused_since = now
            elif now - s.paused_since >= ABANDON_AFTER_S:
                self._close("abandoned", now)
        else:
            s.paused_since = None

    def _accumulate(self, prev: Report, gap: float) -> None:
        s = self.open
        if s is None or gap <= 0 or prev["timer"]["session_no"] != s.session_no:
            return
        state = prev["timer"]["state"]
        if state == "paused":
            s.paused_s += gap
        if state != "running":
            return
        s.focus_s += gap
        readings = prev["readings"]
        if readings["present"]:
            s.present_s += gap
        for kind in prev["alerts"]:
            s.alert_s[kind] = s.alert_s.get(kind, 0.0) + gap
        for name in STAT_FIELDS:
            v = readings[name]
            if v is None:
                continue
            st = s.stats.setdefault(name, {"min": v, "max": v, "sum": 0.0, "n": 0})
            st["min"], st["max"] = min(st["min"], v), max(st["max"], v)
            st["sum"] += v
            st["n"] += 1

    def _already_closed(self, boot: int, no: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM sessions WHERE device_id = ? AND boot_id = ? AND session_no = ? AND ended_at IS NOT NULL",
            (self.device_id, boot, no),
        ).fetchone()
        if row:
            self.closed.add((boot, no))
        return row is not None

    def _close(self, reason: str, end: float) -> None:
        s = self.open
        if s is None:
            return
        recent = {k: t for k, t in s.alert_last.items() if t >= end - END_WINDOW_S}
        last_alert = max(recent, key=lambda k: recent[k]) if recent else None
        self._flush(end, reason, last_alert)
        self.closed.add((s.boot_id, s.session_no))
        self.open = None

    def _flush(self, now: float, reason: str | None = None, last_alert: str | None = None) -> None:
        s = self.open
        if s is None:
            return
        self.conn.execute(
            """
            INSERT INTO sessions (device_id, boot_id, session_no, started_at, updated_at, ended_at,
                ended_reason, planned_s, focus_s, paused_s, present_s, alert_s, last_alert_before_end, sensor_stats)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (device_id, boot_id, session_no) DO UPDATE SET
                updated_at = excluded.updated_at, ended_at = excluded.ended_at,
                ended_reason = excluded.ended_reason, planned_s = excluded.planned_s,
                focus_s = excluded.focus_s, paused_s = excluded.paused_s, present_s = excluded.present_s,
                alert_s = excluded.alert_s, last_alert_before_end = excluded.last_alert_before_end,
                sensor_stats = excluded.sensor_stats
            WHERE sessions.ended_at IS NULL
            """,
            (
                self.device_id,
                s.boot_id,
                s.session_no,
                iso(s.started),
                iso(now),
                iso(now) if reason else None,
                reason,
                s.planned_s,
                round(s.focus_s, 1),
                round(s.paused_s, 1),
                round(s.present_s, 1),
                json.dumps({k: round(v, 1) for k, v in s.alert_s.items()}),
                last_alert,
                json.dumps(s.stats),
            ),
        )
        self.last_flush = now

    def _recover(self, now: float) -> None:
        """After a server restart: resume a session flushed in the last 5 minutes, close older ones."""
        rows = self.conn.execute(
            "SELECT * FROM sessions WHERE device_id = ? AND ended_at IS NULL ORDER BY updated_at DESC",
            (self.device_id,),
        ).fetchall()
        for i, r in enumerate(rows):
            updated = from_iso(r["updated_at"])
            if i == 0 and now - updated <= INTERRUPT_AFTER_S:
                self.open = OpenSession(
                    r["boot_id"],
                    r["session_no"],
                    from_iso(r["started_at"]),
                    r["planned_s"],
                    r["focus_s"],
                    r["paused_s"],
                    r["present_s"],
                    json.loads(r["alert_s"]),
                    {},
                    json.loads(r["sensor_stats"]),
                )
                continue
            self.conn.execute(
                "UPDATE sessions SET ended_at = ?, ended_reason = 'interrupted' WHERE id = ?",
                (r["updated_at"], r["id"]),
            )

    # ----- error episodes -----

    def _episode(self, kind: str, failing: bool, now: float, boot: int | None) -> None:
        if failing and kind not in self.open_kinds:
            self.conn.execute(
                "INSERT OR IGNORE INTO error_episodes (device_id, kind, started_at, boot_id) VALUES (?, ?, ?, ?)",
                (self.device_id, kind, iso(now), boot),
            )
            self.open_kinds.add(kind)
        elif not failing and kind in self.open_kinds:
            self.conn.execute(
                "UPDATE error_episodes SET ended_at = ? WHERE device_id = ? AND kind = ? AND ended_at IS NULL",
                (iso(now), self.device_id, kind),
            )
            self.open_kinds.discard(kind)

    # ----- live state for the website -----

    def state(self, now: float) -> dict[str, Any]:
        version, settings = self.settings()
        online = self.is_online(now, settings)
        rep = self.last_report
        errors = [
            {"kind": r["kind"], "since": r["started_at"]}
            for r in self.conn.execute(
                "SELECT kind, started_at FROM error_episodes WHERE device_id = ? AND ended_at IS NULL ORDER BY id",
                (self.device_id,),
            )
        ]
        if not online and all(e["kind"] != OFFLINE for e in errors):
            errors.insert(0, {"kind": OFFLINE, "since": iso(self.last_seen) if self.last_seen else None})
        empty = {"temp_c": None, "humidity_pct": None, "noise_db_est": None, "distance_cm": None, "present": None}
        return {
            "device": {
                "id": self.device_id,
                "online": online,
                "last_seen_s_ago": round(now - self.last_seen) if self.last_seen is not None else None,
            },
            "readings": rep["readings"] if rep and online else empty,
            "health": rep["health"] if rep else None,
            "alerts": rep["alerts"] if rep and online else [],
            "timer": rep["timer"] if rep else None,
            "alarm_active": bool(rep and online and rep["alarm_active"]),
            "open_errors": errors,
            "settings_version": version,
            "settings_applied": bool(rep and rep["settings_version"] == version),
        }
