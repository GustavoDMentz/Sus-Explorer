"""Route documentary questions to their knowledge domain."""
from __future__ import annotations

import json
import re

from .rag import is_document_only, needs_document_context


_AGGREGATE_REQUEST = re.compile(
    r"\b(?:quantas?|quantos?|total|número de|numero de|maior número|maior numero|"
    r"menor número|menor numero|variação|variacao|evolução|evolucao)\b",
    re.IGNORECASE,
)


def classify_intent(question: str, client) -> tuple[str, str]:
    """Use clear intent grammar first, then the local model for ambiguous wording."""
    if is_document_only(question):
        return "document", "document_grammar"
    if _AGGREGATE_REQUEST.search(question):
        return ("hybrid" if needs_document_context(question, "count") else "analytic"), "aggregate_grammar"
    if client is None:
        return "analytic", "planner_without_classifier"
    schema = {"type": "object", "properties": {"intent": {
        "type": "string", "enum": ["document", "analytic", "hybrid"]}},
        "required": ["intent"], "additionalProperties": False}
    raw = client.chat([
        {"role": "system", "content": (
            "Classifique a intenção integral da pergunta sobre SUS. document: pede fatos históricos, "
            "conceitos, instituições ou normas, sem contagem de registros. analytic: pede cálculo "
            "sobre registros de vacinação. hybrid: precisa de ambos. Uma data histórica de criação "
            "é documental. Retorne apenas JSON.")},
        {"role": "user", "content": question}],
        format=schema, temperature=0, max_tokens=64)
    try:
        intent = json.loads(raw)["intent"]
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("Classificação de intenção inválida") from exc
    if intent not in {"document", "analytic", "hybrid"}:
        raise ValueError("Classificação de intenção inválida")
    return intent, "semantic_classifier"


def documentary_domain(question: str) -> str:
    text = question.casefold()
    if "explorer" in text or "aplicação" in text or "aplicacao" in text:
        return "product"
    if any(term in text for term in ("sus", "pni", "programa nacional de imuniza", "lei ", "leis ",
                                      "legisla", "constitui", "vigilância epidemiológica",
                                      "vigilancia epidemiologica", "universalidade", "equidade")):
        return "public_health"
    return "public_health"
