"""User-facing descriptions for acquisition slices; never used for execution."""
from __future__ import annotations

import re


_UFS = {"RS": "Rio Grande do Sul", "SP": "São Paulo", "RJ": "Rio de Janeiro",
        "MG": "Minas Gerais", "SC": "Santa Catarina", "PR": "Paraná", "DF": "Distrito Federal"}
_MONTHS = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
           "agosto", "setembro", "outubro", "novembro", "dezembro")
_PARTITION = re.compile(r"ano=(\d{4})/mes=(\d{2})/uf=([A-Z]{2})$")


def describe_partitions(partitions: list[str]) -> str:
    """Consolidate trusted partition labels into a readable requested period."""
    parsed = []
    for label in partitions:
        match = _PARTITION.fullmatch(label)
        if match is None:
            continue
        parsed.append((int(match.group(1)), int(match.group(2)), match.group(3)))
    if not parsed:
        return "Período informado na consulta."
    by_uf = {}
    for year, month, uf in parsed:
        by_uf.setdefault(uf, {}).setdefault(year, []).append(month)
    descriptions = []
    for uf, years in sorted(by_uf.items()):
        place = _UFS.get(uf, uf)
        for year, months in sorted(years.items()):
            months = sorted(set(months))
            if months == list(range(1, 13)):
                period = f"janeiro a dezembro de {year}"
            elif len(months) == 1:
                period = f"{_MONTHS[months[0] - 1]} de {year}"
            else:
                period = f"{_MONTHS[months[0] - 1]} a {_MONTHS[months[-1] - 1]} de {year}"
            descriptions.append(f"{place} — {period}")
    return "; ".join(descriptions) + "."
