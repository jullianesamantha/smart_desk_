import json
from datetime import datetime

from helpers import setup

from smartdesk import insights


def add(conn, no, reason, focus=1200.0, planned=1500, alerts=None, last_alert=None, hour=9):
    started = datetime(2026, 12, 1, hour, 0).astimezone().isoformat()
    conn.execute(
        """INSERT INTO sessions (device_id, boot_id, session_no, started_at, updated_at, ended_at, ended_reason,
           planned_s, focus_s, present_s, alert_s, last_alert_before_end)
           VALUES ('desk-01', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (no, started, started, started, reason, planned, focus, focus, json.dumps(alerts or {}), last_alert),
    )


def test_no_sessions(tmp_path):
    conn, _, _ = setup(tmp_path)
    out = insights.compute(conn, "desk-01")
    assert out == {"sessions_counted": 0, "min_sessions": 5, "stats": None, "suggestions": []}


def test_stats_but_no_suggestions_under_five_sessions(tmp_path):
    conn, _, _ = setup(tmp_path)
    for i in range(4):
        add(conn, i, "reset", last_alert="noise_high")
    out = insights.compute(conn, "desk-01")
    assert out["sessions_counted"] == 4 and out["stats"]["completion_rate"] == 0 and out["suggestions"] == []


def test_restarted_and_interrupted_are_not_counted(tmp_path):
    conn, _, _ = setup(tmp_path)
    add(conn, 1, "restarted")
    add(conn, 2, "interrupted")
    add(conn, 3, "completed")
    assert insights.compute(conn, "desk-01")["sessions_counted"] == 1


def test_noise_rule_and_evidence(tmp_path):
    conn, _, _ = setup(tmp_path)
    for i in range(3):
        add(conn, i, "completed", focus=1500)
    add(conn, 10, "reset", last_alert="noise_high", focus=1500)
    add(conn, 11, "abandoned", last_alert="noise_high", focus=1500)
    add(conn, 12, "reset", focus=1500)
    out = insights.compute(conn, "desk-01")
    ids = [s["id"] for s in out["suggestions"]]
    assert ids == ["noise_early_end"]
    assert out["suggestions"][0]["evidence"] == "2 of 3 early endings had a noise alert in the last 2 minutes"


def test_session_length_and_posture_rules(tmp_path):
    conn, _, _ = setup(tmp_path)
    for i in range(5):
        add(conn, i, "completed", focus=600, planned=1500, alerts={"too_close": 300})
    out = insights.compute(conn, "desk-01")
    by_id = {s["id"]: s for s in out["suggestions"]}
    assert set(by_id) == {"session_length", "posture"}
    assert by_id["posture"]["evidence"] == "Typically 50% of focus time was too close"
    assert out["stats"]["most_common_alert"] == "too_close"


def test_time_of_day_rule(tmp_path):
    conn, _, _ = setup(tmp_path)
    for i in range(3):
        add(conn, i, "completed", focus=1500, hour=9)
    for i in range(3):
        add(conn, 10 + i, "reset", focus=1500, hour=20)
    out = insights.compute(conn, "desk-01")
    assert out["stats"]["best_time_of_day"] == "morning"
    assert "time_of_day" in [s["id"] for s in out["suggestions"]]


def test_at_most_three_suggestions(tmp_path):
    conn, _, _ = setup(tmp_path)
    for i in range(3):
        add(conn, i, "completed", focus=300, planned=1500, alerts={"too_close": 200}, hour=9)
    for i in range(3):
        add(conn, 10 + i, "reset", focus=300, planned=1500, alerts={"too_close": 200}, last_alert="noise_high", hour=20)
    assert len(insights.compute(conn, "desk-01")["suggestions"]) == 3
