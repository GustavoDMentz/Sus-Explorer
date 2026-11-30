from types import SimpleNamespace

from sus_explorer.query_errors import classify_query_error
from sus_explorer.query_result import QueryResult
from sus_explorer.schemas import QueryPlan
from sus_explorer.service import SUSExplorer


def test_missing_completed_partitions_is_a_specific_non_zero_failure():
    failure = classify_query_error(FileNotFoundError(), stage="sql")
    assert failure.code == "DATA_UNAVAILABLE"
    assert "não significa zero" in failure.message


def test_simple_regex_plan_uses_aggregated_fallback_without_text_model():
    explorer = SUSExplorer.__new__(SUSExplorer)
    plan = QueryPlan(operation="count", uf="RS", year=2024)
    explorer.llm = SimpleNamespace(plan=lambda _: plan, last_planner_source="regex")
    explorer.executor = SimpleNamespace(execute=lambda _: QueryResult(
        "count", {"doses": 12}, {"executor": "postgres"}))
    explorer.knowledge = None
    explorer.history_enabled = False
    explorer.version_history_enabled = False

    response = explorer.ask("Quantas doses foram aplicadas no RS em 2024?")

    assert response["answer"].startswith("Foram registrados 12")
    assert response["profiling"]["generation_mode"] == "deterministic"


def test_service_returns_failure_contract_instead_of_raising_for_missing_data():
    explorer = SUSExplorer.__new__(SUSExplorer)
    plan = QueryPlan(operation="count", uf="RS", year=2024)
    explorer.llm = SimpleNamespace(plan=lambda _: plan, last_planner_source="regex")
    explorer.executor = SimpleNamespace(execute=lambda _: (_ for _ in ()).throw(FileNotFoundError()))
    explorer.knowledge = None
    explorer.history_enabled = False
    explorer.version_history_enabled = False

    response = explorer.ask("Quantas doses foram aplicadas no RS em 2024?")

    assert response["failure"]["code"] == "DATA_UNAVAILABLE"
    assert response["result"] is None
