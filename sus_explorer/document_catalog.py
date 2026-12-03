"""Classification policy for curated documentary sources."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

PRODUCT_DOCUMENTS = {
    "architecture.md": {"domain": "product", "display_title": "Arquitetura do SUS Explorer", "organization": "SUS Explorer"},
    "data-sources.md": {"domain": "product", "display_title": "Fontes de dados do SUS Explorer", "organization": "SUS Explorer"},
    "analytics.md": {"domain": "product", "display_title": "Métodos de análise do SUS Explorer", "organization": "SUS Explorer"},
    "demas-api.md": {"domain": "product", "display_title": "Consulta à fonte oficial de dados", "organization": "SUS Explorer"},
    "acquisition-jobs.md": {"domain": "product", "display_title": "Disponibilidade dos dados", "organization": "SUS Explorer"},
}
OFFICIAL_DOCUMENTS = {
    "constituicao-saude.md": {"domain": "public_health", "display_title": "Constituição Federal de 1988 — arts. 196 a 200", "organization": "Presidência da República", "reference_url": "https://www.planalto.gov.br/ccivil_03/constituicao/constituicao.htm", "document_type": "Constituição", "original_file": "constituicao-1988.html"},
    "lei-8080-1990.md": {"domain": "public_health", "display_title": "Lei nº 8.080, de 19 de setembro de 1990", "organization": "Presidência da República", "reference_url": "https://www.planalto.gov.br/ccivil_03/leis/l8080.htm", "document_type": "Lei", "original_file": "lei-8080-1990.html"},
    "lei-8142-1990.md": {"domain": "public_health", "display_title": "Lei nº 8.142, de 28 de dezembro de 1990", "organization": "Presidência da República", "reference_url": "https://www.planalto.gov.br/ccivil_03/leis/l8142.htm", "document_type": "Lei", "original_file": "lei-8142-1990.html"},
}


def _original_verification(path: Path, profile: dict) -> dict:
    """Return an auditable status; absence of a verified local original is ineligible."""
    if profile.get("domain") != "public_health":
        return {}
    root = path.resolve().parent / "originals"
    try:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        entry = next(item for item in manifest if item.get("file") == profile["original_file"])
        original = root / entry["file"]
        digest = hashlib.sha256(original.read_bytes()).hexdigest()
        if digest == entry.get("sha256") and entry.get("url") == profile["reference_url"]:
            return {"verification_status": "verified_original", "original_sha256": digest,
                    "original_retrieved_at_utc": entry.get("retrieved_at_utc")}
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        pass
    return {"verification_status": "pending_original"}


def profile_for(path: Path, metadata: dict | None = None) -> dict:
    """Unclassified files never become public-health evidence by default."""
    profile = dict(OFFICIAL_DOCUMENTS.get(path.name, PRODUCT_DOCUMENTS.get(path.name, {"domain": "unclassified"})))
    profile.update(_original_verification(path, profile))
    profile.update(metadata or {})
    return profile


def documentary_domain(question: str) -> str:
    text = question.casefold()
    if any(term in text for term in ("lei ", "leis ", "legisla", "constitui", "sistema único de saúde", "sistema unico de saude", "o que é o sus", "o que e o sus", "sus funciona")):
        return "public_health"
    return "product"
