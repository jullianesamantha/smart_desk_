"""USB link to the desk (Arduino Uno R3): JSON report lines in, short settings lines out."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import ValidationError

from .contract import Report

log = logging.getLogger("smartdesk.serial")
BAUD = 115200
# USB chips found on Uno R3 boards and clones: Arduino, Arduino.org, CH340, FTDI
ARDUINO_VIDS = {0x2341, 0x2A03, 0x1A86, 0x0403}
MAX_LINE = 60  # the Uno's receive buffer is 64 bytes

Ingest = Callable[[dict[str, Any]], dict[str, Any]]


def settings_line(version: int, settings: dict[str, float]) -> bytes:
    """'S <version> <v0> ... <v9>' in contract order, which the board's enum follows."""
    line = "S " + " ".join([str(version), *(f"{v:g}" for v in settings.values())]) + "\n"
    if len(line) > MAX_LINE:
        raise ValueError(f"settings line too long for the board ({len(line)} bytes)")
    return line.encode("ascii")


def handle_line(raw: bytes, device_id: str, ingest: Ingest) -> bytes | None:
    """Process one line from the board. Returns what to send back, if anything."""
    text = raw.decode("ascii", errors="replace").strip()
    if not text.startswith("{"):
        log.debug("desk: %s", text)  # calibration print or a partial line after connecting
        return None
    try:
        report = Report.model_validate(json.loads(text))
    except (ValueError, ValidationError) as e:
        log.warning("bad report from the desk ignored: %s", str(e).splitlines()[0])
        return None
    if report.device_id != device_id:
        log.warning("report from unknown desk %r ignored", report.device_id)
        return None
    reply = ingest(report.model_dump())
    return settings_line(reply["settings_version"], reply["settings"]) if "settings" in reply else None


def find_port(ports: Iterable[Any]) -> str | None:
    for p in ports:
        if p.vid in ARDUINO_VIDS:
            return str(p.device)
    return None


class Bridge(threading.Thread):
    def __init__(self, port: str, device_id: str, ingest: Ingest) -> None:
        super().__init__(name="desk-serial", daemon=True)
        self.port, self.device_id, self.ingest = port, device_id, ingest
        self.stop = threading.Event()

    def run(self) -> None:
        import serial
        from serial.tools.list_ports import comports

        warned = False
        while not self.stop.is_set():
            port = find_port(comports()) if self.port == "auto" else self.port
            if port is None:
                if not warned:
                    log.warning("No Arduino found on USB. Plug in the desk, or set SERIAL_PORT in backend/.env")
                    warned = True
                self.stop.wait(3)
                continue
            warned = False
            try:
                with serial.Serial(port, BAUD, timeout=1) as conn:  # opening it restarts the Uno
                    log.info("Desk connected on %s", port)
                    while not self.stop.is_set():
                        raw = conn.readline()
                        if not raw:
                            continue
                        try:
                            out = handle_line(raw, self.device_id, self.ingest)
                        except Exception:  # one bad report must not stop the link
                            log.exception("could not process a report from the desk")
                            continue
                        if out:
                            conn.write(out)
            except (serial.SerialException, OSError) as e:
                log.warning("Desk connection on %s lost or busy (close the Serial Monitor if it is open): %s", port, e)
                self.stop.wait(3)
