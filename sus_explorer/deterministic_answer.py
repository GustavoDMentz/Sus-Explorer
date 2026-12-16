"""Small, auditable response renderer for already aggregated results.

This is intentionally not a replacement for the analytical executor.  It lets a
simple successful PostgreSQL result remain useful when local text generation is
slow or unavailable.
"""
from __future__ import annotations

from .answer_format import count_answer, group_answer, scope_sentence


def render(plan, result) -> str:
    data = result.data
    if plan.operation == "count":
        return count_answer(plan, data, result.provenance)
    if plan.operation == "group":
        return group_answer(plan, data, result.provenance)
    if plan.operation in ("timeseries", "temporal"):
        text = "A série mensal está apresentada abaixo."
    elif plan.operation == "latency":
        text = "A latência foi calculada sobre os registros válidos da consulta."
    else:
        text = "A consulta foi concluída com dados agregados verificáveis."
    return text + "\n\n" + scope_sentence(plan, result.provenance)
