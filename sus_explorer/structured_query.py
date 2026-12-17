"""Filter form -> QueryPlan, with no language model (SW-25).

The form offers only what the plan can represent exactly, so nothing is
interpreted: every choice becomes one field. Age groups are the predefined
bands accepted by the disclosure policy.
"""
from __future__ import annotations

from .answer_format import location, period
from .lexicon import UF_NAMES
from .schemas import QueryPlan

OPERATIONS = {"count": "Total de doses", "group": "Doses por grupo", "timeseries": "Série mensal"}
GROUPS = {"vaccine": "vacina", "sex": "sexo", "age": "faixa etária (5 anos)", "uf": "UF",
          "municipality": "município", "dose": "dose", "race": "raça/cor"}
AGE_BANDS = {"Todas": (None, None), "0 a 4 anos": (0, 4), "5 a 9 anos": (5, 9),
             "10 a 19 anos": (10, 19), "20 a 59 anos": (20, 59), "60 anos ou mais": (60, None),
             "80 anos ou mais": (80, None)}
SEXES = {"Todos": None, "Feminino": "F", "Masculino": "M"}
DATE_BASES = {"competence": "mês de publicação", "application": "data de aplicação"}


def build_plan(*, operation: str, start: tuple[int, int], end: tuple[int, int],
               uf: str | None = None, vaccine_text: str = "", sex: str = "Todos",
               age_band: str = "Todas", group_by: str | None = None,
               date_basis: str = "competence") -> tuple[QueryPlan, str]:
    """Return the plan and a one-line description to show and keep in history."""
    if operation not in OPERATIONS:
        raise ValueError("Operação não disponível na consulta por filtros")
    if uf is not None and uf not in UF_NAMES:
        raise ValueError("UF inválida")
    if operation == "group" and group_by not in GROUPS:
        raise ValueError("Escolha como agrupar")
    if start > end:
        raise ValueError("O mês inicial vem depois do final")
    age_min, age_max = AGE_BANDS[age_band]
    fields = {"operation": operation, "uf": uf, "sex": SEXES[sex], "age_min": age_min,
              "age_max": age_max, "vaccine_text": vaccine_text.strip() or None,
              "group_by": group_by if operation == "group" else None, "date_basis": date_basis}
    if operation != "timeseries" and start == end:
        fields.update(year=start[0], month=start[1])
    else:
        fields.update(start_year=start[0], start_month=start[1], end_year=end[0], end_month=end[1])
    plan = QueryPlan(**fields)

    grouping = f" por {GROUPS[group_by]}" if operation == "group" and group_by is not None else ""
    parts = [OPERATIONS[operation] + grouping,
             location(plan), period(plan)]
    if plan.vaccine_text:
        parts.append(f"vacina: {plan.vaccine_text}")
    if sex != "Todos":
        parts.append(f"sexo: {sex.lower()}")
    if age_band != "Todas":
        parts.append(f"idade: {age_band}")
    parts.append(f"base: {DATE_BASES[date_basis]}")
    return plan, "Consulta por filtros: " + "; ".join(parts) + "."
