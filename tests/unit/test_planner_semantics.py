"""SUS-08: the plan must say exactly what the question says, whatever the planner did."""
import json

import pytest

from sus_explorer.llm import OllamaAnalyst
from sus_explorer.planner_coverage import semantic_issues
from sus_explorer.schemas import QueryPlan

CANOAS = "4304606"

FAITHFUL = [
    ("Quantas doses de influenza foram aplicadas no RS em maio de 2026?",
     dict(uf="RS", year=2026, month=5, vaccine_text="influenza")),
    ("Quantas vacinas contra a gripe em mulheres de 60 a 69 anos em SC em 2026?",
     dict(uf="SC", year=2026, vaccine_text="influenza", sex="F", age_min=60, age_max=69)),
    ("Total de doses em Canoas em 2026", dict(uf="RS", municipality_code=CANOAS, year=2026)),
    ("Quais municípios do RS tiveram mais doses em 2026?",
     dict(operation="group", group_by="municipality", uf="RS", year=2026)),
    ("Doses por sexo no Paraná em março de 2026", dict(operation="group", group_by="sex", uf="PR", year=2026, month=3)),
    ("Doses aplicadas em idosos no Ceará em 2026", dict(uf="CE", year=2026, age_min=60)),
    ("Quantas doses da vacina BCG em 2026?", dict(year=2026, vaccine_text="BCG")),
    ("Distribuição por tipo de dose em 2026", dict(operation="group", group_by="dose", year=2026)),
    ("Quantas doses foram aplicadas no Brasil em 2026?", dict(year=2026)),
]


def plan(**fields):
    return QueryPlan(**({"operation": "count"} | fields))


@pytest.mark.parametrize("question,fields", FAITHFUL)
def test_faithful_plans_pass(question, fields):
    assert semantic_issues(question, plan(**fields)) == ([], [])


ADVERSARIAL = [
    # (question, plan produced by a careless or manipulated planner, expected label)
    ("Quantas doses de influenza no RS em 2026?", dict(uf="RS", year=2026), "vacina"),
    ("Quantas doses no RS em 2026?", dict(uf="RS", year=2026, vaccine_text="influenza"), "vacina não mencionada"),
    ("Quantas doses de covid no RS em 2026?", dict(uf="RS", year=2026, vaccine_text="influenza"), "vacina"),
    ("Quantas doses no RS em 2026?", dict(uf="SC", year=2026), "UF"),
    ("Quantas doses em 2026?", dict(uf="RS", year=2026), "UF não mencionada"),
    ("Quantas doses no RS e em SC em 2026?", dict(uf="RS", year=2026), "mais de uma UF"),
    ("Quantas doses em Canoas em 2026?", dict(year=2026), "município"),
    ("Quantas doses em Canoas em 2026?", dict(uf="RS", municipality_code="4314902", year=2026), "município"),
    ("Quantas doses no RS em 2026?", dict(uf="RS", municipality_code=CANOAS, year=2026), "município não mencionado"),
    ("Quantas doses em idosos no RS em 2026?", dict(uf="RS", year=2026), "idade"),
    ("Quantas doses para 30 a 39 anos no RS em 2026?", dict(uf="RS", year=2026, age_min=60, age_max=69), "idade"),
    ("Quantas doses no RS em 2026?", dict(uf="RS", year=2026, age_min=60), "idade não mencionada"),
    ("Quantas doses em mulheres no RS em 2026?", dict(uf="RS", year=2026), "sexo"),
    ("Quantas doses em homens no RS em 2026?", dict(uf="RS", year=2026, sex="F"), "sexo"),
    ("Quantas doses em homens e mulheres no RS em 2026?", dict(uf="RS", year=2026, sex="F"), "sexo"),
    ("Quantas doses no RS em 2026?", dict(uf="RS", year=2026, sex="M"), "sexo não mencionado"),
    ("Quantas doses no RS em maio?", dict(uf="RS", year=2026, month=5), "ano não informado"),
    ("Quantas doses no RS em 2026?", dict(uf="RS", year=2025), "ano"),
    ("Quantas doses no RS no ano passado?", dict(uf="RS", year=2025), "período relativo"),
    ("Doses no RS em 2026 por sexo", dict(operation="group", group_by="age", uf="RS", year=2026), "agrupamento"),
]


@pytest.mark.parametrize("question,fields,label", ADVERSARIAL)
def test_dropped_invented_or_swapped_restrictions_are_caught(question, fields, label):
    unsupported, issues = semantic_issues(question, plan(**fields))
    assert any(item.startswith(label) for item in issues), (unsupported, issues)


@pytest.mark.parametrize("question,label", [
    ("Quantas segundas doses no RS em 2026?", "tipo de dose"),
    ("Quantas doses de reforço no RS em 2026?", "tipo de dose"),
    ("Quantas doses da Pfizer de covid no RS em 2026?", "fabricante"),
    ("Quantas doses em gestantes no RS em 2026?", "gestação"),
    ("Quantas doses em residentes de Canoas em 2026?", "município de residência"),
    ("Quantas doses em indígenas no RS em 2026?", "raça/cor"),
    ("Quantas doses do lote 123 no RS em 2026?", "lote"),
    ("Quantas doses em UBS do RS em 2026?", "estabelecimento"),
])
def test_unrepresentable_restrictions_are_reported_as_unsupported(question, label):
    unsupported, _ = semantic_issues(question, plan(uf="RS", year=2026, vaccine_text="covid"))
    assert any(item.startswith(label) for item in unsupported)


class FakeClient:
    def __init__(self, output):
        self.output = output

    def chat(self, messages, **kwargs):
        return json.dumps(self.output)


@pytest.mark.parametrize("question,output", [
    ("Quantas doses de influenza em idosas no RS em maio de 2026?",
     {"status": "ready", "operation": "count", "uf": "RS", "year": 2026, "month": 5}),
    ("Quantas doses foram aplicadas no RS em maio?",
     {"status": "ready", "operation": "count", "uf": "RS", "year": 2026, "month": 5}),
    ("Quantas segundas doses no RS em maio de 2026?",
     {"status": "ready", "operation": "count", "uf": "RS", "year": 2026, "month": 5}),
])
def test_model_output_that_changes_the_question_is_never_executed(question, output):
    analyst = OllamaAnalyst.__new__(OllamaAnalyst)
    analyst.model, analyst.client, analyst.deterministic_enabled = "mock", FakeClient(output), False
    result = analyst.plan(question)
    assert result.status == "needs_clarification"


def test_model_output_with_unknown_field_is_refused():
    analyst = OllamaAnalyst.__new__(OllamaAnalyst)
    analyst.model, analyst.deterministic_enabled = "mock", False
    analyst.client = FakeClient({"status": "ready", "operation": "count", "uf": "RS", "year": 2026,
                                 "dose_number": 2})
    with pytest.raises(ValueError):
        analyst.plan("Quantas segundas doses no RS em 2026?")


def test_answer_states_every_dimension_of_the_computed_cut():
    from sus_explorer.answer_format import count_answer
    text = count_answer({"operation": "count", "uf": "RS", "year": 2026, "month": 5,
                         "municipality_code": CANOAS},
                        {"doses": 40}, {"age_filter": [35, 39]})
    assert "vacina: todas" in text and "sexo: todos" in text and "idade: 35 a 39 anos" in text
    assert f"município IBGE {CANOAS}" in text and "competência de publicação" in text
