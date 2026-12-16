"""Regression tests for the controls added after the security audit (synthetic data)."""
import json
from pathlib import Path
from unittest.mock import Mock

import duckdb
import pytest

from sus_explorer.data import csv_source
from sus_explorer.data.parquet_store import published_path, stat_signature
from sus_explorer.data.persistence.ingest_parquet import _transform_chunk
from sus_explorer.disclosure import apply
from sus_explorer.duckdb_executor import DuckDBQueryExecutor, _connect
from sus_explorer.grounding import ungrounded_numbers
from sus_explorer.planner_coverage import uncovered_constraints
from sus_explorer.rag import answer_with_context
from sus_explorer.rate_limit import allow_query
from sus_explorer.schemas import QueryPlan
from sus_explorer.text_safety import strip_model_links, strip_remote_images


def test_rejected_rows_keep_no_content():
    row = {"co_documento": "doc-1", "sg_uf_estabelecimento": "RS", "co_vacina": "x",
           "co_paciente": "SYNTH-PATIENT", "nu_cep_paciente": "90000"}
    _, counts, _, rejected, _ = _transform_chunk([(7, row)], frozenset({"RS"}))
    assert sum(counts.values()) == 1 and set(rejected[0]) == {"reason", "line", "record_sha256"}
    assert "SYNTH" not in json.dumps(rejected) and "90000" not in json.dumps(rejected)


def test_published_file_with_wrong_digest_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path))
    directory = tmp_path / "ano=2026" / "mes=05" / "uf=RS"
    directory.mkdir(parents=True)
    path = directory / "a.parquet"
    path.write_bytes(b"original")
    digest = csv_source.hash_file(path)
    metadata = {"partition": "ano=2026/mes=05/uf=RS", "parquet_path": str(path),
                "parquet_bytes": 8, "parquet_sha256": digest}
    assert published_path(metadata) == path.resolve()
    path.write_bytes(b"forgery!")  # same size
    assert published_path(metadata) is None


def test_csv_line_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(csv_source, "MAX_LINE_CHARS", 200)
    path = tmp_path / "long.csv"
    path.write_text(";".join(sorted(csv_source.REQUIRED)) + "\n" + "x" * 201, "latin-1")
    with pytest.raises(ValueError, match="limite"):
        with csv_source.open_reader(path) as reader:
            list(reader)


@pytest.mark.parametrize("rows,total", [
    ([20, 4, 4], 28),  # two hidden cells adding up to 2 * (k - 1)
    ([22, 3], 25),
    ([4, 4], 8),
])
def test_small_cells_cannot_be_recovered_from_one_breakdown(rows, total):
    data = {"rows": [{"value": str(i), "count": n} for i, n in enumerate(rows)],
            "total_after_filters": total}
    apply("group", data, 5)
    hidden = [row for row in data["rows"] if row["count"] is None]
    visible = sum(row["count"] or 0 for row in data["rows"])
    assert data["total_after_filters"] is None or (
        len(hidden) >= 2 and data["total_after_filters"] - visible > len(hidden) * 4)


def test_exact_age_is_widened_before_reading_data(tmp_path, monkeypatch):
    seen = {}

    def scan(self, plan, *args):
        seen.update(age=(plan.age_min, plan.age_max))
        return {"doses": 10}

    path = tmp_path / "ano=2026" / "mes=05" / "uf=RS" / "a.parquet"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")
    monkeypatch.setattr(DuckDBQueryExecutor, "_scan", scan)
    monkeypatch.setattr("sus_explorer.duckdb_executor.published_partitions", lambda **_: {
        "ano=2026/mes=05/uf=RS": {"year": 2026, "month": 5, "uf": "RS", "path": path,
                                  "signature": stat_signature(path)}})
    result = DuckDBQueryExecutor().execute(
        QueryPlan(operation="count", year=2026, month=5, uf="RS", age_min=37, age_max=37))
    assert seen["age"] == (35, 39) and result.provenance["age_filter"] == [35, 39]
    assert any("35–39" in warning for warning in result.warnings)


