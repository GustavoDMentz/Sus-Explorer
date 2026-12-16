from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sus_explorer.conversation import refine_plan
from sus_explorer.deterministic_planner import deterministic_plan
from sus_explorer.query_result import QueryResult
from sus_explorer.schemas import QueryPlan
from sus_explorer.service import SUSExplorer


def explorer_with(plan):
    explorer = SUSExplorer.__new__(SUSExplorer)
    explorer.llm = SimpleNamespace(client=None, plan=Mock(return_value=plan),
                                   last_planner_source="regex")
    explorer.executor = Mock()
    explorer.executor.execute.return_value = QueryResult(
        "count", {"doses": 12874113}, {"source": "SI-PNI / Parquet", "executor": "duckdb"})
    explorer.knowledge = SimpleNamespace(search=Mock(return_value=[]))
    explorer.history_enabled = False
    explorer.version_history_enabled = False
    return explorer


def test_national_month_uses_only_published_competence(monkeypatch):
    import sus_explorer.service as service
    monkeypatch.setattr(service, "published_partitions", lambda **kw: {
        "ano=2026/mes=11/uf=RS": {"year": 2026, "month": 11}})
    plan = deterministic_plan("Quantas vacinas foram aplicadas em novembro?")
    explorer = explorer_with(plan)
    response = explorer.ask("Quantas vacinas foram aplicadas em novembro?")
    assert response["plan"]["year"] == 2026
    assert response["plan"]["month"] == 11
    assert response["plan"]["uf"] is None
    assert response["result"]["data"]["doses"] == 12874113
    assert response["sources"] == []
    explorer.knowledge.search.assert_not_called()


def test_application_month_uses_only_available_year_for_that_month(monkeypatch):
    import sus_explorer.service as service
    monkeypatch.setattr(service, "published_partitions", lambda **kw: {
        "one": {"year": 2026, "month": 9},
        "two": {"year": 2026, "month": 11},
        "three": {"year": 2025, "month": 11},
    })
    question = "Quantas doses de vacinas foram aplicadas no mês de setembro?"
    plan = deterministic_plan(question)
    assert plan is not None
    response = explorer_with(plan).ask(question)
    assert not response["needs_clarification"]
    assert response["plan"]["year"] == 2026
    assert response["plan"]["uf"] is None
    assert response["plan"]["date_basis"] == "application"


def test_multiple_years_asks_only_for_year_and_context_can_supply_it(monkeypatch):
    import sus_explorer.service as service
    monkeypatch.setattr(service, "published_partitions", lambda **kw: {
        "one": {"year": 2025, "month": 9},
        "two": {"year": 2026, "month": 9},
    })
    question = "Quantas doses de vacinas foram aplicadas no mês de setembro?"
    plan = QueryPlan(operation="count", month=9, status="needs_clarification",
                     missing=["year", "uf"], clarification_question="De qual ano e UF?")
    explorer = explorer_with(plan)
    answer = explorer.ask(question)
    assert answer["missing_internal"] == ["year"]
    assert answer["clarification_question"] == "De qual ano?"
    context = {"intent": "analytic", "plan": QueryPlan(operation="count", year=2026, month=8).model_dump()}
    answer = explorer.ask(question, context=context)
    assert answer["plan"]["year"] == 2026
    assert not answer["needs_clarification"]


def test_explicit_other_month_is_preserved_for_application_date(monkeypatch):
    import sus_explorer.service as service
    monkeypatch.setattr(service, "published_partitions", lambda **kw: {
        "ano=2026/mes=11/uf=RS": {"year": 2026, "month": 11}})
    plan = deterministic_plan("Quantas vacinas foram aplicadas em outubro?")
    response = explorer_with(plan).ask("Quantas vacinas foram aplicadas em outubro?")
    assert not response["needs_clarification"]
    assert response["plan"]["month"] == 10
    assert response["plan"]["year"] == 2026


@pytest.mark.parametrize("message,expected", [
    ("Rio Grande do Sul.", {"uf": "RS", "year": 2026, "month": 11}),
    ("em dezembro", {"uf": None, "year": 2026, "month": 12}),
    ("em 2025", {"uf": None, "year": 2025, "month": 11}),
    ("vacina influenza", {"vaccine_text": "influenza", "year": 2026, "month": 11}),
    ("vacina para influenza", {"vaccine_text": "influenza", "uf": None}),
    ("sexo feminino", {"sex": "F", "year": 2026, "month": 11}),
    ("idade entre 20 e 30", {"age_min": 20, "age_max": 30}),
    ("por vacina", {"operation": "group", "group_by": "vaccine"}),
])
def test_refinements_preserve_other_filters(message, expected):
    context = {"intent": "analytic", "plan": QueryPlan(
        operation="count", year=2026, month=11).model_dump()}
    plan = refine_plan(message, context)
    assert plan is not None
    for field, value in expected.items():
        assert getattr(plan, field) == value


def test_new_question_is_not_a_refinement():
    context = {"intent": "analytic", "plan": QueryPlan(
        operation="count", year=2026, month=11).model_dump()}
    assert refine_plan("O que estabelece a Lei 8.142?", context) is None
    assert refine_plan("Considere uma dimensão desconhecida", context) is None


