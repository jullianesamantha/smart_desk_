# Smart Desk: data contract and backend design

Status: DRAFT, waiting for approval.
Date: 2026-12-03. Project: "Sensor" (Arduino UNO R4 WiFi + "Common Sense" website).

## Changes 2026-12-09

- Board: Arduino UNO R4 WiFi, reporting over Wi-Fi as in sections 5 and 6. The same JSON report is also printed on USB; the backend reads it there as a backup link (pyserial, `SERIAL_PORT` in `.env`, default `auto`), and settings go back as `S <version> <v0> ... <v9>` (max 60 bytes). Reports that arrive both ways share boot ID and sequence number, so they are counted once.
- Without `secrets.h` the firmware builds for USB only.
- Alarm outputs follow the team's circuit slides: coin vibration motor on A1 through an NPN transistor (1 kΩ base resistor, 1N4007 across the motor); end-of-timer LED switched by the relay on D13 (COM to 5 V, NO through 220 Ω). No alert LEDs on the desk; alerts show on the website.
- Wake-up alarm (from the team report): while the timer runs and someone is present, a distance below `dist_min_cm` for 10 s fires the same alarm. Fixed at 10 s in firmware, not a website setting.

## 1. Intent

The desk board (DHT11, PIR, KY-038 noise, HC-SR04 distance, TM1637 timer, LEDs, vibration motor, relay) currently only reports over Serial. The website (`smart-desk.html`) is a front-end simulation with random numbers. The goal is to connect them through a small backend that runs on the owner's laptop, so the website shows the real desk, lets the owner adjust thresholds, raises an alert when a sensor fails, and learns from past study sessions.

## 2. Goals, non-goals, anti-goals

**Goals**
- A single written data contract between board, backend and website.
- Default thresholds are the optimum values and always hold as defaults. Users can move them within bounds, and "Defaults" restores them exactly.
- Sensor failure (DHT11, ultrasonic, noise sensor, board offline) raises a banner on the website.
- The backend remembers study sessions and errors, learns simple patterns, and stores nothing twice.
- Low storage and RAM use.
- Wi-Fi credentials and tokens live in a gitignored `secrets.h`, never in the sketch.

**Non-goals**
- Cloud hosting, HTTPS, multiple desks or users, accounts.
- Machine learning (statistics and written suggestions only).
- The website features the board does not have: light sensor and lamp, focus/rest cycle, focus lock, slump-hold wake-up alarm.
- A sensor-failure alert on the desk itself (website banner only).
- Controlling the timer from the website. The website only displays it.
- Storing raw readings, remote alarm silence, EEPROM persistence of settings.

**Anti-goals (failure even if it "works")**
- The website can push a threshold outside its bounds.
- A retried or duplicated report double-counts a session, error or sample.
- A failed sensor's stale value keeps showing as live.
- The timer, buttons, LEDs or alarm stall because the laptop is unreachable.
- A secret ends up in git.

## 3. Constraints

- UNO R4 WiFi joins 2.4 GHz networks only, and not enterprise (802.1X) networks. The demo uses the owner's phone hotspot.
- The laptop's address on the hotspot can change between sessions. The board needs it in `secrets.h`.
- Plain HTTP on the private hotspot (no TLS on the board).
- The board has limited RAM. It must not buffer history.
- Rigor tier: Tier 1, lite. Real data is only the owner's own room readings and study times. The security floor still applies (no hardcoded secrets, authentication, input validation at boundaries, a backup story). Promote to the full posture if the server is ever exposed to the internet or gets a second user.

## 4. Approaches and decisions

**Approaches considered**
1. FastAPI (Python) + SQLite, one process serving the API and the website. **Chosen.** The contract becomes a typed schema that rejects bad reports at the door, and defaults and bounds are enforced in one place.
2. Node (Express) + SQLite. Same shape, one language with the site, but looser contract checking.
3. Board serves its own JSON and the site reads it directly. Rejected: a dead board cannot report itself offline, nothing persists, one visitor at a time.

