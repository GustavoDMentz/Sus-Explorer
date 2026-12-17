"""Question-to-plan agreement, checked in both directions, for every planner.

Pydantic validates a plan's shape. This module checks its meaning against the
original question, independently of the model and of its prompt:

* every explicit restriction (period, state, municipality, vaccine, manufacturer,
  age, sex, grouping) must be represented in the plan;
* no restriction may appear in the plan unless the question states it (an
  invented UF, year or vaccine is as wrong as a dropped one);
* restrictions the contract cannot represent (dose type, batch, facility, race as
  a filter, pregnancy, residence, relative periods) are reported as unsupported.

Entities are recognised with dictionaries (IBGE municipalities, the versioned
vaccine terminology, curated synonyms), not by the model. When in doubt the plan
becomes a clarification: a broader count is never executed in its place.
"""
from __future__ import annotations

import re
from functools import lru_cache

from .lexicon import FOLDED_MONTH_PATTERN, MONTH_NUMBERS, UF_ALIASES, fold
from .geography import municipalities, resolve_municipality
from .schemas import VALID_UFS, QueryPlan


_MONTHS = MONTH_NUMBERS
_MONTH_NAME = FOLDED_MONTH_PATTERN
_TEXT_PERIOD = re.compile(rf"\b(?P<month>{_MONTH_NAME})\s+de\s+(?P<year>20\d{{2}})\b")
_TEXT_RANGE = re.compile(
    rf"\b(?:de|entre)\s+(?P<start>{_MONTH_NAME})\s+(?:a|ate|e)\s+"
    rf"(?P<end>{_MONTH_NAME})\s+de\s+(?P<year>20\d{{2}})\b"
)
_NUMERIC_PERIOD = re.compile(r"\b(?P<month>0?[1-9]|1[0-2])[./-](?P<year>20\d{2})\b")
_ORDINAL = {"primeiro": 1, "1o": 1, "1": 1, "segundo": 2, "2o": 2, "2": 2,
            "terceiro": 3, "3o": 3, "3": 3, "quarto": 4, "4o": 4, "4": 4}
_SEMESTER = re.compile(r"\b(?P<n>primeiro|segundo|1o|2o|1|2)\s+semestre\s+de\s+(?P<year>20\d{2})\b")
_QUARTER = re.compile(
    r"\b(?P<n>primeiro|segundo|terceiro|quarto|ultimo|1o|2o|3o|4o|1|2|3|4)\s+trimestre\s+de\s+(?P<year>20\d{2})\b"
)
_YEAR = re.compile(r"\b(20\d{2})\b")


_normalize = fold


def _explicit_periods(question: str) -> set[tuple[int, int]]:
    normalized = _normalize(question)
    periods = {(int(match["year"]), _MONTHS[match["month"]])
               for match in _TEXT_PERIOD.finditer(normalized)}
    periods.update((int(match["year"]), _MONTHS[month])
                   for match in _TEXT_RANGE.finditer(normalized)
                   for month in (match["start"], match["end"]))
    periods.update((int(match["year"]), int(match["month"]))
                   for match in _NUMERIC_PERIOD.finditer(normalized))
    # Semesters and quarters are intervals: only their first and last months matter.
    for match in _SEMESTER.finditer(normalized):
        first = 1 if _ORDINAL[match["n"]] == 1 else 7
        periods.update({(int(match["year"]), first), (int(match["year"]), first + 5)})
    for match in _QUARTER.finditer(normalized):
        quarter = 4 if match["n"] == "ultimo" else _ORDINAL[match["n"]]
        first = 3 * quarter - 2
        periods.update({(int(match["year"]), first), (int(match["year"]), first + 2)})
    return periods


def _explicit_interval(question: str) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """The one interval the question names (a range, semester or quarter), if exactly one."""
    normalized = _normalize(question)
    matches = (list(_TEXT_RANGE.finditer(normalized)) + list(_SEMESTER.finditer(normalized))
               + list(_QUARTER.finditer(normalized)))
    periods = _explicit_periods(question)
    if len(matches) != 1 or len(periods) != 2:
        return None
    return min(periods), max(periods)


