"""HTTP-level tests. Need FastAPI and httpx (installed by `uv sync`)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers import T0, report

from smartdesk.main import Config, create_app

TOKEN = "test-device-token-1234567890"
PASSWORD = "correct horse"
BOARD = {"Authorization": f"Bearer {TOKEN}"}


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def client(tmp_path, clock):
    config = Config(password=PASSWORD, device_token=TOKEN, device_id="desk-01", data_dir=tmp_path)
    with TestClient(create_app(config, clock)) as c:
        yield c


def login(client):
    r = client.post("/api/v1/login", json={"password": PASSWORD})
    assert r.status_code == 200


# ----- board -----


def test_report_requires_the_device_token(client):
    assert client.post("/api/v1/device/report", json=report(1)).status_code == 401
    r = client.post("/api/v1/device/report", json=report(1), headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401 and r.json() == {"error": {"code": "unauthorized"}}


def test_report_route_is_off_without_a_device_token(tmp_path):
    config = Config(password=PASSWORD, device_id="desk-01", data_dir=tmp_path)
    with TestClient(create_app(config)) as c:
        r = c.post("/api/v1/device/report", json=report(1), headers={"Authorization": "Bearer "})
        assert r.status_code == 401


def test_report_with_wrong_device_id_is_forbidden(client):
    r = client.post("/api/v1/device/report", json=report(1, device_id="desk-02"), headers=BOARD)
    assert r.status_code == 403


def test_first_report_gets_default_settings(client):
    r = client.post("/api/v1/device/report", json=report(1, settings_version=0), headers=BOARD)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] and body["settings_version"] == 1 and body["settings"]["temp_min_c"] == 20


@pytest.mark.parametrize(
    "change, field",
    [
        ({"readings": {"temp_c": 200}}, "readings.temp_c"),
        ({"readings": {"distance_cm": 999}}, "readings.distance_cm"),
        ({"extra_field": 1}, "extra_field"),
        ({"alerts": ["too_loud"]}, "alerts.0"),
        ({"timer": {"state": "sleeping"}}, "timer.state"),
    ],
)
def test_invalid_reports_are_rejected(client, change, field):
    r = client.post("/api/v1/device/report", json=report(1, **change), headers=BOARD)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_failed"
    assert field in r.json()["error"]["fields"]


def test_failed_sensor_must_send_null(client):
    r = client.post("/api/v1/device/report", json=report(1, health={"dht": "fail"}), headers=BOARD)
    assert r.status_code == 422
    nulls = {"temp_c": None, "humidity_pct": None}
    r = client.post("/api/v1/device/report", json=report(1, health={"dht": "fail"}, readings=nulls), headers=BOARD)
    assert r.status_code == 200


def test_repeated_alerts_are_rejected(client):
    r = client.post("/api/v1/device/report", json=report(1, alerts=["noise_high", "noise_high"]), headers=BOARD)
    assert r.status_code == 422


# ----- login and auth -----


def test_website_routes_need_login(client):
    for path in ["/api/v1/state", "/api/v1/settings", "/api/v1/sessions", "/api/v1/errors", "/api/v1/insights"]:
        assert client.get(path).status_code == 401, path


def test_wrong_password_then_throttle(client):
    for _ in range(5):
        assert client.post("/api/v1/login", json={"password": "nope"}).status_code == 401
    r = client.post("/api/v1/login", json={"password": PASSWORD})
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"


def test_throttle_clears_after_a_minute(client, clock):
    for _ in range(5):
        client.post("/api/v1/login", json={"password": "nope"})
    clock.now += 61
    assert client.post("/api/v1/login", json={"password": PASSWORD}).status_code == 200


def test_login_cookie_is_httponly_and_strict(client):
    r = client.post("/api/v1/login", json={"password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_session_expires_after_12_hours(client, clock):
    login(client)
    assert client.get("/api/v1/state").status_code == 200
    clock.now += 12 * 3600 + 1
    assert client.get("/api/v1/state").status_code == 401


def test_logout(client):
    login(client)
    client.post("/api/v1/logout")
    assert client.get("/api/v1/state").status_code == 401


def test_state_changes_need_json(client):
    login(client)
    r = client.put("/api/v1/settings", content=b"temp_max_c=25", headers={"Content-Type": "text/plain"})
    assert r.status_code == 415


# ----- settings -----


def test_settings_update_reaches_the_board(client):
    login(client)
    r = client.put("/api/v1/settings", json={"temp_max_c": 26})
    assert r.status_code == 200 and r.json()["version"] == 2
    reply = client.post("/api/v1/device/report", json=report(1, settings_version=1), headers=BOARD).json()
    assert reply["settings"]["temp_max_c"] == 26


def test_invalid_settings_change_nothing(client):
    login(client)
    r = client.put("/api/v1/settings", json={"temp_max_c": 26, "noise_max_db": 5})
    assert r.status_code == 422 and r.json()["error"]["fields"] == {"noise_max_db": "must be 30-90"}
    body = client.get("/api/v1/settings").json()
    assert body["version"] == 1 and body["settings"]["temp_max_c"] == 24


def test_reset_restores_defaults_exactly(client):
    login(client)
    client.put("/api/v1/settings", json={"temp_max_c": 26, "report_every_s": 10})
    body = client.post("/api/v1/settings/reset", json={}).json()
    assert body["settings"] == body["defaults"]


def test_settings_include_bounds_for_the_website(client):
    login(client)
    body = client.get("/api/v1/settings").json()
    assert body["bounds"]["report_every_s"] == {"min": 2, "max": 30, "integer": True}


# ----- live state, history -----


def test_state_shows_live_readings_and_failures(client, clock):
    login(client)
    nulls = {"distance_cm": None}
    client.post("/api/v1/device/report", json=report(1, health={"ultrasonic": "fail"}, readings=nulls), headers=BOARD)
    st = client.get("/api/v1/state").json()
    assert st["device"]["online"] and st["readings"]["temp_c"] == 22
    assert [e["kind"] for e in st["open_errors"]] == ["ultrasonic_failure"]
    clock.now += 16
    st = client.get("/api/v1/state").json()
    assert not st["device"]["online"] and st["readings"]["temp_c"] is None
    assert "device_offline" in [e["kind"] for e in st["open_errors"]]


def test_finished_session_appears_in_history(client, clock):
    login(client)
    for i, state in enumerate(["running", "running", "finished"], start=1):
        client.post("/api/v1/device/report", json=report(i, state), headers=BOARD)
        clock.now += 3
    (s,) = client.get("/api/v1/sessions").json()["sessions"]
    assert s["ended_reason"] == "completed" and s["focus_s"] == 6
    assert s["sensor_stats"]["temp_c"] == {"min": 22.0, "avg": 22.0, "max": 22.0}


def test_index_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "<html" in r.text.lower()


def test_unknown_route_uses_error_format(client):
    assert client.get("/nope").json() == {"error": {"code": "not_found"}}


@pytest.mark.parametrize(
    "env",
    [
        {"DESK_PASSWORD": "change-me-please"},
        {"DESK_PASSWORD": "short"},
        {"DESK_PASSWORD": "a-real-password", "DEVICE_TOKEN": "replace-with-a-long-random-string"},
        {"DESK_PASSWORD": "a-real-password", "DEVICE_TOKEN": "too-short"},
    ],
)
def test_config_refuses_example_or_weak_secrets(monkeypatch, env):
    monkeypatch.setattr("smartdesk.main.BACKEND_DIR", Path("/nonexistent"))  # ignore any real backend/.env
    for key in ("DESK_PASSWORD", "DEVICE_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit):
        Config.from_env()


def test_config_accepts_real_secrets(monkeypatch, tmp_path):
    monkeypatch.setattr("smartdesk.main.BACKEND_DIR", tmp_path)
    monkeypatch.setenv("DESK_PASSWORD", "a-real-password")
    monkeypatch.setenv("DEVICE_TOKEN", "a-real-token-0123456789")
    monkeypatch.setenv("SERIAL_PORT", "off")
    config = Config.from_env()
    assert config.device_token == "a-real-token-0123456789" and config.serial_port is None