**Decided by the owner**
- Defaults: 20-24 °C, 40-60 % humidity, noise at most 35 dB, distance 35-50 cm.
- Contract covers only what the board does today. The website is trimmed to match.
- Backend runs on the owner's laptop. One desk, one user, simple password.
- Sensor failures that count: DHT11 repeated invalid reads, ultrasonic repeated no-echo, noise sensor flat or out of range, board offline. Alert shows as a website banner.
- Backend remembers study sessions and errors, deduplicated, with low storage and RAM. "Learning" means statistics plus simple written suggestions.
- Option 1 (FastAPI + SQLite).
- The website only displays the timer. It never controls it.

**Calls made by the author (review these)**
1. The report interval is a user setting (`report_every_s`, default 3 s, allowed 2 to 30). Offline means no report for 5 report intervals (15 s at the default), so it follows the setting instead of being a separate one.
2. Plain HTTP on the hotspot. The session cookie therefore has no `Secure` flag.
3. New firmware dependency: ArduinoJson (pin an exact version, verify it builds on `renesas-ra`).
4. Setting bounds in section 6.4.
5. Presence hold raised from the 6 s test value to 60 s, as the firmware's own comment says for the prototype.
6. Ultrasonic failure is judged only while the PIR says someone is present.
7. Noise failure: flat or pinned for 30 s.
8. The board sends a `session_no` counter so session identity needs no guessing by the server.
9. Early endings for insights count only `reset` and `abandoned`, never `restarted` or `interrupted`.
10. Insights need at least 5 sessions and use 5 fixed rules.
11. A new "Insights" tab on the website.
12. Open session is flushed to disk every 30 s.
13. Password and tokens come from a gitignored `.env`. Login is throttled.
14. Repo layout in section 8.1, and one `contract/defaults.json` as the single source of truth for defaults, with a drift test instead of code generation.

## 5. Architecture

```
 Board (R4 WiFi) --POST /device/report every report_every_s--> FastAPI --> SQLite
        ^         <-- reply: settings (if changed) ---  |         (sessions, errors, settings)
        |                                               +--> serves the website (static) + JSON API
 Website (browser) --polls GET /state every 2 s, PUT /settings-->
```

The board is always the authority for the timer. The server is the authority for settings. The board never depends on the server to run: with no network it uses its compiled defaults and keeps timing, alerting and driving LEDs, vibration and relay.

## 6. Data contract (version 1, all paths under `/api/v1`)