def _period_issues(question: str, normalized: str, plan: QueryPlan) -> list[str]:
    periods = _explicit_periods(question)
    years = {int(value) for value in _YEAR.findall(normalized)}
    monthly = plan.operation in ("timeseries", "temporal")
    issues: list[str] = []
    if periods:
        if monthly:
            if not all((plan.start_year, plan.start_month, plan.end_year, plan.end_month)):
                issues.append("período")
            else:
                start = (plan.start_year, plan.start_month)
                end = (plan.end_year, plan.end_month)
                if any(not start <= period <= end for period in periods) or start != min(periods) or end != max(periods):
                    issues.append("período")
        elif plan.has_interval():
            # An aggregate over an interval must cover exactly the months asked.
            if ((plan.start_year, plan.start_month) != min(periods)
                    or (plan.end_year, plan.end_month) != max(periods)):
                issues.append("período")
        elif len(periods) != 1 or (plan.year, plan.month) != next(iter(periods)):
            issues.append("período")
    elif years:
        if not monthly and plan.has_interval():
            # The question names only a year: an interval inside it is invented.
            issues.append("período")
        elif monthly:
            if any(plan.start_year is None or plan.end_year is None or
                   not plan.start_year <= year <= plan.end_year for year in years):
                issues.append("ano")
        elif len(years) != 1 or plan.year != next(iter(years)):
            issues.append("ano")
    # Invented period: the plan names a year or month the question does not.
    planned_years = {plan.year, plan.start_year, plan.end_year} - {None}
    if planned_years and not years:
        issues.append("ano não informado na pergunta")
    if plan.month is not None and not periods and not re.search(rf"\b(?:{_MONTH_NAME})\b", normalized):
        issues.append("mês não informado na pergunta")
    return list(dict.fromkeys(issues))


# --- dictionaries ---------------------------------------------------------------
_VACCINE_GROUPS = {
    "influenza": ("influenza", "gripe"),
    "covid": ("covid", "covid-19", "covid19", "coronavirus", "coronavac", "comirnaty", "spikevax"),
    "hpv": ("hpv", "papilomavirus"),
    "hepatite": ("hepatite", "hepatites"),
    "sarampo": ("sarampo", "caxumba", "rubeola", "triplice viral", "tetra viral", "tetraviral"),
    "polio": ("poliomielite", "polio", "paralisia infantil"),
    "bcg": ("bcg", "tuberculose"),
    "febre amarela": ("febre amarela",),
    "meningo": ("meningite", "meningococica", "meningococo", "meningo"),
    "pneumo": ("pneumococica", "pneumococo", "pneumo", "pneumonia"),
    "rotavirus": ("rotavirus",),
    "dtp": ("difteria", "tetano", "coqueluche", "dtp", "dtpa", "triplice bacteriana", "dupla adulto"),
    "dengue": ("dengue", "qdenga"),
    "varicela": ("varicela", "catapora"),
    "raiva": ("raiva", "antirrabica"),
    "penta": ("pentavalente", "hexavalente"),
    "zoster": ("herpes zoster", "zoster"),
    "mpox": ("mpox", "variola"),
    "vsr": ("vsr", "sincicial"),
    "chikungunya": ("chikungunya",),
    "hib": ("haemophilus", "hib"),
}
_MANUFACTURERS = ("pfizer", "biontech", "astrazeneca", "oxford", "janssen", "johnson", "moderna",
                  "sinovac", "butantan", "fiocruz", "bio-manguinhos", "biomanguinhos", "sanofi",
                  "pasteur", "gsk", "glaxo", "glaxosmithkline", "msd", "merck", "serum institute",
                  "takeda", "novavax", "sinopharm", "bharat", "covaxin", "sputnik", "fabricante",
                  "fabricantes", "laboratorio produtor")
