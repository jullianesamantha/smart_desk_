"""Statistics and plain-language suggestions from past sessions. Fixed rules, no machine learning."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from statistics import median
from typing import Any

MIN_SESSIONS = 5
MIN_CASES = 3
EARLY = ("reset", "abandoned")
AIR_ALERTS = ("temp_low", "temp_high", "humidity_low", "humidity_high")


def time_of_day(started_at: str) -> str:
    hour = datetime.fromisoformat(started_at).astimezone().hour  # the laptop's local time
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 22:
        return "evening"
    return "night"


def _pct(x: float) -> int:
    return round(x * 100)


def compute(conn: sqlite3.Connection, device_id: str) -> dict[str, Any]:
    rows = conn.execute(
        """SELECT * FROM sessions WHERE device_id = ? AND ended_at IS NOT NULL
           AND ended_reason NOT IN ('restarted', 'interrupted')""",
        (device_id,),
    ).fetchall()
    n = len(rows)
    result: dict[str, Any] = {"sessions_counted": n, "min_sessions": MIN_SESSIONS, "stats": None, "suggestions": []}
    if n == 0:
        return result

    completed = [r for r in rows if r["ended_reason"] == "completed"]
    early = [r for r in rows if r["ended_reason"] in EARLY]
    focus = sum(r["focus_s"] for r in rows)
    alert_totals: dict[str, float] = {}
    for r in rows:
        for kind, secs in json.loads(r["alert_s"]).items():
            alert_totals[kind] = alert_totals.get(kind, 0.0) + secs

    buckets: dict[str, list[bool]] = {}
    for r in rows:
        buckets.setdefault(time_of_day(r["started_at"]), []).append(r["ended_reason"] == "completed")
    rated = {b: sum(v) / len(v) for b, v in buckets.items() if len(v) >= MIN_CASES}

    result["stats"] = {
        "completion_rate": round(len(completed) / n, 2),
        "avg_focus_min": round(focus / n / 60),
        "avg_planned_min": round(sum(r["planned_s"] for r in rows) / n / 60),
        "present_ratio": round(min(1.0, sum(r["present_s"] for r in rows) / focus), 2) if focus else None,
        "best_time_of_day": max(rated, key=lambda b: rated[b]) if rated else None,
        "most_common_alert": max(alert_totals, key=lambda k: alert_totals[k]) if alert_totals else None,
    }
    if n < MIN_SESSIONS:
        return result

    found: list[tuple[float, dict[str, str]]] = []

    def early_rule(rule_id: str, kinds: tuple[str, ...], text: str, label: str) -> None:
        hits = [r for r in early if r["last_alert_before_end"] in kinds]
        if len(early) >= MIN_CASES and len(hits) / len(early) >= 0.5:
            found.append(
                (
                    len(hits) / len(early),
                    {
                        "id": rule_id,
                        "text": text,
                        "evidence": f"{len(hits)} of {len(early)} early endings had {label} in the last 2 minutes",
                    },
                )
            )

    early_rule(
        "noise_early_end",
        ("noise_high",),
        "Noise ends most of your early sessions. Try a quieter spot or a shorter session.",
        "a noise alert",
    )
    early_rule(
        "air_early_end",
        AIR_ALERTS,
        "Room air ends many of your early sessions. Check temperature and airflow before you start.",
        "a temperature or humidity alert",
    )

    shares = [json.loads(r["alert_s"]).get("too_close", 0.0) / r["focus_s"] for r in rows if r["focus_s"] > 0]
    if len(shares) >= MIN_CASES and median(shares) >= 0.2:
        found.append(
            (
                median(shares),
                {
                    "id": "posture",
                    "text": "You sit too close to the desk for much of your sessions. Push the chair back and sit upright.",
                    "evidence": f"Typically {_pct(median(shares))}% of focus time was too close",
                },
            )
        )

    planned = [r for r in rows if r["planned_s"] > 0]
    if len(planned) >= MIN_CASES:
        ratio = sum(min(r["focus_s"] / r["planned_s"], 1.0) for r in planned) / len(planned)
        if ratio < 0.7:
            found.append(
                (
                    1 - ratio,
                    {
                        "id": "session_length",
                        "text": "You usually stop before the timer ends. Try a shorter planned session.",
                        "evidence": f"On average you focus for {_pct(ratio)}% of the planned time",
                    },
                )
            )

    if rated:
        best = max(rated, key=lambda b: rated[b])
        rest = [ok for b, v in buckets.items() if b != best for ok in v]
        if len(rest) >= MIN_CASES:
            diff = rated[best] - sum(rest) / len(rest)
            if diff >= 0.2:
                found.append(
                    (
                        diff,
                        {
                            "id": "time_of_day",
                            "text": f"You finish more sessions in the {best}. Plan demanding work for then.",
                            "evidence": f"{_pct(rated[best])}% completed in the {best}, {_pct(sum(rest) / len(rest))}% at other times",
                        },
                    )
                )

    found.sort(key=lambda f: f[0], reverse=True)
    result["suggestions"] = [s for _, s in found[:3]]
    return result
