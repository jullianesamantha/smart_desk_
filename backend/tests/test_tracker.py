from helpers import T0, report, run, sessions, setup

from smartdesk import db
from smartdesk.tracker import Tracker


def open_episodes(conn):
    return [r["kind"] for r in conn.execute("SELECT kind FROM error_episodes WHERE ended_at IS NULL ORDER BY id")]


# ----- replies and settings -----


def test_reply_carries_settings_only_when_versions_differ(tmp_path):
    conn, c, t = setup(tmp_path)
    reply, dup = t.ingest(report(1, settings_version=0), T0)
    assert not dup and reply["settings_version"] == 1 and reply["settings"] == c.defaults
    reply, _ = t.ingest(report(2, settings_version=1), T0 + 3)
    assert "settings" not in reply


def test_replayed_report_is_counted_once(tmp_path):
    conn, _, t = setup(tmp_path)
    t.ingest(report(1), T0)
    t.ingest(report(2), T0 + 3)
    _, dup = t.ingest(report(2), T0 + 4)
    assert dup
    t.ingest(report(3, "finished"), T0 + 6)
    (s,) = sessions(conn)
    assert s["focus_s"] == 6 and s["ended_reason"] == "completed"


# ----- sessions -----


def test_completed_session_records_focus_presence_and_alerts(tmp_path):
    conn, _, t = setup(tmp_path)
    away = {"present": False}
    run(
        t,
        [
            report(1),
            report(2, alerts=["noise_high"]),
            report(3, readings=away),
            report(4, "finished"),
        ],
    )
    (s,) = sessions(conn)
    assert s["ended_reason"] == "completed"
    assert s["focus_s"] == 9 and s["present_s"] == 6
    assert s["alert_s"] == '{"noise_high": 3.0}'
    assert s["last_alert_before_end"] == "noise_high"


def test_paused_time_is_not_focus_time(tmp_path):
    conn, _, t = setup(tmp_path)
    run(t, [report(1), report(2, "paused"), report(3, "paused"), report(4), report(5, "finished")])
    (s,) = sessions(conn)
    assert s["focus_s"] == 6 and s["paused_s"] == 6


def test_reset_closes_session(tmp_path):
    conn, _, t = setup(tmp_path)
    run(t, [report(1), report(2, "paused"), report(3, "ready")])
    (s,) = sessions(conn)
    assert s["ended_reason"] == "reset"


def test_long_pause_is_abandoned(tmp_path):
    conn, _, t = setup(tmp_path)
    t.ingest(report(1), T0)
    t.ingest(report(2, "paused"), T0 + 3)
    t.ingest(report(3, "paused"), T0 + 3 + 599)
    assert sessions(conn)[0]["ended_at"] is None
    t.ingest(report(4, "paused"), T0 + 3 + 600)
    assert sessions(conn)[0]["ended_reason"] == "abandoned"


def test_new_session_number_marks_restart(tmp_path):
    conn, _, t = setup(tmp_path)
    run(t, [report(1), report(2), report(3, session_no=2), report(4, "finished", session_no=2)])
    first, second = sessions(conn)
    assert first["ended_reason"] == "restarted" and second["ended_reason"] == "completed"


def test_reboot_interrupts_session(tmp_path):
    conn, _, t = setup(tmp_path)
    run(t, [report(1), report(2)])
    t.ingest(report(1, "ready", session_no=0, boot_id=222), T0 + 20)
    (s,) = sessions(conn)
    assert s["ended_reason"] == "interrupted"


def test_outage_is_not_counted_as_study_time(tmp_path):
    conn, _, t = setup(tmp_path)
    t.ingest(report(1), T0)
    t.ingest(report(2), T0 + 100)  # 100 s silence, still within 5 min
    t.ingest(report(3, "finished"), T0 + 103)
    (s,) = sessions(conn)
    assert s["focus_s"] == 6 + 3  # gap capped at twice the 3 s interval, then 3 s


def test_long_offline_interrupts_open_session(tmp_path):
    conn, _, t = setup(tmp_path)
    run(t, [report(1), report(2)])
    t.tick(T0 + 3 + 301)
    (s,) = sessions(conn)
    assert s["ended_reason"] == "interrupted"


def test_server_restart_mid_session_resumes_one_row(tmp_path):
    conn, c, t = setup(tmp_path)
    run(t, [report(1), report(2)])
    t.flush(T0 + 3)
    t2 = Tracker(conn, c, "desk-01", T0 + 30)  # the server restarted
    t2.ingest(report(3), T0 + 33)
    t2.ingest(report(4), T0 + 36)
    t2.ingest(report(5, "finished"), T0 + 39)
    (s,) = sessions(conn)
    assert s["ended_reason"] == "completed" and s["focus_s"] == 3 + 6


def test_old_open_session_is_closed_on_restart(tmp_path):
    conn, c, t = setup(tmp_path)
    run(t, [report(1), report(2)])
    t.flush(T0 + 3)
    Tracker(conn, c, "desk-01", T0 + 3 + 400)
    (s,) = sessions(conn)
    assert s["ended_reason"] == "interrupted"


def test_closed_session_number_is_not_reopened(tmp_path):
    conn, _, t = setup(tmp_path)
    run(t, [report(1), report(2, "finished"), report(3, "running")])
    assert len(sessions(conn)) == 1


# ----- error episodes and offline -----


def test_one_open_episode_per_failure_and_closing_on_recovery(tmp_path):
    conn, _, t = setup(tmp_path)
    failed = {"dht": "fail"}
    nulls = {"temp_c": None, "humidity_pct": None}
    run(t, [report(1, health=failed, readings=nulls), report(2, health=failed, readings=nulls)])
    assert open_episodes(conn) == ["dht_failure"]
    t.ingest(report(3), T0 + 9)
    assert open_episodes(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM error_episodes").fetchone()[0] == 1


def test_offline_after_five_intervals_and_back_online(tmp_path):
    conn, _, t = setup(tmp_path)
    t.ingest(report(1), T0)
    t.tick(T0 + 15)
    assert open_episodes(conn) == []
    t.tick(T0 + 16)
    assert open_episodes(conn) == ["device_offline"]
    assert t.state(T0 + 16)["readings"]["temp_c"] is None
    t.ingest(report(2), T0 + 20)
    assert open_episodes(conn) == []
    assert t.state(T0 + 20)["device"]["online"]


def test_offline_threshold_follows_report_interval(tmp_path):
    conn, c, t = setup(tmp_path)
    db.save_settings(conn, {**c.defaults, "report_every_s": 30})  # version 2, not yet on the board
    t.ingest(report(1, settings_version=1), T0)
    assert t.state(T0 + 100)["device"]["online"]  # pending change: uses the slower 30 s
    t.ingest(report(2, settings_version=2), T0 + 30)
    assert t.state(T0 + 30 + 150)["device"]["online"]
    assert not t.state(T0 + 30 + 151)["device"]["online"]


def test_never_seen_board_shows_offline_without_an_episode(tmp_path):
    conn, _, t = setup(tmp_path)
    st = t.state(T0)
    assert not st["device"]["online"]
    assert st["open_errors"] == [{"kind": "device_offline", "since": None}]
    t.tick(T0 + 100)
    assert open_episodes(conn) == []