_GROUP_WORDS = {"estado": "uf", "estados": "uf", "uf": "uf", "ufs": "uf",
                "municipio": "municipality", "municipios": "municipality", "cidade": "municipality",
                "cidades": "municipality", "sexo": "sex", "idade": "age", "faixa etaria": "age",
                "faixas etarias": "age", "dose": "dose", "tipo de dose": "dose", "vacina": "vaccine",
                "vacinas": "vaccine", "imunizante": "vaccine", "imunizantes": "vaccine",
                "imunobiologico": "vaccine", "estabelecimento": "facility", "estabelecimentos": "facility",
                "raca": "race", "raca/cor": "race", "raca cor": "race", "cor": "race",
                "sistema de origem": "system_origin", "sistema": "system_origin"}
# Filters the contract cannot express. Grouping by the same dimension is supported.
_UNSUPPORTED = (
    (re.compile(r"\b(?:primeira|segunda|terceira|quarta|[1-4][oa])s? doses?\b|\bdoses? (?:de reforco|unica|"
                r"adicional|inicial)\b|\breforcos?\b|\bd[1-4]\b"), "tipo de dose", "dose"),
    (re.compile(r"\blotes?\b"), "lote", None),
    (re.compile(r"\b(?:unidades? de saude|ubs|postos? de saude|cnes|hospita(?:l|is)|clinicas?)\b"),
     "estabelecimento", "facility"),
    (re.compile(r"\b(?:indigenas?|pretos?|pardos?|brancos?|amarelos?|quilombolas?)\b"), "raça/cor", "race"),
    (re.compile(r"\b(?:gestantes?|gravidas?|puerperas?|lactantes?)\b"), "gestação ou puerpério", None),
    (re.compile(r"\b(?:residentes?|moradores?|que moram|residencia)\b"), "município de residência", None),
    (re.compile(r"\bzona (?:rural|urbana)\b|\barea rural\b"), "zona rural ou urbana", None),
    (re.compile(r"\b(?:comorbidades?|grupos? prioritarios?|profissionais? de saude)\b"), "grupo prioritário", None),
    (re.compile(r"\bvia de administracao\b"), "via de administração", None),
)
_RELATIVE_PERIOD = re.compile(
    r"\b(?:ano passado|este ano|neste ano|esse ano|nesse ano|mes passado|este mes|neste mes|"
    r"ultimos? \d+ (?:meses|anos|dias)|ultimo mes|ultimo ano|ultimos meses|ultimos anos|semana)\b")
_AGE_WORDS = re.compile(r"\b(?:idos[oa]s?|criancas?|adolescentes?|adultos?|bebes?|recem-nascidos?|"
                        r"jovens|terceira idade|faixa etaria)\b")
_AGE_NUMBERS = re.compile(
    r"\b(?:entre|de|dos)\s+(\d{1,3})\s+(?:a|e|ate|aos)\s+(\d{1,3})\s+anos\b|"
    r"\b(?:maiores de|acima de|mais de|a partir de|menores de|abaixo de|ate|com)\s+(\d{1,3})\s+anos\b|"
    r"\b(\d{1,3})\s*(?:\+|anos ou mais|anos e mais)|\b(\d{1,3})\s+anos\b")
_SEX_F = re.compile(r"\b(?:mulheres?|feminino|feminina|meninas?)\b")
_SEX_M = re.compile(r"\b(?:homens?|masculino|masculina|meninos?)\b")
_PREPOSITIONS = {"em", "no", "na", "nos", "nas", "de", "do", "da", "dos", "das", "para", "pelo", "pela"}
# Municipality names that are also ordinary words in a question about vaccination.
_COMMON_WORDS = {"saude", "esperanca", "uniao", "bonito", "sossego", "paraiso", "alegria", "liberdade",
                 "progresso", "vacina", "brasil", "campanha", "rotina", "central", "ouro", "nova"}


def _tokens(normalized: str) -> list[str]:
    return re.sub(r"[^a-z0-9/' -]+", " ", normalized).split()


