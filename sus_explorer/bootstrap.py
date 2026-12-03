"""Bounded, operator-authorized initial population plans.

This module only produces monthly/UF job payloads.  It performs no network or
database action itself; callers must estimate the official resources and then
explicitly enqueue the returned jobs.
"""
from __future__ import annotations

from .query_result import months
from .data.persistence.ingest_csv import UFS


def bootstrap_jobs(*, start_year: int, start_month: int, end_year: int,
                   end_month: int, ufs: list[str] | None = None,
                   max_resources: int = 1) -> list[list[str]]:
    """Return one all-selected-UF job per official monthly resource.

    One resource per job keeps the staging bound independent of the selected
    historical interval and lets the persistent worker resume safely between
    competencies.
    """
    selected = sorted(set(ufs or sorted(UFS)))
    if not selected or any(uf not in UFS for uf in selected):
        raise ValueError("UFs inválidas para bootstrap")
    if not isinstance(max_resources, int) or not 1 <= max_resources <= 120:
        raise ValueError("Limite de recursos inválido")
    period = list(months(start_year, start_month, end_year, end_month))
    if not period:
        raise ValueError("Intervalo de bootstrap vazio")
    if len(period) > max_resources:
        raise ValueError("O intervalo excede o limite de recursos autorizado")
    return [[f"ano={year}/mes={month:02d}/uf={uf}" for uf in selected]
            for year, month in period]
