from unittest.mock import Mock

import pytest

from sus_explorer.scope import unsupported_scope
from sus_explorer.service import SUSExplorer


@pytest.mark.parametrize("question,label", [
    ("Qual foi a produção ambulatorial no RS?", "produção"),
    ("Quantos pacientes únicos foram vacinados?", "pacientes"),
    ("Qual foi o valor financeiro dos procedimentos?", "financeiros"),
    ("Qual é a cobertura vacinal?", "cobertura"),
    # SW-24: forms that the old pattern let through and the model ran as dose counts.
    ("Quantas pessoas foram vacinadas no RS em 2026?", "pessoas"),
    ("Quantas pessoas tomaram vacina contra gripe?", "pessoas"),
    ("Quantos vacinados há em Minas Gerais?", "pessoas"),
    ("Quantos indivíduos já foram imunizados?", "pessoas"),
])
def test_unsupported_semantics_are_detected(question, label):
    assert label in unsupported_scope(question)


def test_dose_event_question_stays_in_scope():
    assert unsupported_scope("Quantas doses foram registradas no RS em maio de 2026?") is None


def test_predictions_adverse_events_and_causality_are_rejected_before_planning():
    assert unsupported_scope("Quantas vacinas serão aplicadas em Porto Alegre em 2030?") == "previsões futuras"
    assert unsupported_scope("Quantas pessoas morreram em decorrência das vacinas?") == "óbitos ou eventos adversos"
    assert unsupported_scope("A queda foi causada por movimentos antivacina?") == "causalidade"


@pytest.mark.parametrize("question", [
    "Quantas vacinas serão aplicadas em Porto Alegre em 2030?",
    "Quantas vacinas serao aplicadas em Porto Alegre em 2030?",
    "Qual a previsão de aplicações para 2030?",
])
def test_future_prediction_forms_are_rejected_before_fast_path(question):
    assert unsupported_scope(question) == "previsões futuras"


def test_scope_guard_runs_before_planner_and_database():
    explorer = SUSExplorer.__new__(SUSExplorer)
    explorer.llm = Mock()
    explorer.executor = Mock()
    response = explorer.ask("Quantos pacientes únicos foram vacinados no RS em 2026?")
    assert response["needs_clarification"] is True
    assert "eventos de doses" in response["clarification_question"]
    explorer.llm.plan.assert_not_called()
    explorer.executor.execute.assert_not_called()


@pytest.mark.parametrize("question", [
    "Quantas doses foram aplicadas em pessoas de 60 anos ou mais no RS?",
    "Quantas doses de vacina contra gripe foram aplicadas em 2026?",
    "Quais vacinas foram mais aplicadas na Bahia?",
])
def test_dose_questions_mentioning_people_stay_in_scope(question):
    assert unsupported_scope(question) is None
