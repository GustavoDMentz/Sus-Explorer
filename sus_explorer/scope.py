"""Explicit analytical scope boundaries for the SI-PNI-only product."""
from __future__ import annotations

import re
from .lexicon import fold


_UNSUPPORTED = (
    (re.compile(r"\b(?:producao|procedimentos?)\s+ambulatori"),
     "produção ou procedimentos ambulatoriais"),
    (re.compile(r"\b(?:valor(?:es)?\s+financeir|faturamento|custo(?:s)?\s+hospitalar)"),
     "valores financeiros"),
    # The data counts doses, not people (SW-24): "pessoas foram vacinadas",
    # "quantos vacinados", "indivíduos que tomaram a vacina" ask for people.
    (re.compile(r"\b(?:pacientes?\s+unic|(?:pessoas?|individuos?|cidadaos?)\s+"
                r"(?:que\s+)?(?:ja\s+)?(?:foram\s+|estao\s+|se\s+)?"
                r"(?:vacinad|imunizad|tomaram|receberam|vacinaram)|"
                r"quant[oa]s\s+(?:foram\s+)?(?:vacinad|imunizad)[oa]s\b)"),
     "pessoas ou pacientes únicos"),
    (re.compile(r"\b(?:numero|quantidade|total)\s+de\s+atendimentos?\b"),
     "quantidade de atendimentos"),
    (re.compile(r"\bcobertura\s+vacinal\b"), "cobertura vacinal"),
    (re.compile(r"\b(?:mort(?:e|es)|morr\w*|obitos?|eventos?\s+adversos?)\b"),
     "óbitos ou eventos adversos"),
    # Input is accent-folded before matching: "serão aplicadas" becomes
    # "serao aplicadas".  Match complete verbal stems, not a prefix followed
    # by a word boundary inside "aplicadas".
    (re.compile(r"\b(?:ser(?:a|ao|iam)\s+aplic\w*|previs(?:ao|oes)|"
                r"prever|estimativas?\s+futuras?)\b"),
     "previsões futuras"),
    (re.compile(r"\b(?:causad[ao]s?\s+por|movimentos?\s+antivacina)\b"),
     "causalidade"),
)


def unsupported_scope(question: str) -> str | None:
    normalized = fold(question)
    for pattern, label in _UNSUPPORTED:
        if pattern.search(normalized):
            return label
    return None


def scope_message(label: str) -> str:
    return (
        f"O SUS Explorer atual não possui dados para responder sobre {label}. "
        "A base analítica implementada contém eventos de doses registradas no SI-PNI; "
        "ela não mede pessoas únicas, atendimentos, produção ambulatorial, valores "
        "financeiros, cobertura vacinal, óbitos, eventos adversos ou causalidade."
    )
