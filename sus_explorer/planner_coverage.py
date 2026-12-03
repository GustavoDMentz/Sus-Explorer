"""Question-to-plan coverage checks shared by deterministic and LLM planners.

Pydantic validates a plan's shape.  This module adds a separate, conservative
check that explicit temporal and demographic constraints in the original
question were not silently lost before a plan reaches the executor.
"""
from __future__ import annotations

import re
import unicodedata

from .schemas import QueryPlan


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
