from sus_explorer.geography import resolve_plan_geography
from sus_explorer.schemas import QueryPlan
from sus_explorer.semantic_normalizer import normalize_plan


def catalogue(monkeypatch):
    monkeypatch.setattr("sus_explorer.geography.municipalities", lambda: (
        ("porto alegre", "4314902", "RS"), ("canoas", "4304606", "RS"),
        ("santa maria", "4316907", "RS"), ("santa maria", "5107240", "MT"),
    ))


def test_versioned_catalog_resolves_without_network():
    from sus_explorer.geography import municipalities, resolve_municipality
    municipalities.cache_clear()
    assert resolve_municipality("Porto Alegre") == {"status": "resolved", "code": "4314902", "uf": "RS"}


def test_unique_municipality_fills_ibge_code_and_uf(monkeypatch):
    catalogue(monkeypatch)
    plan = QueryPlan(status="needs_clarification", operation="count", year=2025,
                     municipality_name="  Pôrto  Alegre ", missing=["uf"], clarification_question="Qual UF?")
    actual = resolve_plan_geography(plan)
    assert (actual.status, actual.uf, actual.municipality_code) == ("ready", "RS", "4314902")


def test_municipality_with_matching_uf_is_resolved(monkeypatch):
    catalogue(monkeypatch)
    actual = resolve_plan_geography(QueryPlan(operation="count", year=2025, uf="RS", municipality_name="Canoas"))
    assert (actual.uf, actual.municipality_code) == ("RS", "4304606")


def test_homonym_and_inconsistent_uf_require_clarification(monkeypatch):
    catalogue(monkeypatch)
    ambiguous = resolve_plan_geography(QueryPlan(operation="count", year=2025, municipality_name="Santa Maria"))
    inconsistent = resolve_plan_geography(QueryPlan(operation="count", year=2025, uf="SP", municipality_name="Porto Alegre"))
    assert ambiguous.status == "needs_clarification" and ambiguous.missing == ["uf"]
    assert inconsistent.status == "needs_clarification" and "municipality" in inconsistent.missing


def test_ranking_by_vaccine_is_completed_deterministically():
    partial = QueryPlan(status="needs_clarification", operation="group", year=2025,
                        municipality_name="Porto Alegre", missing=["group_by"], clarification_question="Qual agrupamento?")
    actual = normalize_plan("Quais foram as cinco vacinas mais aplicadas em Porto Alegre em 2025?", partial)
    assert (actual.status, actual.operation, actual.group_by, actual.top_n) == ("ready", "group", "vaccine", 5)


def test_ready_group_without_dimension_is_rejected():
    from sus_explorer.service import SUSExplorer
    assert SUSExplorer._missing_fields(QueryPlan(operation="group", year=2025, uf="RS")) == ["group_by"]
