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
from sus_explorer.planner_coverage import uncovered_constraints
from sus_explorer.rag import answer_with_context
from sus_explorer.rate_limit import allow_query
from sus_explorer.schemas import QueryPlan
from sus_explorer.text_safety import strip_remote_images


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


HIT = {"document_id": 1, "chunk_index": 0, "title": "Lei", "original_reference": "lei",
       "content": "Não é verdade que o SUS foi criado em 1975. A lei dispõe sobre o SUS."}


@pytest.mark.parametrize("quote", [
    "O SUS foi criado em 1975 e aplicou nove milhões de doses.",   # invented, numbers in words
    "A lei dispõe sobre o SUS e garante vacinas a todos.",          # false addition, no numbers
    "o SUS foi criado em 1975.",                                    # literal fragment that drops "Não"
    "A LEI DISPÕE SOBRE O SUS.",                                    # not literal
])
def test_model_cannot_put_unsupported_text_in_front_of_the_user(quote):
    client = Mock()
    client.chat.return_value = json.dumps({"quotes": [{"text": quote, "citation_id": "lei#chunk-0"}]})
    diagnostics = {}
    answer = answer_with_context(client, "O que a lei diz sobre o SUS?", [HIT], diagnostics)
    assert quote not in answer
    assert diagnostics["fallback_strategy"] == "deterministic_verbatim_excerpt"
    for excerpt in answer.removeprefix("A documentação registra: ").split("” “"):
        assert excerpt.strip("“”") in HIT["content"]


def test_whole_sentence_excerpt_is_accepted():
    client = Mock()
    client.chat.return_value = json.dumps({"quotes": [{"text": "A lei dispõe sobre o SUS.",
                                                        "citation_id": "lei#chunk-0"}]})
    diagnostics = {}
    assert answer_with_context(client, "O que a lei diz sobre o SUS?", [HIT], diagnostics) == \
        "A documentação registra: “A lei dispõe sobre o SUS.”"
    assert diagnostics["fallback_reason"] is None


def test_analytic_figures_never_come_from_the_model(monkeypatch):
    from sus_explorer.query_result import QueryResult
    from sus_explorer.service import SUSExplorer
    explorer = SUSExplorer.__new__(SUSExplorer)
    client = Mock()
    client.chat.return_value = json.dumps({"intent": "analytic"})
    explorer.llm = Mock(client=client, last_planner_source="ollama")
    explorer.llm.plan.return_value = QueryPlan(operation="count", year=2026, month=5, uf="RS")
    explorer.executor = Mock()
    explorer.executor.execute.return_value = QueryResult("count", {"doses": 25}, {"executor": "duckdb"})
    explorer.knowledge = None
    explorer.history_enabled = explorer.version_history_enabled = False
    response = explorer.ask("Me diga as doses aplicadas no RS em maio de 2026")
    assert "**25 registros de vacinação**" in response["answer"]
    assert response["profiling"]["generation_mode"] == "deterministic"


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


def test_operational_logs_rotate_and_expire(tmp_path, monkeypatch):
    import os
    from sus_explorer import operational_logging as logging_module
    monkeypatch.setattr(logging_module, "MAX_LOG_BYTES", 300)
    logger = logging_module.JsonlRunLogger("teste", log_root=tmp_path)
    for i in range(20):
        logger.event("evento", detail="x" * 50)
    assert logger.path.with_name(logger.path.name + ".1").exists()
    assert logger.path.stat().st_size <= 600
    old = tmp_path / "antigo.jsonl"
    old.write_text("{}")
    os.utime(old, (0, 0))
    monkeypatch.setenv("SUS_LOG_RETENTION_DAYS", "30")
    logging_module.JsonlRunLogger("outro", log_root=tmp_path)
    assert not old.exists()
