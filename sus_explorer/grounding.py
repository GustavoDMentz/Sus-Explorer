"""Deterministic check of the numbers written by the language model.

Every figure in generated text must exist in the calculated result or in the cited
evidence. This catches invented counts, percentages, years and article numbers. It does
not catch a false statement without figures, or a number spelled out in words.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

# A run of digits with optional separators, not glued to letters (SHA-256 stays whole).
_TOKEN = re.compile(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*(?![A-Za-z0-9_])")
_LIST_MARKER = re.compile(r"(?m)^\s*(?:#+\s*)?\d{1,2}[.)]\s")
_GROUPED = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?")
_IGNORED_KEYS = re.compile(r"sha|hash|elapsed|seconds|_ms$|trace|_id$", re.IGNORECASE)


def _readings(token: str) -> set[Decimal]:
    """The values a token can mean in Brazilian or in data notation."""
    candidates = []
    if _GROUPED.fullmatch(token):
        candidates.append(token.replace(".", "").replace(",", "."))
    if "," in token:
        candidates.append(token.replace(".", "").replace(",", "."))
    else:
        candidates.append(token)
    values = set()
    for candidate in candidates:
        try:
            values.add(Decimal(candidate))
        except InvalidOperation:
            continue
    # "2.5.1" and the like: fall back to the parts.
    return values or {Decimal(part) for part in re.findall(r"\d+", token)}


def _source_values(item, values: set[Decimal]) -> None:
    if isinstance(item, bool) or item is None:
        return
    if isinstance(item, (int, float, Decimal)):
        values.add(abs(Decimal(str(item))))
    elif isinstance(item, str):
        for token in _TOKEN.findall(item):
            values.update(_readings(token))
            values.update(Decimal(part) for part in re.findall(r"\d+", token))
    elif isinstance(item, dict):
        for key, value in item.items():
            if not _IGNORED_KEYS.search(str(key)):
                _source_values(value, values)
    elif isinstance(item, (list, tuple, set)):
        values.add(Decimal(len(item)))  # "nos 12 meses", "as 3 vacinas"
        for value in item:
            _source_values(value, values)


def _matches(value: Decimal, sources: set[Decimal]) -> bool:
    if value in sources:
        return True
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or exponent >= 0:
        return False
    quantum = Decimal(1).scaleb(exponent)
    for source in sources:  # "12,5%" for a calculated 12.4999…
        try:
            if source.quantize(quantum) == value:
                return True
        except InvalidOperation:
            continue
    return False


def ungrounded_numbers(answer: str, *sources) -> list[str]:
    """Figures written in ``answer`` that none of ``sources`` contains."""
    allowed: set[Decimal] = set()
    for source in sources:
        _source_values(source, allowed)
    return [token for token in _TOKEN.findall(_LIST_MARKER.sub("", answer))
            if not any(_matches(value, allowed) for value in _readings(token))]
