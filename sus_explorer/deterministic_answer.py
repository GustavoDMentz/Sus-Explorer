"""Small, auditable response renderer for already aggregated results.

This is intentionally not a replacement for the analytical executor.  It lets a
simple successful PostgreSQL result remain useful when local text generation is
slow or unavailable.
"""
from __future__ import annotations

from .answer_format import count_answer, group_answer


def render(plan, result) -> str:
    data = result.data
    if plan.operation == "count":
        return count_answer(plan, data)
    if plan.operation == "group":
        return group_answer(plan, data)
    if plan.operation in ("timeseries", "temporal"):
        basis = "data de aplicação" if plan.date_basis == "application" else "competência de publicação"
        return f"A série mensal está apresentada abaixo, com os valores por {basis}."
    if plan.operation == "latency":
        return "A latência foi calculada sobre os registros válidos da consulta."
    return "A consulta foi concluída com dados agregados verificáveis."
