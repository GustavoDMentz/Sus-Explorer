"""The one vocabulary of states, months and text folding (SW-09).

Every module that reads a question or writes an answer takes these from here.
Defining them in several places let the planner, the coverage check and the
answer drift apart: a synonym recognized in one and not in another becomes a
dropped or invented filter. ``tests/unit/test_lexicon.py`` fails if another
module defines them again.
"""
from __future__ import annotations

import re
import unicodedata


def fold(value: str) -> str:
    """Casefold and strip accents: "São Paulo" -> "sao paulo", "Março" -> "marco"."""
    return "".join(char for char in unicodedata.normalize("NFKD", value.casefold())
                   if not unicodedata.combining(char))


UF_NAMES: dict[str, str] = {
    "AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas", "BA": "Bahia",
    "CE": "Ceará", "DF": "Distrito Federal", "ES": "Espírito Santo", "GO": "Goiás",
    "MA": "Maranhão", "MT": "Mato Grosso", "MS": "Mato Grosso do Sul", "MG": "Minas Gerais",
    "PA": "Pará", "PB": "Paraíba", "PR": "Paraná", "PE": "Pernambuco", "PI": "Piauí",
    "RJ": "Rio de Janeiro", "RN": "Rio Grande do Norte", "RS": "Rio Grande do Sul",
    "RO": "Rondônia", "RR": "Roraima", "SC": "Santa Catarina", "SP": "São Paulo",
    "SE": "Sergipe", "TO": "Tocantins",
}
UF_CODES: tuple[str, ...] = tuple(UF_NAMES)
UF_CODE_PATTERN = "(?:" + "|".join(UF_CODES) + ")"
# Folded official names, plus the colloquial names already in use.
UF_ALIASES: dict[str, str] = {fold(name): code for code, name in UF_NAMES.items()} | {
    "estado gaucho": "RS", "gaucho": "RS",
}

MONTH_NAMES: tuple[str, ...] = (
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
)
# Folded name -> number ("marco" -> 3).
MONTH_NUMBERS: dict[str, int] = {fold(name): number for number, name in enumerate(MONTH_NAMES, 1)}
FOLDED_MONTH_PATTERN = "(?:" + "|".join(MONTH_NUMBERS) + ")"
# For text that was not folded: accepts "março" and "marco".
MONTH_PATTERN = "(?:" + "|".join(dict.fromkeys(MONTH_NAMES + tuple(MONTH_NUMBERS))) + ")"

assert len(UF_CODES) == 27 and all(re.fullmatch("[A-Z]{2}", code) for code in UF_CODES)
