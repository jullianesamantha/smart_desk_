import math

from smartdesk.settings import load_contract, validate

C = load_contract()


def test_defaults_are_the_optimum_ranges():
    d = C.defaults
    assert (d["temp_min_c"], d["temp_max_c"]) == (20, 24)
    assert (d["humidity_min_pct"], d["humidity_max_pct"]) == (40, 60)
    assert d["noise_max_db"] == 35
    assert (d["dist_min_cm"], d["dist_max_cm"]) == (35, 50)
    assert d["report_every_s"] == 3


def test_defaults_pass_their_own_validation():
    merged, errors = validate(C, C.defaults, dict(C.defaults))
    assert errors == {} and merged == C.defaults


def test_valid_partial_update_merges():
    merged, errors = validate(C, C.defaults, {"temp_max_c": 26, "report_every_s": 10})
    assert errors == {}
    assert merged["temp_max_c"] == 26 and merged["report_every_s"] == 10 and merged["temp_min_c"] == 20


def test_out_of_bounds_and_bad_types_are_rejected():
    _, errors = validate(C, C.defaults, {"noise_max_db": 95, "temp_min_c": "21", "dist_min_cm": True, "nope": 1})
    assert errors == {
        "noise_max_db": "must be 30-90",
        "temp_min_c": "must be a number",
        "dist_min_cm": "must be a number",
        "nope": "unknown setting",
    }


def test_nan_and_infinity_are_rejected():
    _, errors = validate(C, C.defaults, {"temp_max_c": math.nan, "report_every_s": math.inf})
    assert set(errors) == {"temp_max_c", "report_every_s"}


def test_integer_settings_reject_fractions_but_accept_whole_floats():
    _, errors = validate(C, C.defaults, {"report_every_s": 2.5})
    assert errors == {"report_every_s": "must be a whole number"}
    merged, errors = validate(C, C.defaults, {"report_every_s": 4.0})
    assert errors == {} and merged["report_every_s"] == 4 and isinstance(merged["report_every_s"], int)


def test_report_interval_floor_is_two_seconds():
    _, errors = validate(C, C.defaults, {"report_every_s": 1})
    assert errors == {"report_every_s": "must be 2-30"}


def test_cross_field_rules():
    _, errors = validate(C, C.defaults, {"temp_min_c": 24})
    assert errors == {"temp_min_c": "must be at least 1 below the upper limit"}
    _, errors = validate(C, C.defaults, {"dist_min_cm": 48})
    assert "dist_min_cm" in errors
    _, errors = validate(C, C.defaults, {"humidity_min_pct": 55, "humidity_max_pct": 60})
    assert errors == {}
