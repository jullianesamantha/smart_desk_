"""The board's report, as a strict schema. Anything outside it is rejected with 422."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Alert = Literal["temp_low", "temp_high", "humidity_low", "humidity_high", "noise_high", "too_close", "too_far"]
Health = Literal["ok", "fail"]
UINT32 = 2**32 - 1


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Readings(Strict):
    temp_c: float | None = Field(ge=-40, le=80)
    humidity_pct: float | None = Field(ge=0, le=100)
    noise_db_est: float | None = Field(ge=0, le=130)
    distance_cm: float | None = Field(ge=2, le=500)
    present: bool


class HealthStatus(Strict):
    dht: Health
    ultrasonic: Health
    noise: Health


class Timer(Strict):
    state: Literal["idle", "ready", "running", "paused", "finished"]
    remaining_s: int = Field(ge=0, le=5940)
    planned_s: int = Field(ge=0, le=5940)
    session_no: int = Field(ge=0, le=UINT32)


class Report(Strict):
    device_id: str = Field(min_length=1, max_length=64)
    boot_id: int = Field(ge=0, le=UINT32)
    seq: int = Field(ge=1)
    uptime_s: int = Field(ge=0)
    readings: Readings
    health: HealthStatus
    alerts: list[Alert] = Field(max_length=7)
    timer: Timer
    alarm_active: bool
    settings_version: int = Field(ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> Report:
        if len(set(self.alerts)) != len(self.alerts):
            raise ValueError("alerts must not repeat")
        r, h = self.readings, self.health
        if h.dht == "fail" and (r.temp_c is not None or r.humidity_pct is not None):
            raise ValueError("temp_c and humidity_pct must be null while dht has failed")
        if h.ultrasonic == "fail" and r.distance_cm is not None:
            raise ValueError("distance_cm must be null while ultrasonic has failed")
        if h.noise == "fail" and r.noise_db_est is not None:
            raise ValueError("noise_db_est must be null while noise has failed")
        return self


class Login(Strict):
    password: str = Field(max_length=256)
