"""Small, auditable response renderer for already aggregated results.

This is intentionally not a replacement for the analytical executor.  It lets a
simple successful PostgreSQL result remain useful when local text generation is
slow or unavailable.
"""
from __future__ import annotations


def _period(plan) -> str:
    if plan.year is None:
        return "o período solicitado"
    return f"{plan.month:02d}/{plan.year}" if plan.month else str(plan.year)


def render(plan, result) -> str:
    data = result.data
    if plan.operation == "count":
        if data.get("suppressed"):
            value = data.get("count_display", "suprimido")
        else:
            value = str(data.get("doses", "—"))
        return f"Foram registrados {value} doses/registros em {plan.uf}, no período {_period(plan)}."
    if plan.operation == "group":
        rows = data.get("rows") or []
        if not rows:
            return "A consulta foi concluída, mas não encontrou grupos com registros para os filtros informados."
        first = rows[0]
        label = (first.get("official_display") or first.get("display") or first.get("value")
                 or first.get("code") or "grupo não identificado")
        count = first.get("count_display") if first.get("count") is None else first.get("count")
        return f"O grupo com maior número de doses/registros foi {label}: {count}."
    if plan.operation in ("timeseries", "temporal"):
        return "A série agregada foi calculada pelo PostgreSQL. Consulte a tabela e a proveniência para os valores por competência."
    if plan.operation == "latency":
        return "A latência foi calculada sobre os registros válidos da consulta."
    return "A consulta foi concluída com dados agregados verificáveis."