### 6.1 Conventions
- JSON, UTF-8, `Content-Type: application/json`. Unknown fields are rejected (422).
- Units are in field names. A missing measurement is `null`, never a sentinel (the firmware's internal `999` distance must never go on the wire).
- Timestamps from the server are ISO 8601 UTC. The board has no clock and sends none.
- Errors: `{"error": {"code": "validation_failed", "fields": {"noise_max_db": "must be 30-90"}}}`. Codes: `validation_failed` (422), `unauthorized` (401), `forbidden` (403),, `rate_limited` (429).

### 6.2 Board to server: `POST /device/report`
Header: `Authorization: Bearer <DEVICE_TOKEN>`.

```json
{
  "device_id": "desk-01",
  "boot_id": 3041876,
  "seq": 1842,
  "uptime_s": 5526,
  "readings": {
    "temp_c": 22.4,
    "humidity_pct": 48,
    "noise_db_est": 31,
    "distance_cm": 41,
    "present": true
  },
  "health": { "dht": "ok", "ultrasonic": "ok", "noise": "ok" },
  "alerts": [],
  "timer": { "state": "running", "remaining_s": 1320, "planned_s": 1800, "session_no": 7 },
  "alarm_active": false,
  "settings_version": 4
}
```

| Field | Rule |
|---|---|
| `device_id` | Must equal the configured device, else 403. |
| `boot_id` | Random-ish uint32 chosen once per boot. Changes on every reboot. |
| `seq` | Starts at 1 each boot, +1 per report. `(boot_id, seq)` identifies a report. |
| `temp_c` | -40 to 80, or `null` when `health.dht` is `fail`. |
| `humidity_pct` | 0 to 100, or `null` when DHT failed. |
| `noise_db_est` | 0 to 130 (an estimate; KY-038 is not a dB meter), or `null` when noise failed. |
| `distance_cm` | 2 to 500, or `null` when there is no echo or ultrasonic failed. |
| `health.*` | `"ok"` or `"fail"`. |
| `alerts[]` | Subset of `temp_low, temp_high, humidity_low, humidity_high, noise_high, too_close, too_far`, no repeats. Alerts for a failed sensor are suppressed. |
| `timer.remaining_s`, `planned_s` | 0 to 5940 (99 min). `planned_s` is the firmware's `initialSec`. |
| `timer.state` | `idle`, `ready`, `running`, `paused` or `finished`, reported by the board. `paused` means a session is in progress but stopped; `finished` lasts from the timer reaching zero until the next change. |
| `timer.session_no` | Integer the board increments each time it begins a fresh run (start from ready/finished, or long-press restart). |
| `settings_version` | Version of the settings the board is running. `0` means compiled defaults, not yet synced. |

The board reports the timer state itself (changed during implementation: the ±1-minute buttons change `remaining_s` mid-session, so a state derived on the server from the numbers would split one session in two).

### 6.3 Server to board: reply (HTTP 200)
```json
{
  "ok": true,
  "settings_version": 5,
  "settings": { "temp_min_c": 20, "temp_max_c": 24, "humidity_min_pct": 40, "humidity_max_pct": 60,
                "noise_max_db": 35, "dist_min_cm": 35, "dist_max_cm": 50,
                "dht_every_s": 60, "dist_every_ms": 500, "report_every_s": 3 }
}
```
- `settings` is present only when the board's reported `settings_version` differs. The board validates and clamps every value against the bounds in 6.4 before applying. An invalid value is ignored.

### 6.4 Settings: defaults and bounds
Single source of truth: `contract/defaults.json`. The website reads defaults and bounds from `GET /settings`, never hardcodes them.

| Setting | Default | Allowed |
|---|---|---|
| `temp_min_c` | 20 | 10 to 30 |
| `temp_max_c` | 24 | 15 to 35 |
| `humidity_min_pct` | 40 | 20 to 60 |
| `humidity_max_pct` | 60 | 40 to 90 |
| `noise_max_db` | 35 | 30 to 90 |
| `dist_min_cm` | 35 | 10 to 60 |
| `dist_max_cm` | 50 | 30 to 150 |
| `dht_every_s` | 60 | 2 to 600 |
| `dist_every_ms` | 500 | 100 to 5000 |
| `report_every_s` | 3 | 2 to 30 |

Cross-field rules: `temp_min_c + 1 <= temp_max_c`, `humidity_min_pct + 5 <= humidity_max_pct`, `dist_min_cm + 5 <= dist_max_cm`.
Defaults hold true: the board boots on compiled defaults, falls back to them if a received value is missing or invalid, and `POST /settings/reset` restores exactly `defaults.json`. A drift test fails if the firmware's compiled defaults differ from `defaults.json`.

### 6.5 Sensor health and failure rules (evaluated on the board)
| Sensor | Becomes `fail` | Recovers | While failed |
|---|---|---|---|
| `dht` | 3 consecutive failed reads. After the first failure, retry every 5 s instead of every `dht_every_s`. | First valid read. | `temp_c`, `humidity_pct` are `null`; temp and humidity alerts suppressed. |
| `ultrasonic` | No echo continuously for 5 s while `present` is true. | First valid echo. | `distance_cm` is `null`; posture alerts suppressed. |
| `noise` | Window reading pinned (peak-to-peak 0, or raw ADC at or below 2 or at or above 1021) continuously for 30 s. | First window that is not pinned. | `noise_db_est` is `null`; noise alert suppressed. |
| board offline | Evaluated on the server: no report for 5 report intervals (15 s at the default). While a new `report_every_s` has not yet been applied by the board (reported `settings_version` is behind), the server uses the larger of the old and new interval. | Next valid report. | State shows offline, controls disabled. |

Each failure opens one **error episode** (6.7). Banner text: "DHT11 (temperature and humidity) is not responding", "Distance sensor is not responding", "Noise sensor looks disconnected", "Desk is offline".

### 6.6 Website API (cookie session)
| Method and path | Purpose |
|---|---|
| `POST /login` `{password}` | Sets session cookie (HttpOnly, SameSite=Strict, 12 h). 5 failures per minute per client, then 429. |
| `POST /logout` | Clears the cookie. |
| `GET /state` | Live state, polled every 2 s (below). |
| `GET /settings` | `{version, settings, defaults, bounds}`. |
| `PUT /settings` | Partial update, validated against 6.4, bumps version. 422 on any violation, nothing applied. |
| `POST /settings/reset` | Restore defaults, bump version. |
| `GET /sessions?limit=20&before=<id>` | Past sessions, newest first. |
| `GET /errors?limit=20&open=true` | Error episodes. |
| `GET /insights` | Statistics and suggestions. |
| `GET /` | The website (static file). |

`GET /state`:
```json
{
  "device": { "id": "desk-01", "online": true, "last_seen_s_ago": 2 },
  "readings": { "temp_c": 22.4, "humidity_pct": 48, "noise_db_est": 31, "distance_cm": 41, "present": true },
  "health": { "dht": "ok", "ultrasonic": "ok", "noise": "ok" },
  "alerts": [],
  "timer": { "state": "running", "remaining_s": 1320, "planned_s": 1800 },
  "alarm_active": false,
  "open_errors": [ { "kind": "dht_failure", "since": "2026-12-03T10:21:05Z" } ],
  "settings_version": 4,
  "settings_applied": true
}
```
When offline, `readings` values are `null` and `open_errors` includes `device_offline`.

### 6.7 Stored objects
**Session** (one row per study session, no raw readings):
`id, device_id, boot_id, session_no, started_at, ended_at, ended_reason, planned_s, focus_s, paused_s, present_s, alert_s` (seconds per alert kind), `last_alert_before_end` (kind active in the final 120 s, or null), `sensor_stats` (min/avg/max for temp, humidity, noise, distance, kept as running aggregates).
`ended_reason`: `completed` (timer reached zero), `reset` (timer set back to ready), `abandoned` (paused more than 10 min), `restarted` (next `session_no` appeared), `interrupted` (offline over 5 min or `boot_id` changed). Only running seconds count toward `focus_s`.

**Error episode** (one row per failure, not per failed read): `id, device_id, kind, started_at, ended_at (null while open), boot_id`. `kind` is `dht_failure, ultrasonic_failure, noise_failure, device_offline`.

**Insights** (`GET /insights`):
```json
{
  "sessions_counted": 12, "min_sessions": 5,
  "stats": { "completion_rate": 0.58, "avg_focus_min": 21, "avg_planned_min": 30,
             "present_ratio": 0.93, "best_time_of_day": "morning", "most_common_alert": "noise_high" },
  "suggestions": [ { "id": "noise_early_end",
                     "text": "Noise ends most of your early sessions. Try a quieter spot or a shorter session.",
                     "evidence": "5 of 7 early endings had a noise alert in the last 2 minutes" } ]
}
```

## 7. Backend design

### 7.1 Processing a report
1. Authenticate the device token, validate against the schema, check `device_id`.
2. Duplicate guard: in memory, per `(device_id, boot_id)`, remember the highest `seq`. A report with `seq` at or below it gets the normal reply but is not aggregated.
3. Update the in-memory ring buffer (last 100 reports) used by `/state`.
4. Update health: open or close error episodes (7.3).
5. Update the open session (7.2).
6. Compute the reply (settings if version differs).
Time is attributed using the gap since the previous report, capped at twice the report interval in effect, so an outage is never counted as study time.

### 7.2 Sessions
Open a session when a report shows `running` with a `session_no` not seen before for that `(device_id, boot_id)`. While running, add the gap to `focus_s`, to `present_s` if present, to `alert_s[kind]` for each active alert, and update the min/avg/max aggregates. While paused, add to `paused_s`. Close with the reasons in 6.7. The row is unique on `(device_id, boot_id, session_no)` and inserted with `ON CONFLICT DO NOTHING`, so replays and server restarts cannot create a second row. The open session is flushed every 30 s. After a server restart an open row older than 5 min is closed as `interrupted`.

### 7.3 Error episodes and the offline watchdog
A partial unique index on `(device_id, kind) WHERE ended_at IS NULL` guarantees at most one open episode per kind. A failing report opens an episode only if none is open. A healthy report closes it. A background task checks every 5 s and opens `device_offline` when the last report is older than 5 report intervals (15 s at the default; see 6.5 for the interval used during a change).

### 7.4 Insights rules (deterministic, no ML)
Needs at least 5 sessions that did not end `restarted` or `interrupted`, otherwise it returns no suggestions and how many more are needed. Each rule needs at least 3 qualifying cases, and the top 3 by strength are shown with their evidence:
1. `noise_early_end`: at least half of early endings (`reset`, `abandoned`) had `noise_high` in the last 120 s.
2. `air_early_end`: same test for temperature or humidity alerts.
3. `posture`: typical share of focus time with `too_close` is at least 20 %.
4. `session_length`: average `focus_s` is under 70 % of `planned_s`; suggest a shorter planned length.
5. `time_of_day`: one time-of-day bucket completes at least 20 points more often than the rest.

### 7.5 Security, secrets, storage
- Server config from a gitignored `backend/.env` (`DESK_PASSWORD`, `SESSION_SECRET`, `DEVICE_TOKEN`, `DEVICE_ID`), with a committed `.env.example`. Constant-time comparisons. Secrets never logged.
- State-changing endpoints accept only `application/json`. Parameterised SQL only.
- Storage: no raw readings on disk. About 1 KB per session and about 100 bytes per error episode, so a few MB per year at 10 sessions a day. RAM: the 100-report ring buffer plus one open session.
- SQLite in WAL mode. Backup: SQLite online backup to `data/backups/desk-YYYYMMDD.db` at startup and daily, keep 7. A test restores a backup and compares row counts.
- Structured logs. A failing check or an internal error is logged and returned as 5xx, never swallowed into an empty result.

## 8. Layout and tooling

### 8.1 Layout
```
SE/                          existing PlatformIO firmware
  src/smart_desk.ino
  include/secrets.example.h  committed placeholders
  include/secrets.h          gitignored
backend/
  pyproject.toml  .env.example
  src/smartdesk/  main.py contract.py settings.py db.py sessions.py episodes.py insights.py auth.py watchdog.py
  tests/
  web/index.html             the trimmed website
contract/
  defaults.json  examples/*.json
```
Tooling: `src/` layout, `uv`, `ruff` (lint and format), `pyright` (strict), `pytest`, `pre-commit` with a secret scan. Contract types are Pydantic models, so there is no untyped dict across a boundary.

### 8.2 `secrets.h`
```c
#pragma once
#define WIFI_SSID     "your-hotspot"
#define WIFI_PASS     "your-password"
#define BACKEND_HOST  "192.168.x.x"   // laptop address on the hotspot (server prints it at startup)
#define BACKEND_PORT  8000
#define DEVICE_ID     "desk-01"
#define DEVICE_TOKEN  "long-random-string"
```
The sketch includes it behind `#if __has_include("secrets.h")` with an `#error` telling the user to copy `secrets.example.h`. Add `include/secrets.h` to `.gitignore` (and save that file with LF endings). Rotate the Wi-Fi password if the current sketch with real values was ever shared or committed.

## 9. Firmware changes
1. `platformio.ini`: switch to `renesas-ra` and `uno_r4_wifi`, add ArduinoJson (pinned), delete the stale AVR `.pio` build output. Confirm the DHT, Adafruit Unified Sensor and TM1637 libraries build for the R4.
2. Enable the WiFiS3 code. Non-blocking connect and reconnect (retry about every 10 s). Remove hardcoded credentials.
3. Report every `report_every_s` (default 3 s) with short network timeouts (about 1 s). After 3 consecutive failures slow to every 15 s, or `report_every_s` if that is longer, until one succeeds. The timer, buttons, LEDs, alarm and noise window must never wait on the network.
4. Build the report JSON, apply settings (clamped), track `boot_id`, `seq`, `session_no`.
5. Implement the sensor-health rules in 6.5. Stop keeping stale DHT values. Suppress alerts for failed sensors.
6. Read thresholds and intervals from a settings struct initialised from compiled defaults instead of `const`. Enforce a minimum for `dist_every_ms` (fixes `dist 1` starving the loop).
7. `PRESENCE_HOLD_MS` to 60 s.
8. Housekeeping found in review: duplicate lines in `setup()`, unused `t0`, set the relay output level before `pinMode`, and resolve the contradictory `RELAY_ACTIVE_LOW` comment against the real relay module.

## 10. Website changes (trim and connect)
- Remove: light sensor and lamp (card, setting, readout), focus/rest cycle and break length, "focus locked" gating, slump-hold wake-up setting and "Wake up" overlay logic, the "Try a stuffy room / slumping" simulator, the fake sensor engine, local presets.
- Replace with real data: polling `/state` every 2 s. The ring shows the board's `remaining_s`. Calibrate uses range fields for temperature, humidity and distance (min and max), and noise max, plus the three speed settings (`dht_every_s`, `dist_every_ms`, and `report_every_s` for how often the desk reports to the website) under "Fine-tune sensors", with defaults and bounds from `GET /settings`. "Defaults" calls `/settings/reset`.
- The timer is display-only. Remove Start, Pause, Reset and the session-length slider from the dashboard, the Start button and "25 min / 5 min rest" text from the home panel (replace with live status and a link to the dashboard), and "Save & start" from Calibrate. The desk's buttons and Serial stay the only timer controls.
- Add: login screen, failure banner (6.5), offline banner, "Time's up" state when the alarm is active, an **Insights** tab (sessions list, errors, statistics, suggestions).
- Fix the "Explore" copy to match the hardware: remove the light sensor card, add PIR presence, describe the alarm as vibration plus relay at timer end.
- Preserve typed input after a failed save. Show loading, error and empty states separately.

## 11. Verification
**Automated** (`ruff check`, `ruff format --check`, `pyright`, `pytest` all green): schema accept and reject cases; settings bounds and cross-field rules; reset restores `defaults.json`; drift test between firmware defaults and `defaults.json`; replayed `seq` counted once; retried report counted once; one open error episode per kind and closing on recovery; offline watchdog; session lifecycle for every `ended_reason`; server restart mid-session leaves one row; insights rules including the under-5-sessions case; login throttle; auth required on every non-login route; backup restore.
**Hardware checklist** (read the server log after each): board with backend off still times, lights and alarms; backend start gives online within two report intervals; threshold change reaches the board within two reports; Defaults restores; unplug DHT11 gives banner, replug clears it; block or disconnect HC-SR04 with someone present gives banner in about 5 s; disconnect noise AO gives banner in about 30 s; power off board gives offline banner in about 15 s; drop Wi-Fi mid-run loses no timer ticks; full 1-minute session writes exactly one row.

## 12. Risks and items left to the builder
- Plain HTTP means the password and token cross the hotspot unencrypted. Acceptable for a private demo hotspot, not beyond it.
- Noise and ultrasonic failure rules may false-trigger on real hardware. Log raw values in a quiet room and an empty room first, then tune the thresholds in 6.5.
- `noise_db_est` accuracy depends on calibrating `NOISE_REF_P2P` and `NOISE_REF_DB` against a phone dB meter. A 35 dB default is below what a KY-038 can resolve reliably, so expect the noise alert to need field tuning.
- A PIR does not see someone sitting perfectly still, so `present_s` can be understated.
- Laptop firewall must allow the chosen port. Consider mDNS only after confirming the R4 can resolve it.
- Exact session state-machine edge cases (the +1/-1 minute buttons while running, long-press restart) are covered by the transitions in 6.7 and must each get a test.
