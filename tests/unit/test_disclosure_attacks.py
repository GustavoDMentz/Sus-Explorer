"""SUS-09: differencing attacks against the real executor on synthetic data."""
import random
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sus_explorer import disclosure
from sus_explorer.data.parquet_store import SCHEMA, normalized, stat_signature
from sus_explorer.duckdb_executor import DuckDBQueryExecutor
from sus_explorer.schemas import QueryPlan

K = 5


def publish(tmp_path, monkeypatch, ages, seed):
    rng = random.Random(seed)
    path = tmp_path / f"s{seed}" / "ano=2026" / "mes=05" / "uf=RS" / "a.parquet"
    path.parent.mkdir(parents=True)
    rows = [normalized({"co_documento": f"d{i}", "co_vacina": "9", "dt_vacina": "2026-05-10",
                        "co_municipio_estabelecimento": "431490", "sg_uf_estabelecimento": "RS",
                        "nu_idade_paciente": str(age), "tp_sexo_paciente": "M"}, "RS")
            | {"cell_key": rng.randrange(256)} for i, age in enumerate(ages)]
    pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path)
    monkeypatch.setattr("sus_explorer.duckdb_executor.published_partitions", lambda **_: {
        "ano=2026/mes=05/uf=RS": {"year": 2026, "month": 5, "uf": "RS", "path": Path(path),
                                  "signature": stat_signature(path)}})


def count(**age):
    data = DuckDBQueryExecutor().execute(
        QueryPlan(operation="count", year=2026, month=5, uf="RS", **age)).data
    return data["doses"]


# 2 people aged 35-39 (the target), 20 aged 30-34, 30 aged 40-49.
AGES = [37, 38] + [31] * 20 + [45] * 30


def test_small_band_is_suppressed_and_repeats_are_identical(tmp_path, monkeypatch):
    publish(tmp_path, monkeypatch, AGES, seed=1)
    assert count(age_min=35, age_max=39) is None
    assert count(age_min=30, age_max=39) == count(age_min=30, age_max=39)


def test_arbitrary_age_ranges_are_refused(tmp_path, monkeypatch):
    publish(tmp_path, monkeypatch, AGES, seed=1)
    with pytest.raises(disclosure.DisclosureError, match="faixas de 5 anos"):
        count(age_min=0, age_max=39)
    with pytest.raises(disclosure.DisclosureError):
        count(age_min=18, age_max=64)
    assert count(age_min=60) == 0 and count(age_min=20, age_max=59) is not None


def candidates(shown_a, shown_b):
    """Small-cell values an attacker cannot rule out from two displayed counts."""
    noise = disclosure.MAX_NOISE
    low, high = shown_a - shown_b - 2 * noise, shown_a - shown_b + 2 * noise
    return {n for n in range(1, K) if low <= n <= high}


def test_differencing_rarely_pins_the_small_cell(tmp_path, monkeypatch):
    exact = 0
    trials = 150
    for seed in range(trials):
        publish(tmp_path, monkeypatch, AGES, seed)
        decade, band = count(age_min=30, age_max=39), count(age_min=30, age_max=34)
        assert 2 in candidates(decade, band)
        exact += len(candidates(decade, band)) == 1
    # Bounded noise leaves a small tail where the pair pins the value (here ~1 %).
    assert exact / trials < 0.05


def test_averaging_distinct_pairs_needs_many_queries():
    """Residual risk, measured: the error left after averaging m independent pairs."""
    rng = random.Random(7)
    spread = {}
    for pairs in (1, 4, 16):
        errors = []
        for _ in range(2000):
            estimate = sum(disclosure.noise(rng.randrange(256)) - disclosure.noise(rng.randrange(256))
                           for _ in range(pairs)) / pairs
            errors.append(abs(estimate) >= 0.5)
        spread[pairs] = sum(errors) / len(errors)
    assert spread[1] > 0.5   # one pair: usually wrong after rounding
    assert spread[16] < spread[4] < spread[1]  # but averaging converges: not formal DP
