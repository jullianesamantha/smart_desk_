"""Thresholds and intervals: defaults, bounds and validation.

contract/defaults.json is the single source of truth. The firmware copies it,
and tests/test_firmware_drift.py fails if the two disagree.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

CONTRACT_PATH = Path(__file__).resolve().parents[3] / "contract" / "defaults.json"

Settings = dict[str, float]


@dataclass(frozen=True)
class Contract:
    defaults: Settings
    bounds: dict[str, tuple[float, float]]
    integers: frozenset[str]
    rules: tuple[tuple[str, str, float], ...]


def load_contract(path: Path = CONTRACT_PATH) -> Contract:
    raw = json.loads(path.read_text(encoding="utf-8"))
    items = raw["settings"]
    return Contract(
        defaults={k: v["default"] for k, v in items.items()},
        bounds={k: (v["min"], v["max"]) for k, v in items.items()},
        integers=frozenset(k for k, v in items.items() if v.get("integer")),
        rules=tuple((r["low"], r["high"], r["gap"]) for r in raw["rules"]),
    )


def _fmt(n: float) -> str:
    return f"{n:g}"


def validate(contract: Contract, current: Settings, patch: dict[str, object]) -> tuple[Settings, dict[str, str]]:
    """Apply a partial update. Returns (merged, errors); on any error nothing should be saved."""
    merged = dict(current)
    errors: dict[str, str] = {}
    for key, value in patch.items():
        if key not in contract.bounds:
            errors[key] = "unknown setting"
            continue
        if isinstance(value, bool) or not isinstance(value, int | float):
            errors[key] = "must be a number"
            continue
        lo, hi = contract.bounds[key]
        if not lo <= value <= hi:  # also rejects NaN and infinity
            errors[key] = f"must be {_fmt(lo)}-{_fmt(hi)}"
            continue
        if key in contract.integers:
            if value != int(value):
                errors[key] = "must be a whole number"
                continue
            value = int(value)
        merged[key] = value
    if not errors:
        for low, high, gap in contract.rules:
            if merged[low] + gap > merged[high]:
                errors[low] = f"must be at least {_fmt(gap)} below the upper limit"
    return merged, errors