def test_unavailable_data_does_not_use_documentary_fallback(monkeypatch):
    import sus_explorer.service as service
    monkeypatch.setattr(service, "published_partitions", lambda **kw: {})
    explorer = explorer_with(QueryPlan(operation="count", year=2025, month=11))
    explorer.executor.execute.side_effect = FileNotFoundError("Parquet ausente")
    response = explorer.ask("Quantas doses em novembro de 2025?")
    assert response["failure"]["code"] == "DATA_UNAVAILABLE"
    assert response["sources"] == []
    explorer.knowledge.search.assert_not_called()


def test_hybrid_uses_only_cited_documents_and_quantitative_executor():
    import json
    question = "Quantas doses em novembro de 2026 e o que diz a Lei 8.142?"
    explorer = explorer_with(QueryPlan(operation="count", year=2026, month=11))
    reference = "official:lei-8142-1990:abc123"
    hit = {"document_id": 1, "chunk_index": 2, "original_reference": reference,
           "title": "Lei 8.142", "display_title": "Lei 8.142/1990",
           "reference_url": "https://www.planalto.gov.br/ccivil_03/leis/l8142.htm",
           "content": "Art. 1º A participação da comunidade integra o SUS."}
    unused = {**hit, "chunk_index": 3, "content": "Art. 2º Outro trecho."}
    client = Mock()
    client.chat.return_value = json.dumps({"quotes": [
        {"text": "Art. 1º A participação da comunidade integra o SUS.", "citation_id": reference + "#chunk-2"}]})
    explorer.llm.client = client
    explorer.knowledge.search.return_value = [hit, unused]
    response = explorer.ask(question)
    assert response["intent"] == "hybrid"
    assert explorer.executor.execute.call_count == 1
    assert explorer.knowledge.search.call_count == 1
    assert response["sources"] == [{"title": "Lei 8.142/1990",
                                    "reference": hit["reference_url"],
                                    "organization": None, "section": "Art. 1º",
                                    "excerpt": hit["content"]}]
    assert "official:" not in response["answer"]
    assert "“Art. 1º A participação da comunidade integra o SUS.”" in response["answer"]
    assert response["rag_diagnostics"]["used_citation_ids"] == [reference + "#chunk-2"]


def test_pending_geography_executes_original_plan(monkeypatch):
    import sus_explorer.service as service
    monkeypatch.setattr(service, "published_partitions", lambda **kw: {})
    plan = QueryPlan(operation="count", month=11, status="needs_clarification",
                     missing=["year", "uf"], clarification_question="Qual ano e UF?")
    explorer = explorer_with(plan)
    context = {"intent": "analytic", "plan": plan.model_dump(), "pending": ["year", "uf"]}
    answer = explorer.ask("Rio Grande do Sul.", context=context)
    assert answer["needs_clarification"]
    assert answer["missing_internal"] == ["year"]
    context["plan"] = answer["plan"]
    answer = explorer.ask("2026", context=context)
    assert answer["result"]["data"]["doses"] == 12874113
    assert answer["plan"]["uf"] == "RS"
    assert answer["plan"]["month"] == 11
    explorer.llm.plan.assert_not_called()
    explorer.knowledge.search.assert_not_called()


def test_streamlit_session_keeps_context_and_transcript_across_reruns(monkeypatch):
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    import sus_explorer.service as service

    mock_service = Mock()
    mock_service.ask.side_effect = [
        {"intent": "analytic", "needs_clarification": True,
         "clarification_question": "De qual ano?", "missing_internal": ["year"],
         "plan": QueryPlan(operation="count", month=11, status="needs_clarification",
                           missing=["year"], clarification_question="De qual ano?").model_dump(), "result": None},
        {"intent": "analytic", "needs_clarification": False,
         "planner_source": "conversation_refinement", "missing_internal": [],
         "plan": QueryPlan(operation="count", year=2026, month=11).model_dump(),
         "result": {"operation": "count", "data": {"doses": 42}, "provenance": {}},
         "answer": "42 doses/registros."},
    ]
    monkeypatch.setattr(service, "SUSExplorer", lambda: mock_service)
    at = AppTest.from_file(str(Path(__file__).resolve().parents[2] / "app.py"))
    at.session_state["local_explorer"] = mock_service
    at.session_state["query_state"] = "processing"
    at.session_state["active_query_generation"] = "one"
    at.session_state["pending_query"] = {"generation": "one", "question": "Quantas doses em novembro?"}
    at.run()
    assert not at.exception
    assert at.session_state["conversation_context"]["pending"] == ["year"]
    at.run()
    assert mock_service.ask.call_count == 1
    at.session_state["query_state"] = "processing"
    at.session_state["active_query_generation"] = "two"
    at.session_state["pending_query"] = {"generation": "two", "question": "2026"}
    at.run()
    assert not at.exception
    assert mock_service.ask.call_args.kwargs["context"]["pending"] == ["year"]
    assert len(at.session_state["conversation_messages"]) == 2
    at.run()
    assert mock_service.ask.call_count == 2
