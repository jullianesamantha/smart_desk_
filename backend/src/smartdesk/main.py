"""HTTP layer: board reports, website API, login, and the website itself."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import socket
import sqlite3
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any

from fastapi import Body, Cookie, Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import db, insights
from .contract import Login, Report
from .serial_bridge import Bridge
from .settings import load_contract, validate
from .tracker import Tracker

log = logging.getLogger("smartdesk")
BACKEND_DIR = Path(__file__).resolve().parents[2]
WEB_INDEX = BACKEND_DIR / "web" / "index.html"
COOKIE = "desk_session"
SESSION_S = 12 * 3600
LOGIN_LIMIT = 5  # failed attempts per minute per client
WATCHDOG_S = 5
EXAMPLE_PASSWORD, EXAMPLE_TOKEN = "change-me-please", "replace-with-a-long-random-string"  # from .env.example


@dataclass(frozen=True)
class Config:
    password: str
    device_id: str
    data_dir: Path
    device_token: str = ""  # only for a desk reporting over the network; empty disables that route
    serial_port: str | None = None  # "auto", a port name such as COM3, or None for no USB link
    port: int = 8000

    @classmethod
    def from_env(cls) -> Config:
        env_file = BACKEND_DIR / ".env"
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                key, sep, value = line.partition("=")
                if sep and not key.strip().startswith("#"):
                    os.environ.setdefault(key.strip(), value.strip())
        password = os.environ.get("DESK_PASSWORD", "")
        token = os.environ.get("DEVICE_TOKEN", "")
        if len(password) < 8 or password == EXAMPLE_PASSWORD:
            raise SystemExit("Set your own DESK_PASSWORD (8+ characters) in backend/.env")
        if token == EXAMPLE_TOKEN:
            raise SystemExit("Replace the example DEVICE_TOKEN in backend/.env with your own random string")
        if token and len(token) < 16:
            raise SystemExit("DEVICE_TOKEN in backend/.env must be 16+ characters, or left out")
        serial_port = os.environ.get("SERIAL_PORT", "auto")
        return cls(
            password=password,
            device_token=token,
            serial_port=None if serial_port.lower() == "off" else serial_port,
            device_id=os.environ.get("DEVICE_ID", "desk-01"),
            data_dir=Path(os.environ.get("DESK_DATA_DIR", BACKEND_DIR / "data")),
            port=int(os.environ.get("PORT", "8000")),
        )


class ApiError(Exception):
    def __init__(self, status: int, code: str, fields: dict[str, str] | None = None) -> None:
        self.status, self.code, self.fields = status, code, fields


def _error(status: int, code: str, fields: dict[str, str] | None = None) -> JSONResponse:
    body: dict[str, Any] = {"code": code}
    if fields:
        body["fields"] = fields
    return JSONResponse({"error": body}, status_code=status)


def _session_row(r: sqlite3.Row) -> dict[str, Any]:
    stats = json.loads(r["sensor_stats"])
    return {
        "id": r["id"],
        "started_at": r["started_at"],
        "ended_at": r["ended_at"],
        "ended_reason": r["ended_reason"],
        "planned_s": r["planned_s"],
        "focus_s": r["focus_s"],
        "paused_s": r["paused_s"],
        "present_s": r["present_s"],
        "alert_s": json.loads(r["alert_s"]),
        "last_alert_before_end": r["last_alert_before_end"],
        "sensor_stats": {
            k: {"min": v["min"], "avg": round(v["sum"] / v["n"], 1), "max": v["max"]}
            for k, v in stats.items()
            if v["n"]
        },
    }


def create_app(config: Config, clock: Callable[[], float] = time.time) -> FastAPI:
    contract = load_contract()
    conn = db.connect(config.data_dir / "desk.db", contract)
    tracker = Tracker(conn, contract, config.device_id, clock())
    lock = threading.Lock()
    user_sessions: dict[str, float] = {}
    failures: dict[str, deque[float]] = {}

    async def watchdog() -> None:
        last_backup = date.today()
        while True:
            await asyncio.sleep(WATCHDOG_S)
            try:
                with lock:
                    tracker.tick(clock())
                    if date.today() != last_backup:
                        last_backup = date.today()
                        db.backup(conn, config.data_dir / "backups", last_backup)
            except Exception:
                log.exception("watchdog step failed")

    def ingest(report: dict[str, Any]) -> dict[str, Any]:
        with lock:
            reply, duplicate = tracker.ingest(report, clock())
        if duplicate:
            log.debug(
                "duplicate report boot=%s seq=%s ignored (Wi-Fi and USB both delivered it)",
                report["boot_id"],
                report["seq"],
            )
        return reply

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        with lock:
            db.backup(conn, config.data_dir / "backups", date.today())
        task = asyncio.create_task(watchdog())
        bridge = None
        if config.serial_port:
            bridge = Bridge(config.serial_port, config.device_id, ingest)
            bridge.start()
        ip = lan_ip()
        log.info("Website: http://localhost:%d here, http://%s:%d from other devices", config.port, ip, config.port)
        log.info('For the board\'s secrets.h: BACKEND_HOST "%s", BACKEND_PORT %d', ip, config.port)
        yield
        task.cancel()
        if bridge:
            bridge.stop.set()
            bridge.join(timeout=3)
        with lock:
            tracker.flush(clock())
        conn.close()

    app = FastAPI(title="Smart Desk", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.fields)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = {".".join(str(p) for p in e["loc"][1:]) or "body": e["msg"] for e in exc.errors()}
        return _error(422, "validation_failed", fields)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error(exc.status_code, {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "error"))

    # ----- guards -----

    def device(authorization: Annotated[str, Header()] = "") -> None:
        if not config.device_token or not hmac.compare_digest(
            authorization.encode(), f"Bearer {config.device_token}".encode()
        ):
            raise ApiError(401, "unauthorized")

    def user(desk_session: Annotated[str, Cookie()] = "") -> None:
        expiry = user_sessions.get(desk_session)
        if expiry is None or expiry < clock():
            raise ApiError(401, "unauthorized")

    def json_only(content_type: Annotated[str, Header()] = "") -> None:
        if not content_type.startswith("application/json"):
            raise ApiError(415, "json_required")

    # ----- board -----

    @app.post("/api/v1/device/report", dependencies=[Depends(device)])
    def report(body: Report) -> dict[str, Any]:
        if body.device_id != config.device_id:
            raise ApiError(403, "forbidden")
        return ingest(body.model_dump())

    # ----- login -----

    @app.post("/api/v1/login", dependencies=[Depends(json_only)])
    def login(body: Login, request: Request, response: Response) -> dict[str, bool]:
        now = clock()
        who = request.client.host if request.client else "unknown"
        with lock:
            recent = failures.setdefault(who, deque())
            while recent and now - recent[0] > 60:
                recent.popleft()
            if len(recent) >= LOGIN_LIMIT:
                raise ApiError(429, "rate_limited")
            if not hmac.compare_digest(body.password.encode(), config.password.encode()):
                recent.append(now)
                log.warning("failed login from %s", who)
                raise ApiError(401, "unauthorized")
            for token in [t for t, exp in user_sessions.items() if exp < now]:
                del user_sessions[token]
            token = secrets.token_urlsafe(32)
            user_sessions[token] = now + SESSION_S
        # Plain HTTP on the private hotspot, so no Secure flag (see the design's risks section).
        response.set_cookie(COOKIE, token, max_age=SESSION_S, httponly=True, samesite="strict")
        return {"ok": True}

    @app.post("/api/v1/logout")
    def logout(response: Response, desk_session: Annotated[str, Cookie()] = "") -> dict[str, bool]:
        with lock:
            user_sessions.pop(desk_session, None)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    # ----- website data -----

    @app.get("/api/v1/state", dependencies=[Depends(user)])
    def state() -> dict[str, Any]:
        with lock:
            return tracker.state(clock())

    def settings_body() -> dict[str, Any]:
        version, current = tracker.settings()
        return {
            "version": version,
            "settings": current,
            "defaults": contract.defaults,
            "bounds": {
                k: {"min": lo, "max": hi, "integer": k in contract.integers} for k, (lo, hi) in contract.bounds.items()
            },
            "rules": [{"low": lo, "high": hi, "gap": g} for lo, hi, g in contract.rules],
        }

    @app.get("/api/v1/settings", dependencies=[Depends(user)])
    def get_settings() -> dict[str, Any]:
        with lock:
            return settings_body()

    @app.put("/api/v1/settings", dependencies=[Depends(user), Depends(json_only)])
    def put_settings(patch: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        with lock:
            _, current = tracker.settings()
            merged, errors = validate(contract, current, patch)
            if errors:
                raise ApiError(422, "validation_failed", errors)
            db.save_settings(conn, merged)
            log.info("settings changed: %s", sorted(patch))
            return settings_body()

    @app.post("/api/v1/settings/reset", dependencies=[Depends(user), Depends(json_only)])
    def reset_settings() -> dict[str, Any]:
        with lock:
            db.save_settings(conn, dict(contract.defaults))
            return settings_body()

    @app.get("/api/v1/sessions", dependencies=[Depends(user)])
    def sessions(
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        before: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, Any]:
        with lock:
            rows = conn.execute(
                """SELECT * FROM sessions WHERE device_id = ? AND ended_at IS NOT NULL AND id < ?
                   ORDER BY id DESC LIMIT ?""",
                (config.device_id, before or 2**62, limit),
            ).fetchall()
        return {"sessions": [_session_row(r) for r in rows]}

    @app.get("/api/v1/errors", dependencies=[Depends(user)])
    def errors(limit: Annotated[int, Query(ge=1, le=100)] = 20, open: bool = False) -> dict[str, Any]:
        sql = "SELECT id, kind, started_at, ended_at FROM error_episodes WHERE device_id = ?"
        if open:
            sql += " AND ended_at IS NULL"
        with lock:
            rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (config.device_id, limit)).fetchall()
        return {"errors": [dict(r) for r in rows]}

    @app.get("/api/v1/insights", dependencies=[Depends(user)])
    def get_insights() -> dict[str, Any]:
        with lock:
            return insights.compute(conn, config.device_id)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(WEB_INDEX, headers={"Cache-Control": "no-store"})

    return app


def lan_ip() -> str:
    """The laptop's address on the hotspot, for the board's secrets.h. Sends no packets."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return str(s.getsockname()[0])
        except OSError:
            return "127.0.0.1"


def run() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    config = Config.from_env()
    uvicorn.run(create_app(config), host="0.0.0.0", port=config.port)  # noqa: S104 - so other devices on the network can open the website
