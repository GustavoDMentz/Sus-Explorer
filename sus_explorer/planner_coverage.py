"""Question-to-plan coverage checks shared by deterministic and LLM planners.

Pydantic validates a plan's shape.  This module adds a separate, conservative
check that explicit temporal and demographic constraints in the original
question were not silently lost before a plan reaches the executor.
"""
from __future__ import annotations

import re
import unicodedata

from .deterministic_planner import UF_ALIASES
from .geography import resolve_municipality
from .schemas import VALID_UFS, QueryPlan


_MONTHS = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
    "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}
_MONTH_NAME = "|".join(_MONTHS)
_TEXT_PERIOD = re.compile(rf"\b(?P<month>{_MONTH_NAME})\s+de\s+(?P<year>20\d{{2}})\b")
_TEXT_RANGE = re.compile(
    rf"\b(?:de|entre)\s+(?P<start>{_MONTH_NAME})\s+(?:a|ate|e)\s+"
    rf"(?P<end>{_MONTH_NAME})\s+de\s+(?P<year>20\d{{2}})\b"
)
_NUMERIC_PERIOD = re.compile(r"\b(?P<month>0?[1-9]|1[0-2])[./-](?P<year>20\d{2})\b")
_YEAR = re.compile(r"\b(20\d{2})\b")


def _normalize(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in folded if not unicodedata.combining(char))


def _explicit_periods(question: str) -> set[tuple[int, int]]:
    normalized = _normalize(question)
    periods = {(int(match["year"]), _MONTHS[match["month"]])
               for match in _TEXT_PERIOD.finditer(normalized)}
    periods.update((int(match["year"]), _MONTHS[month])
                   for match in _TEXT_RANGE.finditer(normalized)
                   for month in (match["start"], match["end"]))
    periods.update((int(match["year"]), int(match["month"]))
                   for match in _NUMERIC_PERIOD.finditer(normalized))
    return periods


def uncovered_constraints(question: str, plan: QueryPlan) -> list[str]:
    """Return supported, explicit constraints absent from ``plan``.

    It deliberately validates only unambiguous dimensions represented in the
    public plan contract.  Entity resolution such as a municipality name stays
    in the semantic planner/catalog path rather than being guessed from text.
    """
    periods = _explicit_periods(question)
    missing: list[str] = []
    if periods:
        if plan.operation in ("timeseries", "temporal"):
            if not all((plan.start_year, plan.start_month, plan.end_year, plan.end_month)):
                missing.append("período")
            else:
                start = (plan.start_year, plan.start_month)
                end = (plan.end_year, plan.end_month)
                if any(not start <= period <= end for period in periods) or start != min(periods) or end != max(periods):
                    missing.append("período")
        elif len(periods) != 1 or (plan.year, plan.month) != next(iter(periods)):
            missing.append("período")
    elif (years := {int(value) for value in _YEAR.findall(_normalize(question))}):
        if plan.operation in ("timeseries", "temporal"):
            if any(plan.start_year is None or plan.end_year is None or
                   not plan.start_year <= year <= plan.end_year for year in years):
                missing.append("ano")
        elif len(years) != 1 or plan.year != next(iter(years)):
            missing.append("ano")

    normalized = _normalize(question)
    expected_sex = (
        "F" if re.search(r"\b(?:mulheres?|sexo feminino|feminino)\b", normalized)
        else "M" if re.search(r"\b(?:homens?|sexo masculino|masculino)\b", normalized)
        else None
    )
    if expected_sex and plan.sex != expected_sex:
        missing.append("sexo")
    missing.extend(_uncovered_filters(question, normalized, plan))
    return missing


_VACCINE = re.compile(
    r"\b(?:influenza|gripe|covid(?:-?19)?|hpv|hepatite|sarampo|triplice|poliomielite|polio|bcg|"
    r"febre amarela|meningo\w*|pneumo\w*|rotavirus|dtpa?|dengue|varicela|raiva|antirrabica|"
    r"tetano|pentavalente)\b|\bvacinas? contra\b")
_AGE = re.compile(
    r"\b(?:idos[oa]s?|criancas?|adolescentes?|adultos?|bebes?|menores de|maiores de|"
    r"faixa etaria)\b|\b(?:com|de|entre) \d{1,3} (?:(?:a|e) \d{1,3} )?anos\b|"
    r"\b\d{1,3} anos (?:de idade|ou mais)\b")
_DOSE = re.compile(
    r"\b(?:primeira|segunda|terceira|[123][oa]) doses?\b|\bdoses? de reforco\b|"
    r"\breforco\b|\bdose unica\b")
_CITY_WORD = re.compile(r"\b(?:municipio|cidade) de \w")
_NAMED_PLACE = re.compile(
    r"\b(?:[Ee]m|[Nn]o|[Nn]a) ([A-ZÀ-Ý][\wÀ-ÿ'-]+(?: (?:d[aeo]s? )?[A-ZÀ-Ý][\wÀ-ÿ'-]+)*)")


def _mentioned_states(question: str, normalized: str) -> set[str]:
    found = {token for token in re.findall(r"\b[A-Z]{2}\b", question) if token in VALID_UFS}
    consumed: list[tuple[int, int]] = []
    for name, code in sorted(UF_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        if name == "para" and "pará" not in question.casefold():
            continue  # the preposition, not the state
        match = re.search(rf"\b{re.escape(name)}\b", normalized)
        if match and not any(match.start() >= a and match.end() <= b for a, b in consumed):
            found.add(code)
            consumed.append(match.span())
    return found


def _mentions_municipality(question: str, normalized: str) -> bool:
    if _CITY_WORD.search(normalized):
        return True
    for name in _NAMED_PLACE.findall(question):
        plain = _normalize(name)
        if plain in UF_ALIASES or plain in _MONTHS or plain == "brasil":
            continue
        if resolve_municipality(plain)["status"] in {"resolved", "ambiguous"}:
            return True
    return False


def _uncovered_filters(question: str, normalized: str, plan: QueryPlan) -> list[str]:
    """Explicit place, vaccine, age and dose restrictions the plan left out."""
    missing = []
    grouped = plan.group_by or ""
    municipality = plan.municipality_name or plan.municipality_code
    states = _mentioned_states(question, normalized)
    if grouped not in {"uf", "municipality"}:
        if plan.uf:
            if states and plan.uf not in states:
                missing.append("UF")
        elif states and not municipality:
            missing.append("UF")
        if not municipality and _mentions_municipality(question, normalized):
            missing.append("município")
    if _VACCINE.search(normalized) and not (plan.vaccine_text or plan.vaccine_code) and grouped != "vaccine":
        missing.append("vacina")
    if (_AGE.search(normalized) and plan.age_min is None and plan.age_max is None
            and grouped != "age"):
        missing.append("idade")
    if _DOSE.search(normalized) and grouped != "dose":
        missing.append("tipo de dose")
    return missing


def require_covered_plan(question: str, plan: QueryPlan) -> QueryPlan:
    """Convert an incompletely represented request into clarification.

    Returning a typed clarification preserves the original question for the UI
    and semantic fallback instead of executing a broader query.
    """
    missing = uncovered_constraints(question, plan)
    if not missing or plan.status == "needs_clarification":
        return plan
    payload = plan.model_dump()
    payload.update(
        status="needs_clarification",
        missing=missing,
        clarification_question=(
            "A pergunta contém restrições que não puderam ser representadas "
            "integralmente: " + ", ".join(missing) + "."
        ),
    )
    return QueryPlan.model_validate(payload)
