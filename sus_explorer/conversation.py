"""Session-owned analytical context and conservative follow-up interpretation."""
from __future__ import annotations

import re
import unicodedata

from .deterministic_planner import MONTHS, _explicit_uf
from .schemas import QueryPlan


def _fold(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold())
                   if not unicodedata.combining(c))


def refine_plan(message: str, context: dict | None) -> QueryPlan | None:
    """Apply only explicit field replacements to a prior analytical plan.

    A full new request is routed independently. Unrecognized fragments also go
    through normal classification instead of silently reusing old filters.
    """
    if not context or context.get("intent") not in {"analytic", "hybrid"}:
        return None
    previous = context.get("plan") or {}
    if previous.get("operation") not in {"count", "group", "timeseries", "temporal", "latency"}:
        return None
    normalized = _fold(message.strip()).rstrip("?!. ")
    if not normalized or re.search(r"\b(?:quantas?|quantos?|qual|explique|o que|como|porque|por que)\b", normalized):
        return None
    # A refinement has short, bounded syntax. Longer statements remain new turns.
    if len(normalized.split()) > 12:
        return None
    changes = {}
    uf = _explicit_uf(message)
    if uf == "PA" and not (re.search(r"\bPA\b", message) or "pará" in message.casefold()
                            or re.search(r"\b(?:no|do|em|estado de)\s+para\b", normalized)):
        uf = None  # "para" is also an ordinary preposition.
    if uf:
        changes["uf"] = uf
    elif re.search(r"\b(?:brasil|nacional|todo o pais)\b", normalized):
        changes["uf"] = None
        changes["municipality_name"] = None
        changes["municipality_code"] = None
    periods = [number for name, number in MONTHS.items()
               if re.search(rf"\b{name}\b", normalized)]
    years = [int(year) for year in re.findall(r"\b20\d{2}\b", normalized)]
    numeric_period = re.search(r"\b(0?[1-9]|1[0-2])[/.-](20\d{2})\b", normalized)
    if numeric_period:
        periods = [int(numeric_period.group(1))]
        years = [int(numeric_period.group(2))]
    if len(periods) > 1 or len(years) > 1:
        return None
    if periods:
        changes["month"] = periods[0]
    if years:
        changes["year"] = years[0]
    vaccine = re.search(r"\b(?:vacina|imunizante)\s+(?:para|contra|de)?\s*([\wÀ-ÿ][\wÀ-ÿ .-]*)", message, re.I)
    if vaccine:
        value = vaccine.group(1).strip(" .?!")
        value = re.split(r"\s+(?:em|no|na|para)\s+(?:(?:20\d{2})|(?:" + "|".join(MONTHS) + r")|(?:" + r"[A-Z]{2}" + r"))\b", value, maxsplit=1, flags=re.I)[0]
        if value:
            changes["vaccine_text"] = value
            changes["vaccine_code"] = None
    sex = re.search(r"\b(?:sexo\s+)?(feminino|masculino|mulheres|homens)\b", normalized)
    if sex:
        changes["sex"] = "F" if sex.group(1) in {"feminino", "mulheres"} else "M"
    age = re.search(r"\b(?:idade|idades?)\s+(?:entre|de)\s+(\d{1,3})\s+(?:e|a|ate)\s+(\d{1,3})\b", normalized)
    if age:
        changes.update(age_min=int(age.group(1)), age_max=int(age.group(2)))
    grouping = re.search(r"\bpor\s+(estado|uf|municipio|cidade|sexo|idade|faixa etaria|dose|vacina)\b", normalized)
    if grouping:
        if previous["operation"] not in {"count", "group"}:
            return None
        dimension = grouping.group(1)
        changes.update(operation="group", group_by={"estado": "uf", "cidade": "municipality",
                                                    "municipio": "municipality", "faixa etaria": "age",
                                                    "idade": "age", "vacina": "vaccine"}.get(dimension, dimension))
    municipality = re.search(r"\b(?:municipio|cidade)\s+(?:de\s+)?([\wÀ-ÿ -]+)", normalized)
    bare_place = None
    if not municipality and not changes and len(normalized.split()) <= 4:
        from .geography import resolve_municipality
        candidate = re.sub(r"^(?:em|no|na)\s+", "", normalized)
        bare_place = resolve_municipality(candidate)
        if bare_place["status"] == "resolved":
            changes.update(uf=bare_place["uf"], municipality_code=bare_place["code"],
                           municipality_name=None)
    if municipality:
        from .geography import resolve_municipality
        place = municipality.group(1).strip()
        resolved_place = resolve_municipality(place)
        if resolved_place["status"] == "resolved":
            changes.update(uf=resolved_place["uf"], municipality_code=resolved_place["code"],
                           municipality_name=None)
    if not changes:
        return None
    # Unknown words may carry an unsupported constraint. Never silently drop it.
    residue = normalized
    for name in MONTHS:
        residue = re.sub(rf"\b{name}\b", " ", residue)
    residue = re.sub(r"\b20\d{2}\b|\b(?:0?[1-9]|1[0-2])[/.-]20\d{2}\b", " ", residue)
    if uf:
        from .deterministic_planner import UF_ALIASES
        residue = re.sub(rf"\b{uf.casefold()}\b", " ", residue)
        for name, code in UF_ALIASES.items():
            if code == uf:
                residue = re.sub(rf"\b{re.escape(name)}\b", " ", residue)
    if vaccine:
        residue = residue.replace(_fold(vaccine.group(0)), " ", 1)
    for matched in (sex, age, grouping):
        if matched:
            residue = residue.replace(matched.group(0), " ", 1)
    if municipality and changes.get("municipality_code"):
        residue = residue.replace(municipality.group(0), " ", 1)
    if bare_place and bare_place["status"] == "resolved":
        residue = ""
    residue = re.sub(r"\b(?:e|em|no|na|para|por|de|do|da|o|a|agora|troque|mude|altere|considere|tambem|também|estado|uf|mes|ano|competencia|vacina|imunizante|brasil|nacional|todo|pais)\b", " ", residue)
    if re.search(r"[\wÀ-ÿ]", residue):
        return None
    resolved = set(changes)
    if "year" in changes:
        resolved.add("period")
    if "month" in changes and previous.get("year") is not None:
        resolved.add("period")
    remaining = [field for field in previous.get("missing", []) if field not in resolved]
    payload = {**previous, **changes, "status": "needs_clarification" if remaining else "ready",
               "missing": remaining,
               "clarification_question": ("Informe: " + ", ".join(remaining) + ".") if remaining else None}
    if previous["operation"] in {"temporal", "timeseries"}:
        if "month" in changes:
            payload["start_month"] = payload["end_month"] = changes["month"]
        if "year" in changes:
            payload["start_year"] = payload["end_year"] = changes["year"]
        payload["year"] = payload["month"] = None
    try:
        return QueryPlan.model_validate(payload)
    except ValueError:
        return None
