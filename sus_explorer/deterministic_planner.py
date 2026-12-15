"""Conservative deterministic planner for a small, auditable subset of SI-PNI questions.

Returns None when the entire utterance does not match a supported grammar.
No partial interpretation or guessing of missing parameters.
"""
from __future__ import annotations

import re
import unicodedata

from sus_explorer.schemas import QueryPlan

MONTHS = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
    "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}
MONTH = "(?:" + "|".join(MONTHS) + ")"
UF = "(?:AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO)"
YEAR = r"20\d{2}"

# Official UF names are semantic aliases for their codes.  This remains a
# conservative parser: it only returns a plan when every required dimension is
# explicit; richer questions continue through the typed LLM planner.
UF_ALIASES = {
    "acre": "AC", "alagoas": "AL", "amapa": "AP", "amazonas": "AM",
    "bahia": "BA", "ceara": "CE", "distrito federal": "DF", "espirito santo": "ES",
    "goias": "GO", "maranhao": "MA", "mato grosso": "MT", "mato grosso do sul": "MS",
    "minas gerais": "MG", "para": "PA", "paraiba": "PB", "parana": "PR",
    "pernambuco": "PE", "piaui": "PI", "rio de janeiro": "RJ", "rio grande do norte": "RN",
    "rio grande do sul": "RS", "estado gaucho": "RS", "gaucho": "RS",
    "rondonia": "RO", "roraima": "RR", "santa catarina": "SC", "sao paulo": "SP",
    "sergipe": "SE", "tocantins": "TO",
}
_LOCATION = "(?:" + "|".join(
    re.escape(name) for name in sorted(UF_ALIASES, key=len, reverse=True)
) + rf"|{UF})"

def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in value if not unicodedata.combining(char))


def _explicit_uf(question: str) -> str | None:
    tokens = re.findall(r"\b[A-Z]{2}\b", question.upper())
    codes = [token for token in tokens if re.fullmatch(UF, token)]
    normalized = _normalize(question)
    # Longest names first prevents "mato grosso" from also matching the
    # distinct state name "mato grosso do sul".
    aliases = []
    consumed: list[tuple[int, int]] = []
    for name, code in sorted(UF_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        match = re.search(rf"\b{re.escape(name)}\b", normalized)
        if match and not any(match.start() >= start and match.end() <= end for start, end in consumed):
            aliases.append(code)
            consumed.append(match.span())
    values = set(codes + aliases)
    return values.pop() if len(values) == 1 else None

# Full-string grammars are the semantic-integrity boundary for the fast path.
# They are intentionally small: a question is accepted only if this grammar
# consumes the *entire* normalized utterance.  This is stronger than detecting
# a few forbidden words, because any unrepresented qualifier makes the match
# fail and is delegated unchanged to the typed semantic planner.
_COUNT = re.compile(
    rf"(?:quantas doses foram aplicadas|qual o total de doses|total de doses)"
    rf" (?:no|em) (?P<uf>{UF})"
    rf" (?:em )?(?:(?P<month>{MONTH}) de |(?P<month_num>0?[1-9]|1[0-2])[/.-])?(?P<year>{YEAR})\??",
    re.IGNORECASE,
)
_NATIONAL_MONTH_COUNT = re.compile(
    rf"(?:quantas? (?:doses|vacinas|registros)(?: de vacinas)? foram aplicad[ao]s|"
    rf"qual o total de (?:doses|registros))"
    rf" (?:em |no (?:mes de )?)?(?P<month>{MONTH})(?: de (?P<year>{YEAR}))?\??",
    re.IGNORECASE,
)
_ANNUAL_COUNT = re.compile(
    rf"(?:quantas doses(?: de vacinas)? foram aplicadas|"
    rf"qual o total de doses|total de doses)"
    rf" (?:no|em) (?P<location>{_LOCATION})"
    rf" (?:em )?(?P<year>{YEAR})\??",
    re.IGNORECASE,
)
_TEMPORAL = re.compile(
    rf"(?P<intent>qual foi a variacao mensal das doses|"
    rf"calcule a segunda diferenca das doses|"
    rf"calcule a terceira diferenca das doses)"
    rf" (?:no|em) (?P<uf>{UF})"
    rf" (?:de|entre) (?P<start>{MONTH}) (?:a|ate|e)"
    rf" (?P<end>{MONTH}) de (?P<year>{YEAR})\??",
    re.IGNORECASE,
)

def deterministic_plan(question: str) -> QueryPlan | None:
    """Recognize complete, unambiguous templates; otherwise delegate to LLM."""
    if not isinstance(question, str) or len(question) > 2048:
        return None
    q = _normalize(question.strip())
    match = _COUNT.fullmatch(q)
    if match:
        payload = {
            "operation": "count",
            "uf": match["uf"].upper(),
            "year": int(match["year"]),
        }
        if match["month"] or match["month_num"]:
            payload["month"] = (MONTHS[match["month"]] if match["month"] else int(match["month_num"]))
    else:
        match = _NATIONAL_MONTH_COUNT.fullmatch(q)
        if match:
            payload = {"operation": "count", "month": MONTHS[match["month"]],
                       "year": int(match["year"]) if match["year"] else None}
            if not match["year"]:
                payload.update(status="needs_clarification", missing=["year"],
                               clarification_question="De qual ano?")
            return QueryPlan.model_validate(payload)
        match = _ANNUAL_COUNT.fullmatch(q)
        if match:
            uf = _explicit_uf(match["location"])
            if uf is None:
                return None
            payload = {"operation": "count", "uf": uf, "year": int(match["year"])}
        else:
            match = _TEMPORAL.fullmatch(q)
            if not match:
                return None
            start, end = MONTHS[match["start"]], MONTHS[match["end"]]
            if start > end:
                return None
            intent = match["intent"]
            order = 3 if "terceira" in intent else 2 if "segunda" in intent else 1
            payload = {
                "operation": "temporal",
                "uf": match["uf"].upper(),
                "start_year": int(match["year"]),
                "start_month": start,
                "end_year": int(match["year"]),
                "end_month": end,
                "temporal_analysis": {
                    "order": order,
                    "comparison": "mom",
                    "metric": "doses",
                    "granularity": "monthly",
                },
            }
    try:
        plan = QueryPlan.model_validate(payload)
    except ValueError:
        return None
    return plan if plan.status == "ready" else None
