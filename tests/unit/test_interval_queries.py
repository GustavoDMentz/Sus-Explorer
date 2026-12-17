"""Aggregates over a monthly interval count that interval, never the whole year (SW-15)."""

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sus_explorer.answer_format import count_answer, period
from sus_explorer.data.parquet_store import SCHEMA, normalized, stat_signature
from sus_explorer.duckdb_executor import DuckDBQueryExecutor
from sus_explorer.planner_coverage import fill_explicit_slots, semantic_issues
from sus_explorer.schemas import QueryPlan

# Records per month: the semesters differ by far more than the ±2 perturbation.
PER_MONTH = {month: (10 if month <= 6 else 100) for month in range(1, 13)}
TOLERANCE = 2


@pytest.fixture
def executor(tmp_path, monkeypatch):
    publications = {}
    for month, total in PER_MONTH.items():
        label = f"ano=2025/mes={month:02d}/uf=MG"
        folder = tmp_path / label
        folder.mkdir(parents=True)
        path = folder / "data.parquet"
        rows = [normalized({"co_documento": f"{month}-{index}", "co_vacina": "9",
                            "dt_vacina": f"2025-{month:02d}-10", "sg_uf_estabelecimento": "MG",
                            "co_municipio_estabelecimento": "3106200",
                            "tp_sexo_paciente": "F" if index % 2 else "M"}, "MG")
                for index in range(total)]
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path)
        publications[label] = {"year": 2025, "month": month, "uf": "MG", "path": path,
                               "signature": stat_signature(path)}
    monkeypatch.setattr(
        "sus_explorer.duckdb_executor.published_partitions",
        lambda **kwargs: {key: value for key, value in publications.items()
                          if kwargs.get("labels") is None or key in kwargs["labels"]})
    return DuckDBQueryExecutor(min_cell_count=5)


def second_semester(**extra):
    return QueryPlan(operation="count", uf="MG", start_year=2025, start_month=7,
                     end_year=2025, end_month=12, **extra)


def test_count_over_interval_counts_only_the_interval(executor):
    result = executor.execute(second_semester(year=2025))
    assert abs(result.data["doses"] - 600) <= TOLERANCE  # not the 660 of the whole year
    assert len(result.provenance["partitions"]) == 6


def test_count_over_interval_without_year_runs(executor):
    result = executor.execute(second_semester())
    assert abs(result.data["doses"] - 600) <= TOLERANCE


def test_group_over_interval_uses_the_interval_total(executor):
    plan = QueryPlan(operation="group", group_by="sex", uf="MG", start_year=2025, start_month=1,
                     end_year=2025, end_month=3)
    result = executor.execute(plan)
    assert abs(result.data["total_after_filters"] - 30) <= TOLERANCE
    assert len(result.provenance["partitions"]) == 3


def test_year_only_count_still_reads_the_whole_year(executor):
    result = executor.execute(QueryPlan(operation="count", uf="MG", year=2025))
    assert abs(result.data["doses"] - 660) <= TOLERANCE


@pytest.mark.parametrize("fields, message", [
    ({"start_year": 2025, "start_month": 7}, "requires start_year"),
    ({"month": 8, "start_year": 2025, "start_month": 7, "end_year": 2025, "end_month": 12}, "month or a monthly"),
    ({"year": 2024, "start_year": 2025, "start_month": 7, "end_year": 2025, "end_month": 12}, "outside"),
    ({"start_year": 2025, "start_month": 9, "end_year": 2025, "end_month": 7}, "start must not follow"),
])
def test_inconsistent_intervals_are_refused(fields, message):
    with pytest.raises(ValueError, match=message):
        QueryPlan(operation="count", uf="MG", **fields)


@pytest.mark.parametrize("question, start, end", [
    ("Quantas doses no segundo semestre de 2025 em Minas Gerais?", 7, 12),
    ("Quantas doses no 1º semestre de 2025 em Minas Gerais?", 1, 6),
    ("Quantas doses no último trimestre de 2025 em Minas Gerais?", 10, 12),
    ("Quantas doses no terceiro trimestre de 2025 em Minas Gerais?", 7, 9),
    ("Quantas doses de outubro a novembro de 2025 em Minas Gerais?", 10, 11),
])
def test_coverage_accepts_only_the_exact_interval(question, start, end):
    exact = QueryPlan(operation="count", uf="MG", start_year=2025, start_month=start,
                      end_year=2025, end_month=end)
    assert "período" not in semantic_issues(question, exact)[1]
    shifted = exact.model_copy(update={"start_month": start - 1})
    assert "período" in semantic_issues(question, shifted)[1]
    whole_year = QueryPlan(operation="count", uf="MG", year=2025)
    assert set(semantic_issues(question, whole_year)[1]) & {"período", "ano"}


def test_interval_not_in_question_is_flagged():
    plan = second_semester()
    assert "período" in semantic_issues("Quantas doses em 2025 em Minas Gerais?", plan)[1]


def test_stated_interval_fills_only_empty_fields():
    question = "Quantas doses no segundo semestre de 2025 em Minas Gerais?"
    filled = fill_explicit_slots(question, QueryPlan(operation="count", uf="MG", year=2025))
    assert (filled.start_month, filled.end_month) == (7, 12)
    assert not semantic_issues(question, filled)[1]
    wrong = QueryPlan(operation="count", uf="MG", start_year=2025, start_month=6,
                      end_year=2025, end_month=12)
    assert fill_explicit_slots(question, wrong).start_month == 6  # never replaced
    assert "período" in semantic_issues(question, wrong)[1]


def test_answer_states_the_interval_calculated():
    plan = second_semester()
    assert period(plan) == "julho a dezembro de 2025"
    text = count_answer(plan, {"doses": 600})
    assert text.startswith("De julho a dezembro de 2025, ")
    assert period({"start_year": 2025, "start_month": 11, "end_year": 2026, "end_month": 2}) == \
        "novembro de 2025 a fevereiro de 2026"
