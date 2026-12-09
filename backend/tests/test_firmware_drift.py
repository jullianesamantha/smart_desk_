"""The board's compiled defaults and bounds must equal contract/defaults.json."""

import re
from pathlib import Path

from smartdesk.settings import load_contract

SKETCH = Path(__file__).resolve().parents[2] / "SE" / "src" / "smart_desk.ino"


def _array(source: str, name: str) -> list[str]:
    match = re.search(rf"{name}\[S_COUNT\]\s*=\s*\{{(.*?)\}};", source, re.S)
    assert match, f"{name} not found in the sketch"
    return [x.strip().strip('"') for x in match.group(1).split(",")]


def test_firmware_settings_match_the_contract():
    source = SKETCH.read_text(encoding="utf-8")
    c = load_contract()
    keys = _array(source, "SETTING_KEYS")
    assert keys == list(c.defaults), "key order differs"
    assert [float(x) for x in _array(source, "SETTING_DEFAULT")] == [float(c.defaults[k]) for k in keys]
    assert [float(x) for x in _array(source, "SETTING_MIN")] == [float(c.bounds[k][0]) for k in keys]
    assert [float(x) for x in _array(source, "SETTING_MAX")] == [float(c.bounds[k][1]) for k in keys]


def test_firmware_cross_field_rules_match():
    source = SKETCH.read_text(encoding="utf-8")
    body = re.search(r"RULES\[\]\[3\]\s*=\s*\{(.*?)\};", source, re.S)
    assert body
    names = {
        "S_TEMP_MIN": "temp_min_c",
        "S_TEMP_MAX": "temp_max_c",
        "S_HUM_MIN": "humidity_min_pct",
        "S_HUM_MAX": "humidity_max_pct",
        "S_DIST_MIN": "dist_min_cm",
        "S_DIST_MAX": "dist_max_cm",
    }
    rules = [(names[a], names[b], float(g)) for a, b, g in re.findall(r"\{(\w+),\s*(\w+),\s*(\d+)\}", body.group(1))]
    assert rules == [(lo, hi, float(gap)) for lo, hi, gap in load_contract().rules]


def test_no_credentials_in_the_sketch():
    source = SKETCH.read_text(encoding="utf-8")
    assert '#include "secrets.h"' in source
    assert "WIFI_PASS[]" not in source and "YOUR_PASSWORD" not in source
