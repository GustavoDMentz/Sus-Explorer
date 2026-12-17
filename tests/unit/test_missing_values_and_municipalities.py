"""Empty fields are missing values (SW-21, SW-22); municipalities are grouped by IBGE code (SW-23)."""

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sus_explorer.data.parquet_store import SCHEMA, normalized, stat_signature
from sus_explorer.data.persistence.immunization_transform import project
from sus_explorer.duckdb_executor import NOT_INFORMED, DuckDBQueryExecutor
from sus_explorer.schemas import QueryPlan

TOLERANCE = 2
BASE = {"co_vacina": "9", "dt_vacina": "2026-11-10"}


def row(uf, index, municipality="4302709", **fields):
    return {"co_documento": f"{uf}-{index}", "sg_uf_estabelecimento": uf,
            "co_municipio_estabelecimento": municipality} | BASE | fields


def test_empty_first_dose_field_falls_back_instead_of_rejecting_the_row():
    _, payload, projection = project(row("AC", 1, "1200401", ds_tipo_dose="", co_dose_vacina="1"),
                                     "AC", csv_source=True)
    assert projection.dose_code == "1"
    _, _, projection = project(row("AC", 2, "1200401", ds_tipo_dose="  "), "AC", csv_source=True)
    assert projection.dose_code is None  # nothing filled: missing, not invalid


def test_empty_fields_are_stored_as_missing():
    stored = normalized(row("AC", 1, "1200401", tp_sexo_paciente="", co_sexo="M"), "AC")
    assert stored["tp_sexo_paciente"] is None and stored["co_sexo"] == "M"


@pytest.fixture
def publish(tmp_path, monkeypatch):
    publications = {}

    def add(uf, rows):
        label = f"ano=2026/mes=11/uf={uf}"
        folder = tmp_path / label
        folder.mkdir(parents=True)
        path = folder / "data.parquet"
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path)
        publications[label] = {"year": 2026, "month": 11, "uf": uf, "path": path,
                               "signature": stat_signature(path)}

    monkeypatch.setattr(
        "sus_explorer.duckdb_executor.published_partitions",
        lambda **kwargs: {key: value for key, value in publications.items()
                          if kwargs.get("labels") is None or key in kwargs["labels"]})
    return add


def legacy(uf, index, **blank):
    """A row as partitions published before SW-22 store it: empty strings, not NULL."""
    return normalized(row(uf, index), uf) | blank


def test_sex_falls_back_to_the_alternative_column_in_legacy_partitions(publish):
    publish("AC", [legacy("AC", i, tp_sexo_paciente="", co_sexo="M") for i in range(12)]
            + [legacy("AC", 100 + i, tp_sexo_paciente="F") for i in range(20)])
    executor = DuckDBQueryExecutor(min_cell_count=5)
    men = executor.execute(QueryPlan(operation="count", uf="AC", year=2026, month=11, sex="M"))
    assert abs(men.data["doses"] - 12) <= TOLERANCE  # was 0
    groups = executor.execute(QueryPlan(operation="group", group_by="sex", uf="AC", year=2026, month=11))
    assert {item["value"] for item in groups.data["rows"]} == {"M", "F"}  # no blank category


def test_missing_values_are_an_explicit_category(publish):
    publish("AC", [legacy("AC", i, no_raca_cor_paciente="", co_raca_cor_paciente="", co_raca_cor="")
                   for i in range(30)])
    rows = DuckDBQueryExecutor(min_cell_count=5).execute(
        QueryPlan(operation="group", group_by="race", uf="AC", year=2026, month=11)).data["rows"]
    assert [item["value"] for item in rows] == [NOT_INFORMED]


def test_homonym_municipalities_in_different_states_stay_apart(publish):
    # Bom Jesus exists in RS (4302709) and SC (4202578); one spelling varies.
    publish("RS", [normalized(row("RS", i, "4302709", no_municipio_estabelecimento="BOM JESUS"), "RS")
                   for i in range(30)]
            + [normalized(row("RS", 50 + i, "4302709", no_municipio_estabelecimento="Bom Jesus "), "RS")
               for i in range(2)])
    publish("SC", [normalized(row("SC", i, "4202578", no_municipio_estabelecimento="BOM JESUS"), "SC")
                   for i in range(20)])
    rows = DuckDBQueryExecutor(min_cell_count=5).execute(
        QueryPlan(operation="group", group_by="municipality", year=2026, month=11)).data["rows"]
    by_code = {item["code"]: item for item in rows}
    assert set(by_code) == {"4302709", "4202578"}
    assert by_code["4302709"]["value"] == "BOM JESUS (RS)" and by_code["4202578"]["value"] == "BOM JESUS (SC)"
    assert abs(by_code["4302709"]["count"] - 32) <= TOLERANCE  # both spellings, one municipality
    assert abs(by_code["4202578"]["count"] - 20) <= TOLERANCE
