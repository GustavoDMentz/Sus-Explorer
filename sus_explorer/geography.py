"""Deterministic municipality resolution using IBGE's municipality catalogue.

The catalogue is kept in process after its first successful load.  Deployments
may bundle ``municipalities_ibge.json`` next to this module; otherwise the
official IBGE public catalogue is used.  A catalogue failure never guesses a
location: the planner remains responsible for asking the user.
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import unicodedata


IBGE_MUNICIPALITIES_URL = "https://servicodados.ibge.gov.br/api/v1/localidades/municipios"


def normalize_name(value: str) -> str:
    value = " ".join(value.casefold().replace("-", " ").split())
    folded = unicodedata.normalize("NFKD", value)
    return "".join(char for char in folded if not unicodedata.combining(char))


@lru_cache(maxsize=1)
def municipalities() -> tuple[tuple[str, str, str], ...]:
    """Return ``(normalized name, IBGE code, UF)`` from an official catalogue."""
    packaged = Path(__file__).with_name("municipalities_ibge.json")
    if not packaged.exists():
        return ()
    try:
        raw = json.loads(packaged.read_text(encoding="utf-8"))
        rows = raw.get("municipalities", raw) if isinstance(raw, dict) else raw
    except (OSError, ValueError, AttributeError):
        return ()
    entries = []
    for row in rows:
        try:
            uf = row.get("uf") or row["microrregiao"]["mesorregiao"]["UF"]["sigla"]
            entries.append((normalize_name(row["nome"]), str(row["id"]), uf.upper()))
        except (KeyError, TypeError, AttributeError):
            continue
    return tuple(entries)


def resolve_municipality(name: str, uf: str | None = None) -> dict:
    """Resolve a municipality without silently correcting a supplied UF."""
    target = normalize_name(name)
    candidates = [item for item in municipalities() if item[0] == target]
    if uf:
        requested_uf = uf.upper()
        in_uf = [item for item in candidates if item[2] == requested_uf]
        if candidates and not in_uf:
            return {"status": "inconsistent", "candidates": candidates}
        candidates = in_uf
    if len(candidates) == 1:
        _, code, resolved_uf = candidates[0]
        return {"status": "resolved", "code": code, "uf": resolved_uf}
    return {"status": "ambiguous" if candidates else "not_found", "candidates": candidates}


def resolve_plan_geography(plan):
    """Apply catalogue results while retaining an explicit UF contradiction."""
    if not plan.municipality_name:
        return plan
    result = resolve_municipality(plan.municipality_name, plan.uf)
    payload = plan.model_dump()
    if result["status"] == "resolved":
        payload.update(municipality_code=result["code"], municipality_name=None, uf=result["uf"])
        payload["missing"] = [field for field in payload.get("missing", []) if field != "uf"]
        if payload["status"] == "needs_clarification" and not payload["missing"]:
            payload.update(status="ready", clarification_question=None)
    elif result["status"] == "inconsistent":
        payload.update(status="needs_clarification", missing=["municipality", "uf"],
                       clarification_question="O município informado não pertence à UF indicada. Confira a localidade.")
    elif result["status"] == "ambiguous":
        payload.update(status="needs_clarification", missing=["uf"],
                       clarification_question="Há municípios com esse nome em mais de uma UF. Informe o estado.")
    return plan.__class__.model_validate(payload)