def test_query_connection_cannot_reach_other_files(tmp_path):
    allowed, other = tmp_path / "a.csv", tmp_path / "secret.txt"
    allowed.write_text("x\n1\n")
    other.write_text("secret")
    connection = _connect([str(allowed)])
    try:
        for statement in (f"SELECT * FROM read_text('{other}')", "SET enable_external_access=true",
                          "INSTALL httpfs"):
            with pytest.raises(duckdb.Error):
                connection.execute(statement)
    finally:
        connection.close()


@pytest.mark.parametrize("text", [
    "![a](https://t.invalid/p.png)", "![a[b]c](https://t.invalid/p.png)",
    "![x]\n\n[x]: https://t.invalid/p.png", "![a\\]b](https://t.invalid/p.png)",
    "!![a[b]](https://t.invalid/p.png)",
])
def test_no_markdown_image_survives(text):
    assert "![" not in strip_remote_images(text)


def test_model_links_keep_the_wording_only():
    assert strip_model_links("veja [a lei](https://x.invalid/y) em https://x.invalid") == "veja a lei em "


def test_numbers_must_come_from_the_result_or_the_evidence():
    result = {"data": {"doses": 1234567, "pct": "25.00"}, "plan": {"year": 2026}}
    ok = "Foram **1.234.567** doses em 2026, alta de 25,00%.\n1. Primeiro item."
    assert ungrounded_numbers(ok, result) == []
    assert ungrounded_numbers("Foram 9.999.999 doses.", result) == ["9.999.999"]
    assert ungrounded_numbers("A Lei nº 8.080, de 1990.", ["Lei 8.080 de 19 de setembro de 1990"]) == []


def test_synthesis_with_invented_figures_falls_back_to_excerpts():
    client = Mock()
    client.chat.return_value = json.dumps({
        "answer": "O SUS foi criado em 1975 e aplicou 9.999.999 doses.",
        "citations": ["lei#chunk-0"]})
    hits = [{"document_id": 1, "chunk_index": 0, "title": "Lei", "original_reference": "lei",
             "content": "A lei dispõe sobre o SUS."}]
    diagnostics = {}
    answer = answer_with_context(client, "O que a lei diz sobre o SUS?", {}, hits, diagnostics,
                                 synthesize=True)
    assert "9.999.999" not in answer and "A lei dispõe sobre o SUS." in answer
    assert diagnostics["fallback_reason"] == "ungrounded_numbers"


@pytest.mark.parametrize("question,expected", [
    ("Quantas doses de influenza foram aplicadas em 2026?", "vacina"),
    ("Quantas doses foram aplicadas em idosos em 2026?", "idade"),
    ("Quantas segundas doses e qual a segunda dose em 2026?", "tipo de dose"),
    ("Quantas doses foram aplicadas no RS em 2026?", "UF"),
    ("Quantas doses foram aplicadas em Canoas em 2026?", "município"),
])
def test_dropped_filters_are_noticed(question, expected):
    plan = QueryPlan(operation="count", year=2026)
    assert expected in uncovered_constraints(question, plan)


@pytest.mark.parametrize("question", [
    "Quantas doses foram aplicadas em 2026?",
    "Quantas doses foram aplicadas no Brasil em maio de 2026?",
    "Qual o total de doses para o país em 2026?",
])
def test_unrestricted_questions_are_not_flagged(question):
    plan = QueryPlan(operation="count", year=2026, month=5 if "maio" in question else None)
    assert uncovered_constraints(question, plan) == []


def test_unknown_plan_field_is_refused():
    with pytest.raises(ValueError):
        QueryPlan.model_validate({"operation": "count", "year": 2026, "dose": "2"})


def test_questions_are_limited_per_minute(monkeypatch):
    monkeypatch.setenv("SUS_MAX_QUERIES_PER_MINUTE", "2")
    start = 1_000_000.0
    assert [allow_query(now=start + i) for i in range(3)] == [True, True, False]
    assert allow_query(now=start + 61)