def _mentioned_states(question: str, normalized: str) -> set[str]:
    found = {token for token in re.findall(r"\b[A-Z]{2}\b", question) if token in VALID_UFS}
    consumed: list[tuple[int, int]] = []
    for name, code in sorted(UF_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        if name == "para" and "pará" not in question.casefold():
            continue  # the preposition, not the state
        for match in re.finditer(rf"\b{re.escape(name)}\b", normalized):
            if not any(match.start() >= a and match.end() <= b for a, b in consumed):
                found.add(code)
                consumed.append(match.span())
    return found


@lru_cache(maxsize=1)
def _municipality_names() -> frozenset[str]:
    return frozenset(name for name, _, _ in municipalities())


def _mentioned_municipalities(normalized: str) -> set[str]:
    """IBGE names that follow a place preposition, longest match first."""
    names = _municipality_names()
    words = _tokens(normalized)
    found = set()
    for index in range(1, len(words)):
        if words[index - 1] not in _PREPOSITIONS:
            continue
        for size in range(min(6, len(words) - index), 0, -1):
            candidate = " ".join(words[index:index + size])
            if candidate in names:
                if (candidate not in UF_ALIASES and candidate not in _MONTHS
                        and candidate not in _COMMON_WORDS):
                    found.add(candidate)
                break
    explicit = re.search(r"\b(?:municipio|cidade) (?:de )?([a-z' -]+?)(?: (?:em|no|na|e|entre|com|por)\b|$)",
                         re.sub(r"[^a-z0-9' -]+", " ", normalized))
    if explicit and explicit.group(1).strip() not in found:
        found.add(explicit.group(1).strip())  # named as a city: must resolve, or ask
    return found


@lru_cache(maxsize=1)
def _vaccine_acronyms() -> frozenset[str]:
    try:
        from .terminology import terminology
        concepts = terminology.load()["concepts"].values()
    except Exception:
        return frozenset()
    return frozenset(token for concept in concepts
                     for token in re.findall(r"\b[A-Za-z][A-Za-z0-9]{2,7}\b", concept.get("official_display") or "")
                     if token.isupper() or any(char.isdigit() for char in token))


def _vaccine_groups(normalized: str) -> set[str]:
    return {group for group, terms in _VACCINE_GROUPS.items()
            if any(re.search(rf"\b{re.escape(term)}\b", normalized) for term in terms)}


def _mentioned_vaccines(question: str, normalized: str) -> tuple[set[str], set[str]]:
    acronyms = {token for token in re.findall(r"\b[A-Za-z][A-Za-z0-9]{2,7}\b", question)
                if token in _vaccine_acronyms()} - VALID_UFS
    return _vaccine_groups(normalized), acronyms


_RANKING = re.compile(
    r"\b(?:quais|qual|que)\s+(?:foram\s+|sao\s+)?(?:os\s+|as\s+)?"
    r"(vacinas?|imunizantes?|imunobiologicos?|estados?|ufs?|municipios?|cidades?)\b"
    r"[^?.]*\b(?:mais|menos|maior|menor|maiores|menores)\b")
# "Vacinas mais aplicadas", "municípios com mais doses": a ranking without "quais".
_RANKED_SUBJECT = re.compile(
    r"\b(vacinas?|imunizantes?|imunobiologicos?|estados?|ufs?|municipios?|cidades?)\s+"
    r"(?:com\s+)?(?:mais|maior(?:es)?)\b")
GROUP_DIMENSIONS = frozenset(_GROUP_WORDS.values())


def _requested_grouping(normalized: str) -> str | None:
    match = re.search(r"\b(?:por|segundo|conforme|distribuicao por|ranking de|ranking por)\s+"
                      r"(tipo de dose|faixas? etarias?|raca/cor|raca cor|sistema de origem|[a-z/]+)", normalized)
    if match and match.group(1) in _GROUP_WORDS:
        return _GROUP_WORDS[match.group(1)]
    # "Quais vacinas foram mais aplicadas...": a ranking is a grouping, not a total.
    ranking = _RANKING.search(normalized) or _RANKED_SUBJECT.search(normalized)
    return _GROUP_WORDS.get(ranking.group(1)) if ranking else None


def requested_grouping(question: str) -> str | None:
    """The grouping a question asks for; the one definition the planner and the check share."""
    return _requested_grouping(_normalize(question))


def semantic_issues(question: str, plan: QueryPlan) -> tuple[list[str], list[str]]:
    """(unsupported restrictions, restrictions missing from or invented by the plan)."""
    normalized = _normalize(question)
    grouped = plan.group_by or ""
    unsupported = [label for pattern, label, group in _UNSUPPORTED
                   if pattern.search(normalized) and grouped != group]
    issues = _period_issues(question, normalized, plan)
    if _RELATIVE_PERIOD.search(normalized):
        issues.append("período relativo (informe mês e ano)")

    # place
    states = _mentioned_states(question, normalized)
    cities = _mentioned_municipalities(normalized)
    municipality = plan.municipality_name or plan.municipality_code
    if len(states) > 1 and grouped != "uf":
        issues.append("mais de uma UF")
    elif states and plan.uf not in states and not (grouped == "uf" and plan.uf is None):
        issues.append("UF")
    if plan.uf and not states and not cities:
        issues.append("UF não mencionada na pergunta")
    if cities and grouped != "municipality":
        if len(cities) > 1:
            issues.append("mais de um município")
        elif not municipality:
            issues.append("município")
        else:
            city = next(iter(cities))
            resolved = resolve_municipality(city, next(iter(states)) if len(states) == 1 else None)
            planned_code = plan.municipality_code
            if plan.municipality_name and _normalize(plan.municipality_name) != city:
                issues.append("município")
            elif planned_code and (resolved["status"] != "resolved" or resolved["code"] != planned_code):
                issues.append("município")
    if municipality and not cities:
        issues.append("município não mencionado na pergunta")

    # vaccine and manufacturer
    groups, acronyms = _mentioned_vaccines(question, normalized)
    planned_vaccine = _normalize(plan.vaccine_text or "")
    planned_groups = _vaccine_groups(planned_vaccine)
    if (groups or acronyms) and grouped != "vaccine":
        if not (plan.vaccine_text or plan.vaccine_code):
            issues.append("vacina")
        elif planned_groups and not planned_groups & groups:
            issues.append("vacina")
    if plan.vaccine_text and not (groups or acronyms or planned_vaccine in normalized):
        issues.append("vacina não mencionada na pergunta")
    if plan.vaccine_code and plan.vaccine_code not in re.findall(r"\d+", normalized) and not (groups or acronyms):
        issues.append("código de vacina não mencionado na pergunta")
    for name in _MANUFACTURERS:
        # A manufacturer alone ("doses da Pfizer") is not a vaccine: it must come
        # with a vaccine the question names and be part of the planned name.
        if re.search(rf"\b{re.escape(name)}\b", normalized) and (
                name not in planned_vaccine or not (groups or acronyms)):
            unsupported.append("fabricante (só como parte do nome oficial da vacina)")
            break

    # age
    numbers = {int(value) for match in _AGE_NUMBERS.finditer(normalized) for value in match.groups() if value}
    bounds = {plan.age_min, plan.age_max} - {None}
    if grouped != "age":
        if (numbers or _AGE_WORDS.search(normalized)) and not bounds:
            issues.append("idade")
        elif numbers and any(n not in bounds and n - 1 not in bounds and n + 1 not in bounds for n in numbers):
            issues.append("idade")
    if bounds and not numbers and not _AGE_WORDS.search(normalized):
        issues.append("idade não mencionada na pergunta")

    # sex
    female, male = bool(_SEX_F.search(normalized)), bool(_SEX_M.search(normalized))
    if grouped != "sex":
        if female and male and plan.sex:
            issues.append("sexo (a pergunta cita os dois)")
        elif female != male and plan.sex != ("F" if female else "M"):
            issues.append("sexo")
    if plan.sex and not (female or male):
        issues.append("sexo não mencionado na pergunta")

    # grouping
    requested = _requested_grouping(normalized)
    if requested and (plan.operation != "group" or grouped != requested):
        issues.append("agrupamento")
    return list(dict.fromkeys(unsupported)), list(dict.fromkeys(issues))


# What a model may say is missing when the question in fact states it.
_SLOT_LABELS = re.compile(
    r"(?:year|ano|month|mes|period|periodo|start_year|start_month|end_year|end_month|"
    r"competencia|uf|estado|state|sigla da uf)")


def fill_explicit_slots(question: str, plan: QueryPlan) -> QueryPlan:
    """Fill a count/group plan's year, month, interval and UF when the question states exactly one.

    Calibrates a small model that asks for data the question already gives
    ("Doses por sexo em Minas Gerais em abril de 2026" -> "de qual ano?"). The
    limits keep it from widening anything:

    * only empty fields are filled; a value the model chose is never replaced;
    * a value is taken only when the question names exactly one candidate;
    * a clarification is released only when everything it asked for is a
      period or a UF, the question carries no relative period, and the result
      has a year and passes the two-way coverage check; otherwise the model's
      own question stands.
    """
    if plan.operation not in ("count", "group") or plan.day is not None:
        return plan
    asked = [_normalize(item).strip() for item in plan.missing]
    clarifying = plan.status == "needs_clarification"
    if clarifying and (not asked or not all(_SLOT_LABELS.fullmatch(item) for item in asked)):
        return plan
    normalized = _normalize(question)
    if _RELATIVE_PERIOD.search(normalized):
        return plan
    payload = plan.model_dump()
    if plan.year is None:
        periods = _explicit_periods(question)
        years = {int(value) for value in _YEAR.findall(normalized)}
        if len(periods) == 1 and plan.month in (None, next(iter(periods))[1]):
            payload["year"], payload["month"] = next(iter(periods))
        elif (plan.month is None and not periods and len(years) == 1
              and not re.search(rf"\b(?:{_MONTH_NAME})\b", normalized)):
            payload["year"] = next(iter(years))
    interval_fields = ("start_year", "start_month", "end_year", "end_month")
    partial = [name for name in interval_fields if getattr(plan, name) is not None]
    if (partial and len(partial) < 4 and _explicit_interval(question) is None
            and all(name.endswith("year") and getattr(plan, name) == payload["year"] for name in partial)):
        # A half-filled interval that only repeats the year carries no restriction;
        # the result still has to pass the two-way coverage check below.
        for name in partial:
            payload[name] = None
    if (plan.month is None and all(getattr(plan, name) is None for name in interval_fields)
            and (interval := _explicit_interval(question))):
        (payload["start_year"], payload["start_month"]), (payload["end_year"], payload["end_month"]) = interval
    if plan.uf is None and plan.group_by != "uf":
        states = _mentioned_states(question, normalized)
        if len(states) == 1:
            payload["uf"] = next(iter(states))
    if clarifying:
        payload.update(status="ready", missing=[], clarification_question=None)
    try:
        candidate = QueryPlan.model_validate(payload)
    except ValueError:
        return plan
    if clarifying:
        unsupported, issues = semantic_issues(question, candidate)
        if unsupported or issues or (candidate.year is None and not candidate.has_interval()):
            return plan
    return candidate


def uncovered_constraints(question: str, plan: QueryPlan) -> list[str]:
    unsupported, issues = semantic_issues(question, plan)
    return unsupported + issues


def require_covered_plan(question: str, plan: QueryPlan) -> QueryPlan:
    """Turn any disagreement into a clarification; never execute a different query."""
    unsupported, issues = semantic_issues(question, plan)
    if not unsupported and not issues:
        return plan
    if unsupported:
        message = ("O SUS Explorer não consegue filtrar por: " + ", ".join(unsupported)
                   + ". Reformule sem essa restrição; nenhum total mais amplo foi calculado no lugar.")
    elif plan.status == "needs_clarification" and plan.clarification_question:
        message = plan.clarification_question
    else:
        message = ("A pergunta contém restrições que não puderam ser representadas "
                   "integralmente: " + ", ".join(issues) + ".")
    payload = plan.model_dump()
    payload.update(status="needs_clarification", missing=(unsupported + issues)[:20],
                   clarification_question=message[:500])
    return QueryPlan.model_validate(payload)
