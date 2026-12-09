"""Pretend to be the desk, for demos and screen recordings without the hardware.

The fake desk reports over the backend's network route, so set DEVICE_TOKEN in backend/.env first.
Use a separate demo database so example data never mixes with real study history:

  # terminal 1 (PowerShell: $env:DESK_DATA_DIR="demo-data"; uv run smartdesk)
  DESK_DATA_DIR=demo-data SERIAL_PORT=off uv run smartdesk
  # terminal 2
  DESK_DATA_DIR=demo-data uv run python tools/demo_desk.py seed   # 8 example past sessions, for Insights
  uv run python tools/demo_desk.py run                            # about 2 minutes, then stops

`run` plays: normal readings, a noise alert, slumping, a DHT11 failure, the desk going offline,
and a session ending with the alarm. Open http://localhost:8000 and record the screen meanwhile.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from smartdesk import db
from smartdesk.settings import load_contract

BACKEND_DIR = Path(__file__).resolve().parents[1]


def load_env() -> None:
    env = BACKEND_DIR / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip())


class Desk:
    """Same report and alert rules as the firmware, with readings you can steer."""

    def __init__(self, url: str, token: str, device_id: str = "desk-01") -> None:
        self.url, self.token, self.device_id = url.rstrip("/"), token, device_id
        self.cfg: dict[str, float] = dict(load_contract().defaults)
        self.boot_id, self.seq, self.settings_version = random.randint(1, 2**31 - 1), 0, 0
        self.temp, self.hum, self.noise, self.dist, self.present = 22.4, 47.0, 31.0, 42.0, True
        self.dht_ok = self.us_ok = self.noise_ok = True
        self.state, self.planned, self.remaining, self.session_no = "ready", 1500.0, 1500.0, 0
        self.alarm_until = 0.0
        self.offline = False  # stop reporting, like an unplugged cable
        self.stop = threading.Event()
        self._last = time.monotonic()

    def start_timer(self, minutes: float) -> None:
        self.planned = self.remaining = minutes * 60
        self.session_no += 1
        self.state = "running"

    def _tick(self) -> None:
        now = time.monotonic()
        if self.state == "running":
            self.remaining = max(0.0, self.remaining - (now - self._last))
            if self.remaining == 0:
                self.state, self.alarm_until = "finished", now + 10
        self._last = now

    def _alerts(self) -> list[str]:
        c, a = self.cfg, []
        if self.dht_ok:
            a += ["temp_low"] if self.temp < c["temp_min_c"] else ["temp_high"] if self.temp > c["temp_max_c"] else []
            a += (
                ["humidity_low"]
                if self.hum < c["humidity_min_pct"]
                else ["humidity_high"]
                if self.hum > c["humidity_max_pct"]
                else []
            )
        if self.noise_ok and self.noise > c["noise_max_db"]:
            a.append("noise_high")
        if self.us_ok and self.present:
            a += ["too_close"] if self.dist < c["dist_min_cm"] else ["too_far"] if self.dist > c["dist_max_cm"] else []
        return a

    def report(self) -> dict[str, Any]:
        self._tick()
        self.seq += 1
        jitter = random.uniform
        return {
            "device_id": self.device_id,
            "boot_id": self.boot_id,
            "seq": self.seq,
            "uptime_s": self.seq * int(self.cfg["report_every_s"]),
            "readings": {
                "temp_c": round(self.temp + jitter(-0.1, 0.1), 1) if self.dht_ok else None,
                "humidity_pct": round(self.hum + jitter(-0.5, 0.5)) if self.dht_ok else None,
                "noise_db_est": round(self.noise + jitter(-1.5, 1.5)) if self.noise_ok else None,
                "distance_cm": round(self.dist + jitter(-1, 1)) if self.us_ok else None,
                "present": self.present,
            },
            "health": {
                k: "ok" if ok else "fail"
                for k, ok in (("dht", self.dht_ok), ("ultrasonic", self.us_ok), ("noise", self.noise_ok))
            },
            "alerts": self._alerts(),
            "timer": {
                "state": self.state,
                "remaining_s": round(self.remaining),
                "planned_s": round(self.planned),
                "session_no": self.session_no,
            },
            "alarm_active": time.monotonic() < self.alarm_until,
            "settings_version": self.settings_version,
        }

    def send(self) -> None:
        req = urllib.request.Request(  # noqa: S310 - URL checked to be http/https in main()
            f"{self.url}/api/v1/device/report",
            data=json.dumps(self.report()).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as res:  # noqa: S310
                reply = json.loads(res.read())
        except urllib.error.HTTPError as e:
            sys.exit(f"Backend refused the report ({e.code}): check DEVICE_TOKEN in backend/.env")
        except OSError as e:
            print(f"backend not reachable: {e}", file=sys.stderr)
            return
        if "settings" in reply:
            self.cfg, self.settings_version = reply["settings"], reply["settings_version"]

    def loop(self) -> None:
        while not self.stop.is_set():
            if not self.offline:
                self.send()
            else:
                self._tick()
            self.stop.wait(self.cfg["report_every_s"])


def seed(data_dir: Path, device_id: str = "desk-01") -> int:
    """Add 8 example finished sessions over the last 8 days."""
    conn = db.connect(data_dir / "desk.db", load_contract())
    today = datetime.now(UTC).replace(minute=10, second=0, microsecond=0)
    rows = [  # (days ago, local-ish hour, reason, focus min, planned min, last alert, noise alert s, too close s)
        (8, 9, "completed", 25, 25, None, 40, 90),
        (7, 20, "reset", 9, 25, "noise_high", 300, 60),
        (6, 10, "completed", 30, 30, None, 0, 200),
        (5, 21, "abandoned", 12, 30, "noise_high", 260, 120),
        (4, 9, "completed", 25, 25, None, 30, 60),
        (3, 19, "reset", 7, 25, "noise_high", 240, 40),
        (2, 11, "completed", 45, 45, None, 100, 420),
        (1, 20, "reset", 14, 30, "too_close", 60, 300),
    ]
    for i, (ago, hour, reason, focus, planned, last, noise_s, close_s) in enumerate(rows):
        start = (today - timedelta(days=ago)).astimezone().replace(hour=hour)
        end = start + timedelta(minutes=focus + 2)
        conn.execute(
            """INSERT OR IGNORE INTO sessions (device_id, boot_id, session_no, started_at, updated_at, ended_at,
               ended_reason, planned_s, focus_s, paused_s, present_s, alert_s, last_alert_before_end, sensor_stats)
               VALUES (?, 0, ?, ?, ?, ?, ?, ?, ?, 120, ?, ?, ?, '{}')""",
            (
                device_id,
                i + 1,
                start.isoformat(),
                end.isoformat(),
                end.isoformat(),
                reason,
                planned * 60,
                focus * 60,
                focus * 57,
                json.dumps({"noise_high": noise_s, "too_close": close_s}),
                last,
            ),
        )
    conn.close()
    return len(rows)


def story(desk: Desk) -> None:
    """About two minutes. Each step: (seconds to wait first, what changes)."""
    steps = [
        (0, "Desk connected, 25-minute session started", lambda: desk.start_timer(25)),
        (15, "Noise rises above the limit", lambda: setattr(desk, "noise", 47.0)),
        (
            12,
            "Quiet again; student slumps toward the desk",
            lambda: (setattr(desk, "noise", 31.0), setattr(desk, "dist", 24.0)),
        ),
        (12, "Sits upright again", lambda: setattr(desk, "dist", 42.0)),
        (8, "DHT11 stops responding", lambda: setattr(desk, "dht_ok", False)),
        (15, "DHT11 back", lambda: setattr(desk, "dht_ok", True)),
        (8, "Desk goes offline (cable unplugged)", lambda: setattr(desk, "offline", True)),
        (
            25,
            "Desk back online; 20 seconds left in the session",
            lambda: (setattr(desk, "offline", False), setattr(desk, "remaining", 20.0)),
        ),
        (35, "Done", desk.stop.set),
    ]
    for wait, label, change in steps:
        if desk.stop.wait(wait):
            return
        change()
        print(f"[{time.strftime('%H:%M:%S')}] {label}", flush=True)


def main() -> None:
    load_env()
    parser = argparse.ArgumentParser(description="Pretend to be the desk, for demos without the hardware.")
    parser.add_argument("command", choices=["seed", "run"])
    parser.add_argument("--url", default=f"http://localhost:{os.environ.get('PORT', '8000')}")
    args = parser.parse_args()
    if args.command == "seed":
        data_dir = Path(os.environ.get("DESK_DATA_DIR", BACKEND_DIR / "data"))
        print(f"Added up to {seed(data_dir)} example sessions to {data_dir / 'desk.db'}")
        return
    if not args.url.startswith(("http://", "https://")):
        sys.exit("--url must start with http:// or https://")
    token = os.environ.get("DEVICE_TOKEN", "")
    if len(token) < 16:
        sys.exit("Set DEVICE_TOKEN (16+ characters) in backend/.env and restart the backend first")
    desk = Desk(args.url, token, os.environ.get("DEVICE_ID", "desk-01"))
    threading.Thread(target=story, args=(desk,), daemon=True).start()
    with contextlib.suppress(KeyboardInterrupt):
        desk.loop()


if __name__ == "__main__":
    main()
