"""USB link: line format and handling. Needs pydantic (installed by `uv sync`)."""

import json
from types import SimpleNamespace

import pytest
from helpers import T0, report, setup

from smartdesk.serial_bridge import MAX_LINE, find_port, handle_line, settings_line
from smartdesk.settings import load_contract


def line(r):
    return (json.dumps(r) + "\r\n").encode()


def ingester(tracker):
    calls = []

    def ingest(rep):
        calls.append(rep)
        return tracker.ingest(rep, T0 + 3 * len(calls))[0]

    return ingest, calls


def test_settings_line_is_in_contract_order():
    c = load_contract()
    assert settings_line(7, c.defaults) == b"S 7 20 24 40 60 35 35 50 60 500 3\n"
    assert settings_line(2, {**c.defaults, "dist_every_ms": 250.5}).split()[10] == b"250.5"


def test_settings_line_fits_the_uno_buffer_at_the_largest_values():
    c = load_contract()
    widest = {k: hi - 0.5 if k not in c.integers else hi for k, (_, hi) in c.bounds.items()}
    assert len(settings_line(99999, widest)) <= MAX_LINE


def test_first_report_gets_settings_back(tmp_path):
    _, _, t = setup(tmp_path)
    ingest, calls = ingester(t)
    out = handle_line(line(report(1, settings_version=0)), "desk-01", ingest)
    assert out == b"S 1 20 24 40 60 35 35 50 60 500 3\n" and len(calls) == 1
    assert handle_line(line(report(2, settings_version=1)), "desk-01", ingest) is None
    assert len(calls) == 2


@pytest.mark.parametrize(
    "raw",
    [b"T=22.4 H=48 p2p=12 raw=500-512\r\n", b'ice":1}\r\n', b"{not json\r\n", b"\xff\xfe\r\n", b"\r\n"],
)
def test_noise_and_partial_lines_are_ignored(tmp_path, raw):
    _, _, t = setup(tmp_path)
    ingest, calls = ingester(t)
    assert handle_line(raw, "desk-01", ingest) is None and calls == []


def test_invalid_or_foreign_reports_are_ignored(tmp_path):
    _, _, t = setup(tmp_path)
    ingest, calls = ingester(t)
    assert handle_line(line(report(1, readings={"temp_c": 500})), "desk-01", ingest) is None
    assert handle_line(line(report(1, device_id="desk-02")), "desk-01", ingest) is None
    assert calls == []


def test_find_port_picks_an_arduino():
    ports = [SimpleNamespace(device="COM1", vid=None), SimpleNamespace(device="COM4", vid=0x1A86)]
    assert find_port(ports) == "COM4"
    assert find_port([SimpleNamespace(device="COM1", vid=0x8087)]) is None
