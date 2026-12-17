"""Exact contract of suppression and perturbation (SW-28).

Earlier tests used a key that gives zero noise, so removing the perturbation broke
nothing. Here every key sum is chosen to land in a known noise band:
key % 256 -> 0..25: -2, 26..76: -1, 77..178: 0, 179..229: +1, 230..255: +2.
"""

import pytest

from sus_explorer import disclosure
from sus_explorer.disclosure import DisclosureError, KEY_FIELD, apply, check_age_group, perturb

K = 5
PLUS_TWO, MINUS_TWO, ZERO = 240, 0, 128


@pytest.mark.parametrize("key, expected", [(PLUS_TWO, 52), (MINUS_TWO, 48), (ZERO, 50), (200, 51), (50, 49)])
def test_perturbation_follows_the_key_band(key, expected):
    assert perturb(50, key, K) == expected


def test_perturbation_applies_at_the_threshold_and_never_goes_below_it():
    assert perturb(K, PLUS_TWO, K) == K + 2   # a visible count of exactly k is perturbed
    assert perturb(K, MINUS_TWO, K) == K      # but never shown below k
    assert perturb(K - 1, PLUS_TWO, K) == K - 1  # below k is not a visible count


@pytest.mark.parametrize("operation, data, field", [
    ("count", {"doses": 50, KEY_FIELD: PLUS_TWO}, "doses"),
    ("latency", {"n_valid": 50, "median_days": 1.0, KEY_FIELD: PLUS_TWO}, "n_valid"),
])
def test_every_scalar_count_is_perturbed_and_its_key_removed(operation, data, field):
    apply(operation, data, K)
    assert data[field] == 52 and KEY_FIELD not in data


def test_series_and_groups_are_perturbed_row_by_row():
    series = {"rows": [{"period": "2026-01", "doses": 50, KEY_FIELD: PLUS_TWO},
                       {"period": "2026-02", "doses": 50, KEY_FIELD: MINUS_TWO}]}
    apply("timeseries", series, K)
    assert [row["doses"] for row in series["rows"]] == [52, 48]
    assert all(KEY_FIELD not in row for row in series["rows"])

    groups = {"rows": [{"value": "A", "count": 50, KEY_FIELD: MINUS_TWO},
                       {"value": "B", "count": 50, KEY_FIELD: PLUS_TWO}],
              "total_after_filters": 100, "_total" + KEY_FIELD: PLUS_TWO}
    apply("group", groups, K)
    assert [(row["value"], row["count"]) for row in groups["rows"]] == [("B", 52), ("A", 48)]
    assert groups["total_after_filters"] == 102 and "_total" + KEY_FIELD not in groups


def test_every_small_cell_is_counted_and_flagged():
    series = {"rows": [{"period": p, "doses": 2, KEY_FIELD: ZERO} for p in ("2026-01", "2026-02")]
              + [{"period": "2026-03", "doses": 50, KEY_FIELD: ZERO}]}
    assert apply("timeseries", series, K) == 2
    groups = {"rows": [{"value": "A", "count": 3, KEY_FIELD: ZERO}, {"value": "B", "count": 80, KEY_FIELD: ZERO},
                       {"value": "C", "count": 90, KEY_FIELD: ZERO}],
              "total_after_filters": 173, "_total" + KEY_FIELD: ZERO}
    assert apply("group", groups, K) >= 1
    hidden = next(row for row in groups["rows"] if row["value"] == "A")
    assert hidden["count"] is None and hidden["suppressed"] is True
    latency = {"n_valid": 3, "median_days": 1.0, KEY_FIELD: ZERO}
    assert apply("latency", latency, K) == 1
    assert latency["n_valid"] is None and latency["median_days"] is None and latency["count_display"]


@pytest.mark.parametrize("low, high", [(None, None), (0, 4), (None, 4), (35, 39), (30, 39), (20, 59), (60, None), (80, None)])
def test_predefined_age_groups_are_allowed(low, high):
    check_age_group(low, high)


@pytest.mark.parametrize("low, high", [(None, 59), (0, 59), (35, 44), (37, 41), (70, None), (20, 60)])
def test_other_age_groups_are_refused(low, high):
    with pytest.raises(DisclosureError):
        check_age_group(low, high)


def test_explicit_threshold_wins_over_the_environment(monkeypatch):
    monkeypatch.setenv("SUS_MIN_CELL_COUNT", "11")
    assert disclosure.configured_min_cell_count(7) == 7
    assert disclosure.configured_min_cell_count(None) == 11
