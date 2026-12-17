"""Small deterministic repairs for unambiguous analytical intent."""
from __future__ import annotations

import re

from .schemas import QueryPlan
from .lexicon import fold
from .planner_coverage import GROUP_DIMENSIONS, requested_grouping


def _text(question: str) -> str:
    return fold(question)


def normalize_plan(question: str, plan: QueryPlan) -> QueryPlan:
    """Fill only a grouping dimension stated plainly by the user.

    This is deliberately before the clarification decision, so an LLM omission
    does not turn a complete request into an unnecessary question to the user.
    """
    text = _text(question)
    # Same detection as the coverage check, so the repair and the check cannot disagree.
    group_by = requested_grouping(question)
    if group_by is None or plan.operation not in (None, "count", "group"):
        return plan
    if plan.operation == "group" and plan.group_by in GROUP_DIMENSIONS:
        return plan  # a valid choice of the model is kept; the coverage check judges it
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
