"""Statistical disclosure control for the counts shown to users.

Rules (documented in README.md):

* A positive count below ``MIN_CELL_COUNT`` is suppressed and shown as "menos de 5".
  Zero is not a small cell: it says nothing about any person.
* Complementary suppression: a breakdown never shows a total from which a suppressed
  cell could be recovered by subtraction. When the hidden remainder (total minus the
  visible cells) is positive but below the threshold, the total is hidden too.
* Latency percentiles over fewer than the threshold of records are suppressed, since
  with so few records a percentile is an individual value.
* Age filters and the age breakdown use 5-year bands, never exact ages.
* Temporal series: a suppressed month becomes an unavailable observation, so the
  existing "no differences across gaps" rule also blocks reconstructing it from deltas.

* Cell-key perturbation: every record carries a random key (0..255) drawn once at
  publication. Every displayed count n >= k becomes max(k, n + noise), where noise in
  [-MAX_NOISE, +MAX_NOISE] is a fixed function of the sum of the keys of the records
  counted. The same records always give the same value (repeating a query does not
  average the noise away), while two different counts carry independent noise, so the
  difference of two queries no longer reveals a small cell exactly.
* Age filters are limited to predefined groups (single 5-year bands, decades, 20–59,
  60+, 80+), which caps the number of ways a band can be isolated by subtraction.

Threat model: any user of the interface, with any number of sessions, who sees only
aggregates and wants the exact count of a cell with 1..k-1 records. Guaranteed: no
such cell is displayed; no single query or pair of queries reveals it exactly.
Not guaranteed: averaging the differences of many distinct query pairs can narrow it
down (this is not formal differential privacy). The query rate limit bounds that
effort; a formal guarantee needs a global privacy budget, a product decision.
"""
from __future__ import annotations

import os

DEFAULT_MIN_CELL_COUNT = 5
LABEL = "menos de 5"
SECONDARY_LABEL = "suprimido"
AGE_BAND_YEARS = 5
MAX_AGE = 200
SUPPRESSION_WARNING = (
    "Valores menores que {k} foram suprimidos para proteger a privacidade; "
    "o total também pode ter sido ocultado para que não seja possível recuperá-los por subtração."
)
AGE_WARNING = (
    "A faixa etária foi ajustada para {low}–{high} anos (faixas de {width} anos) "
    "para proteger a privacidade."
)


def configured_min_cell_count(explicit: int | None = None) -> int:
    """Threshold from code or ``SUS_MIN_CELL_COUNT``; it can be raised, never below 5."""
    raw = explicit if explicit is not None else os.getenv("SUS_MIN_CELL_COUNT")
    if raw is None or raw == "":
        return DEFAULT_MIN_CELL_COUNT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError("SUS_MIN_CELL_COUNT deve ser inteiro") from None
    if value < DEFAULT_MIN_CELL_COUNT:
        raise ValueError(f"SUS_MIN_CELL_COUNT não pode ser menor que {DEFAULT_MIN_CELL_COUNT}")
    return value


def is_small(count, k: int) -> bool:
    return isinstance(count, int) and not isinstance(count, bool) and 0 < count < k


