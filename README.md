# Common Sense: smart study desk

| Folder | What it is |
|---|---|
| `SE/` | Firmware for the Arduino UNO R4 WiFi (PlatformIO) |
| `backend/` | FastAPI + SQLite server on your laptop: receives the desk's reports and serves the website |
| `backend/web/index.html` | The website |
| `contract/defaults.json` | Default thresholds and allowed ranges, the single source of truth |
| `docs/superpowers/specs/` | The design spec |

The desk reports to the laptop over Wi-Fi every few seconds and gets any changed settings back in the reply. It prints the same report on its USB cable, so if Wi-Fi fails at a demo, plugging the desk into the laptop keeps everything working.

## 1. Board

1. Copy `SE/include/secrets.example.h` to `SE/include/secrets.h` and fill it in:
   - Wi-Fi name and password (2.4 GHz only, such as your phone hotspot)
   - `BACKEND_HOST`, the laptop address the backend prints at startup
   - `DEVICE_TOKEN`, the same value as in `backend/.env`
   Without `secrets.h` the desk still builds and reports over USB only.
2. Open the `SE` folder in VS Code with PlatformIO, plug in the board and click Upload.
3. Optional check: open the Serial Monitor (115200 baud). You should see `Wi-Fi OK`, a sensor line every second and a JSON report every 3 s. **Close it afterwards**: the backend uses the USB port as its backup link.

The desk keeps working without Wi-Fi or the laptop: the timer, buttons, vibration motor and end-of-timer LED are all on the board.

## 2. Backend (laptop)

Needs Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
cd backend
cp .env.example .env        # then edit: set DESK_PASSWORD and DEVICE_TOKEN
uv sync                     # installs FastAPI, pyserial, uvicorn and the dev tools
uv run smartdesk            # starts the website on port 8000 and prints BACKEND_HOST for secrets.h
```

Open `http://localhost:8000` and sign in with `DESK_PASSWORD`.
Allow Python through the laptop firewall on port 8000, or the board (and other devices) cannot reach it.
If the desk is also plugged in by USB, the log says `Desk connected on COM…`; reports arriving both ways are counted once.

Checks (all should pass):

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
```

## 3. Before a demo

- Laptop and board on the same 2.4 GHz hotspot; check the printed `BACKEND_HOST` against `secrets.h` (it can change between sessions).
- Bring the USB cable as a backup, and keep the Serial Monitor closed.
- Calibrate noise: compare the serial `p2p` value with a phone dB meter, then set `NOISE_REF_P2P` and `NOISE_REF_DB` in the sketch.
- Test each failure banner: unplug the DHT11, block the distance sensor while sitting, disconnect the noise sensor's AO wire, power off the board.

## Demo without the hardware

`backend/tools/demo_desk.py` pretends to be the desk and plays a 2-minute story: live readings, a noise alert, slumping,
a DHT11 failure, the desk going offline, and a session ending with the alarm. It uses a separate `demo-data` folder,
so example data never mixes with your real history.

1. In `backend/.env`, add a line `DEVICE_TOKEN=` followed by 16+ random characters.
2. Terminal 1 (PowerShell):
   ```powershell
   $env:DESK_DATA_DIR="demo-data"; $env:SERIAL_PORT="off"; uv run smartdesk
   ```
3. Terminal 2:
   ```powershell
   $env:DESK_DATA_DIR="demo-data"; uv run python tools/demo_desk.py seed   # example past sessions for Insights
   uv run python tools/demo_desk.py run                                    # starts the story
   ```
4. Open `http://localhost:8000`, start a screen recording (Win+Alt+R, or OBS), and follow along.
   Terminal 2 prints each step as it happens. Delete the `demo-data` folder to start over.

## Data

Stored in `backend/data/desk.db`, with a backup at each start and once a day in `backend/data/backups/` (the last 7 are kept). To restore, stop the backend and copy a backup over `desk.db`. Only study sessions and sensor-failure episodes are kept, never raw readings.
