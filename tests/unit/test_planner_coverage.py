from sus_explorer.planner_coverage import require_covered_plan
from sus_explorer.schemas import QueryPlan


def test_semantic_plan_cannot_drop_an_explicit_month():
    plan = QueryPlan(operation="count", uf="RS", year=2026)
    guarded = require_covered_plan("Quantas doses no RS em maio de 2026?", plan)
    assert guarded.status == "needs_clarification"
    assert guarded.missing == ["período"]


def test_semantic_plan_cannot_drop_explicit_sex():
    plan = QueryPlan(operation="count", uf="RS", year=2026, month=5)
    guarded = require_covered_plan("Quantas doses foram aplicadas para mulheres no RS em maio de 2026?", plan)
    assert guarded.status == "needs_clarification"
    assert guarded.missing == ["sexo"]


def test_semantic_temporal_plan_cannot_drop_the_first_month_of_a_range():
    plan = QueryPlan(operation="temporal", uf="RS", start_year=2026, start_month=2,
                     end_year=2026, end_month=8, temporal_analysis={"order": 1})
    guarded = require_covered_plan(
        "Qual foi a variação mensal das doses no RS entre março e agosto de 2026?", plan
    )
    assert guarded.status == "needs_clarification"
    assert guarded.missing == ["período"]


def test_covered_plan_stays_ready_without_changing_its_filters():
    plan = QueryPlan(operation="count", uf="RS", year=2026, month=5, sex="F")
    assert require_covered_plan(
        "Quantas doses foram aplicadas para mulheres no RS em maio de 2026?", plan
    ) is plan