def snap_age_range(age_min: int | None, age_max: int | None) -> tuple[int | None, int | None, bool]:
    """Widen an age filter to whole 5-year bands. Returns (min, max, changed)."""
    low, high = age_min, age_max
    if age_min is not None:
        low = (age_min // AGE_BAND_YEARS) * AGE_BAND_YEARS
    if age_max is not None:
        high = min(((age_max // AGE_BAND_YEARS) + 1) * AGE_BAND_YEARS - 1, MAX_AGE)
    return low, high, (low, high) != (age_min, age_max)


def age_warning(low: int | None, high: int | None) -> str:
    return AGE_WARNING.format(low=0 if low is None else low,
                              high="+" if high is None else high, width=AGE_BAND_YEARS)


def suppress_count(data: dict, k: int) -> int:
    count = data.get("doses")
    if is_small(count, k):
        data.update(doses=None, suppressed=True, count_display=LABEL)
        return 1
    return 0


def suppress_timeseries(data: dict, k: int) -> int:
    suppressed = 0
    for row in data.get("rows", []):
        if is_small(row.get("doses"), k):
            row["doses"] = None
            suppressed += 1
    return suppressed


def suppress_groups(data: dict, k: int) -> int:
    rows = data.get("rows", [])
    suppressed = 0
    for row in rows:
        if is_small(row.get("count"), k):
            row.update(count=None, count_display=LABEL, suppressed=True)
            suppressed += 1
    total = data.get("total_after_filters")
    hide_total = False
    if isinstance(total, int):
        shown = sum(row["count"] for row in rows if isinstance(row.get("count"), int))
        hidden = total - shown
        # hidden == 0: nothing was withheld. hidden >= k: no single withheld cell is
        # recoverable. Otherwise the total would reveal a small remainder.
        hide_total = hidden != 0 and hidden < k
    if suppressed:
        # Secondary suppression: hide the smallest visible cell too, so that the small
        # ones cannot be pinned down by subtraction (two cells adding up to 2*(k-1)
        # could only be k-1 and k-1).
        visible = [row for row in rows if isinstance(row.get("count"), int) and row["count"] >= k]
        if visible:
            min(visible, key=lambda row: row["count"]).update(
                count=None, count_display=SECONDARY_LABEL, suppressed=True)
            suppressed += 1
        else:
            hide_total = isinstance(total, int)
    if hide_total:
        data["total_after_filters"] = None
        data["total_suppressed"] = True
        suppressed += 0 if suppressed else 1
    return suppressed


def suppress_latency(data: dict, k: int) -> int:
    if is_small(data.get("n_valid"), k):
        data.update(n_valid=None, median_days=None, p90_days=None, p95_days=None,
                    suppressed=True, count_display=LABEL)
        return 1
    return 0


def apply(operation: str, data: dict, k: int) -> int:
    """Suppress, then perturb, the counts in ``data`` in place; return the suppressions.

    Suppression decides on the true counts; the values left visible are perturbed with
    the cell keys the executor attached (``_cell_key`` fields), which are then removed.
    """
    handlers = {"count": suppress_count, "timeseries": suppress_timeseries,
                "group": suppress_groups, "latency": suppress_latency}
    suppressed = handlers[operation](data, k)
    if operation == "count":
        data["doses"] = perturb(data.get("doses"), data.pop(KEY_FIELD, None), k)
    elif operation == "latency":
        data["n_valid"] = perturb(data.get("n_valid"), data.pop(KEY_FIELD, None), k)
    elif operation == "timeseries":
        for row in data.get("rows", []):
            row["doses"] = perturb(row.get("doses"), row.pop(KEY_FIELD, None), k)
    else:
        for row in data.get("rows", []):
            row["count"] = perturb(row.get("count"), row.pop(KEY_FIELD, None), k)
        total_key = data.pop("_total" + KEY_FIELD, None)
        data["total_after_filters"] = perturb(data.get("total_after_filters"), total_key, k)
        # Rank by what is shown: the true order would leak which of two equal values is larger.
        data.get("rows", []).sort(key=lambda row: -1 if row.get("count") is None else row["count"],
                                  reverse=True)
    return suppressed


KEY_FIELD = "_cell_key"
MAX_NOISE = 2
PERTURBATION_METHOD = "cell_key_v1"
PERTURBATION_NOTICE = (
    "Para proteger a privacidade, cada contagem exibida pode diferir do valor real em até "
    f"{MAX_NOISE} registros; a mesma consulta sempre mostra o mesmo valor."
)
# key sum mod 256 -> noise: -2 (10 %), -1 (20 %), 0 (40 %), +1 (20 %), +2 (10 %).
_NOISE = [-2] * 26 + [-1] * 51 + [0] * 102 + [1] * 51 + [2] * 26


def noise(key_sum: int) -> int:
    return _NOISE[int(key_sum) % 256]


def perturb(count, key_sum, k: int):
    """Displayed value of a visible count; zero, suppressed and keyless values unchanged."""
    if key_sum is None or not isinstance(count, int) or isinstance(count, bool) or count < k:
        return count
    return max(k, count + noise(key_sum))


class DisclosureError(ValueError):
    """A request outside the predefined granularity; the message is meant for the user."""


ALLOWED_AGE_GROUPS_TEXT = "faixas de 5 anos (ex.: 35–39), décadas (ex.: 30–39), 20–59, 60 ou mais, 80 ou mais"


def check_age_group(low: int | None, high: int | None) -> None:
    """Allow only predefined age groups (after snapping to 5-year bands)."""
    if low is None and high is None:
        return
    start = 0 if low is None else low
    open_ended = high is None or high >= MAX_AGE
    if open_ended:
        allowed = start in (60, 80)
    else:
        width = high - start + 1
        allowed = (start % 5 == 0 and width == 5) or (start % 10 == 0 and width == 10) or (start, high) == (20, 59)
    if not allowed:
        raise DisclosureError("Para proteger a privacidade, a idade só pode ser filtrada por "
                              + ALLOWED_AGE_GROUPS_TEXT + ".")
