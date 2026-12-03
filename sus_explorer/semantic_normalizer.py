"""Small deterministic repairs for unambiguous analytical intent."""
from __future__ import annotations

import re
import unicodedata

from .schemas import QueryPlan


def _text(question: str) -> str:
    folded = unicodedata.normalize("NFKD", question.casefold())
    return "".join(char for char in folded if not unicodedata.combining(char))


def normalize_plan(question: str, plan: QueryPlan) -> QueryPlan:
    """Fill only a grouping dimension stated plainly by the user.

    This is deliberately before the clarification decision, so an LLM omission
    does not turn a complete request into an unnecessary question to the user.
    """
    text = _text(question)
    dimensions = (
        (r"\b(?:vacinas?|imunobiologicos?)\s+mais\s+aplicad", "vaccine"),
        (r"\b(?:municipios?|cidades?)\s+(?:com\s+)?(?:maior|mais)", "municipality"),
        (r"\b(?:por|distribuicao\s+por)\s+faixa\s+etaria", "age"),
        (r"\b(?:por|distribuicao\s+por)\s+sexo", "sex"),
    )
    group_by = next((dimension for pattern, dimension in dimensions if re.search(pattern, text)), None)
    if group_by is None:
        return plan
    payload = plan.model_dump()
    payload.update(operation="group", group_by=group_by)
    ranking = re.search(r"\b(?:top|primeir[ao]s?|cinco|dez|\d+)\b", text)
    if ranking:
        numeric = re.search(r"\b(\d{1,3})\b", text)
        if numeric:
            payload["top_n"] = int(numeric.group(1))
        elif re.search(r"\bcinco\b", text):
            payload["top_n"] = 5
        elif re.search(r"\bdez\b", text):
            payload["top_n"] = 10
    # A clarification caused only by an omitted grouping dimension is now stale.
    if payload.get("status") == "needs_clarification" and set(payload.get("missing", [])) <= {"group_by"}:
        payload.update(status="ready", missing=[], clarification_question=None)
    return QueryPlan.model_validate(payload)
