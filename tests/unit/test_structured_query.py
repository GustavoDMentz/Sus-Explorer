"""Filter-form queries run without any language model (SW-25)."""

from unittest.mock import Mock

import pytest

from sus_explorer.query_result import QueryResult
from sus_explorer.schemas import QueryPlan
from sus_explorer.service import SUSExplorer
from sus_explorer.structured_query import build_plan


def test_single_month_becomes_year_and_month():
    plan, description = build_plan(operation="count", start=(2026, 11), end=(2026, 11), uf="RS",
                                   vaccine_text=" BCG ", sex="Feminino", age_band="60 anos ou mais")
    assert (plan.year, plan.month, plan.uf, plan.vaccine_text, plan.sex) == (2026, 11, "RS", "BCG", "F")
    assert (plan.age_min, plan.age_max) == (60, None)
    assert not plan.has_interval()
    assert description == ("Consulta por filtros: Total de doses; Rio Grande do Sul; novembro de 2026; "
                           "vacina: BCG; sexo: feminino; idade: 60 anos ou mais; base: mês de publicação.")


def test_several_months_become_an_interval():
    plan, description = build_plan(operation="group", group_by="vaccine", start=(2025, 7), end=(2025, 12),
                                   date_basis="application")
    assert (plan.start_year, plan.start_month, plan.end_year, plan.end_month) == (2025, 7, 2025, 12)
    assert plan.year is None and plan.uf is None and plan.date_basis == "application"
    assert "por vacina; Brasil; julho a dezembro de 2025" in description


def test_timeseries_always_uses_an_interval():
    plan, _ = build_plan(operation="timeseries", start=(2026, 9), end=(2026, 9), uf="MG")
    assert plan.has_interval() and plan.month is None


@pytest.mark.parametrize("fields, message", [
    ({"operation": "latency"}, "Operação"),
    ({"operation": "group", "group_by": "facility"}, "agrupar"),
    ({"operation": "count", "uf": "XX"}, "UF"),
    ({"operation": "count", "start": (2026, 10), "end": (2026, 9)}, "depois"),
])
def test_invalid_choices_are_refused(fields, message):
    arguments = {"start": (2026, 9), "end": (2026, 9)} | fields
    with pytest.raises(ValueError, match=message):
        build_plan(**arguments)


def test_service_runs_a_structured_plan_without_the_model():
    explorer = SUSExplorer.__new__(SUSExplorer)
    explorer.llm = Mock()
    explorer.llm.plan.side_effect = ConnectionError("Ollama desligado")
    explorer.llm.client.chat.side_effect = ConnectionError("Ollama desligado")
    explorer.knowledge = None
    explorer.pni = Mock()
    explorer.pni.execute.return_value = QueryResult(
        "count", {"doses": 600}, {"source": "SI-PNI / Parquet", "partitions": []}, [])
    plan, description = build_plan(operation="count", start=(2025, 7), end=(2025, 12), uf="MG")

    response = explorer.ask(description, structured_plan=plan)

    assert response.get("failure") is None and response["needs_clarification"] is False
    assert response["planner_source"] == "structured_form" and response["intent"] == "analytic"
    assert response["answer"].startswith("De julho a dezembro de 2025, Minas Gerais contabilizou **600")
    explorer.llm.plan.assert_not_called()
    explorer.llm.client.chat.assert_not_called()
    executed = explorer.pni.execute.call_args.args[0]
    assert (executed.start_month, executed.end_month, executed.uf) == (7, 12, "MG")


def test_service_refuses_operations_the_form_does_not_offer():
    explorer = SUSExplorer.__new__(SUSExplorer)
    explorer.llm = Mock()
    explorer.pni = Mock()
    with pytest.raises(ValueError, match="consulta por filtros"):
        explorer.ask("x", structured_plan=QueryPlan(operation="latency", year=2026))
    explorer.pni.execute.assert_not_called()


def test_interval_plan_without_year_is_not_asked_for_a_year():
    assert SUSExplorer._missing_fields(QueryPlan(operation="count", start_year=2025, start_month=7,
                                                 end_year=2025, end_month=12)) == []
    assert SUSExplorer._missing_fields(QueryPlan(operation="count")) == ["year"]
