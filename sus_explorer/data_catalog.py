"""Compatibility adapter for the availability screen.

New callers should use :mod:`sus_explorer.availability`; this name remains for
the existing UI/API boundary.
"""
from __future__ import annotations

from .data.persistence.database import connect_reader
from .availability import inspect_availability


def inspect_competencies(*, uf: str, year: int, connect_db=connect_reader) -> dict:
    return inspect_availability(uf=uf, year=year, connect_db=connect_db)
