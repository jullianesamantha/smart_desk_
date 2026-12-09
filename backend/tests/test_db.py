import sqlite3
from datetime import date

from smartdesk import db
from smartdesk.settings import load_contract


def test_settings_start_at_defaults_and_version_bumps(tmp_path):
    c = load_contract()
    conn = db.connect(tmp_path / "d.db", c)
    assert db.get_settings(conn, c) == (1, c.defaults)
    changed = {**c.defaults, "temp_max_c": 25}
    assert db.save_settings(conn, changed) == 2
    assert db.get_settings(conn, c) == (2, changed)


def test_reconnect_keeps_settings(tmp_path):
    c = load_contract()
    conn = db.connect(tmp_path / "d.db", c)
    db.save_settings(conn, {**c.defaults, "noise_max_db": 40})
    conn.close()
    again = db.connect(tmp_path / "d.db", c)
    assert db.get_settings(again, c)[1]["noise_max_db"] == 40


def test_backup_restores_and_keeps_seven(tmp_path):
    c = load_contract()
    conn = db.connect(tmp_path / "d.db", c)
    conn.execute(
        "INSERT INTO error_episodes (device_id, kind, started_at) VALUES ('desk-01', 'dht_failure', '2026-12-01T00:00:00Z')"
    )
    last = [db.backup(conn, tmp_path / "backups", date(2026, 12, day)) for day in range(1, 10)][-1]
    files = sorted(p.name for p in (tmp_path / "backups").glob("*.db"))
    assert len(files) == 7 and files[-1] == "desk-20261209.db" and files[0] == "desk-20261203.db"
    restored = sqlite3.connect(last)
    assert restored.execute("SELECT COUNT(*) FROM error_episodes").fetchone()[0] == 1
    assert restored.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 1
    restored.close()
