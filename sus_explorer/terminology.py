
from __future__ import annotations

import json
import os
import hashlib
from datetime import datetime, timezone
import unicodedata
from pathlib import Path

import requests


MS_VALUESET_URL = (
    "https://terminologia.saude.gov.br/fhir/"
    "ValueSet-BRImunobiologico.json"
)
MS_SYSTEM = (
    "https://terminologia.saude.gov.br/fhir/"
    "CodeSystem/BRImunobiologico"
)

GO_CODESYSTEM_URL = (
    "https://fhir.saude.go.gov.br/r4/reds-go/"
    "CodeSystem-BRImunobiologico.json"
)

# Versioned snapshot: the application never downloads terminology while running.
SNAPSHOT_FILE = Path(__file__).with_name("terminology_snapshot.json")
SNAPSHOT_FORMAT = 1
MIN_CONCEPTS = 50


class TerminologyIntegrityError(RuntimeError):
    """The snapshot is missing, altered or structurally invalid."""


def _canonical(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def validate_payload(payload: dict) -> None:
    concepts = payload.get("concepts") if isinstance(payload, dict) else None
    if not isinstance(concepts, dict) or len(concepts) < MIN_CONCEPTS:
        raise TerminologyIntegrityError("Terminologia sem conceitos suficientes")
    for code, concept in concepts.items():
        if (not isinstance(code, str) or not code.isdigit() or len(code) > 8 or not isinstance(concept, dict)
                or concept.get("code") != code or not isinstance(concept.get("official_display"), (str, type(None)))):
            raise TerminologyIntegrityError("Conceito de terminologia inválido")


def _norm(text: str | None) -> str | None:
    """Normalização só para comparar displays, não para exibir."""
    if text is None:
        return None
    value = unicodedata.normalize("NFKC", str(text))
    return " ".join(value.strip().casefold().split())


MAX_RESPONSE_BYTES = 20_000_000


def _request_json(url: str) -> dict:
    r = requests.get(
        url,
        timeout=30,
        headers={"Accept": "application/fhir+json, application/json"},
        stream=True,
    )
    r.raise_for_status()
    body = r.raw.read(MAX_RESPONSE_BYTES + 1, decode_content=True)
    r.close()
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Resposta de terminologia excedeu o limite")
    return json.loads(body)


def _flatten_go_concepts(items: list[dict]) -> list[dict]:
    """FHIR CodeSystem pode ter conceitos aninhados."""
    out = []
    for item in items:
        out.append(item)
        children = item.get("concept", [])
        if children:
            out.extend(_flatten_go_concepts(children))
    return out


class ImmunobiologicalTerminology:
    """
    Merge com proveniência explícita:

    - Ministério da Saúde:
        autoridade para code + official_display.
    - SES-GO:
        fornece definition quando o mesmo code/display é compatível.
    - Em conflito:
        definition = None e conflict = True.
    """

    def __init__(self, snapshot_file: Path = SNAPSHOT_FILE):
        self.snapshot_file = snapshot_file
        self._payload: dict | None = None

    def _load_ms(self) -> tuple[dict, dict[str, dict]]:
        resource = _request_json(MS_VALUESET_URL)

        concepts: dict[str, dict] = {}

        # A expansão do ValueSet nacional é a fonte preferida.
        for item in resource.get("expansion", {}).get("contains", []):
            if item.get("system") == MS_SYSTEM and item.get("code"):
                concepts[str(item["code"])] = {
                    "code": str(item["code"]),
                    "display": item.get("display"),
                }

        # Fallback caso a expansão futura venha ausente.
        if not concepts:
            for include in resource.get("compose", {}).get("include", []):
                if include.get("system") != MS_SYSTEM:
                    continue
                for item in include.get("concept", []):
                    if item.get("code"):
                        concepts[str(item["code"])] = {
                            "code": str(item["code"]),
                            "display": item.get("display"),
                        }

        meta = {
            "url": resource.get("url"),
            "version": resource.get("version"),
            "status": resource.get("status"),
            "concept_count": len(concepts),
        }
        return meta, concepts

    def _load_go(self) -> tuple[dict, dict[str, dict]]:
        resource = _request_json(GO_CODESYSTEM_URL)

        concepts: dict[str, dict] = {}
        for item in _flatten_go_concepts(resource.get("concept", [])):
            if not item.get("code"):
                continue

            code = str(item["code"])
            concepts[code] = {
                "code": code,
                "display": item.get("display"),
                "definition": item.get("definition"),
            }

        meta = {
            "url": resource.get("url"),
            "version": resource.get("version"),
            "status": resource.get("status"),
            "concept_count": len(concepts),
        }
        return meta, concepts

    def _download_and_merge(self) -> dict:
        ms_meta, ms = self._load_ms()
        go_meta, go = self._load_go()

        merged: dict[str, dict] = {}
        conflicts = 0
        enriched = 0

        # MS define o universo canônico.
        for code, ms_item in ms.items():
            ms_display = ms_item.get("display")
            go_item = go.get(code)

            definition = None
            definition_source = None
            conflict = False
            conflict_detail = None

            if go_item:
                go_display = go_item.get("display")
                go_definition = go_item.get("definition")

                # Aceita a definição de GO apenas se o display oficial
                # do mesmo código for compatível.
                displays_match = (
                    _norm(ms_display) == _norm(go_display)
                    if ms_display is not None and go_display is not None
                    else False
                )

                if displays_match:
                    definition = go_definition
                    if definition:
                        enriched += 1
                        definition_source = (
                            "SES-GO / BRImunobiologico"
                        )
                else:
                    conflict = True
                    conflicts += 1
                    conflict_detail = {
                        "ms_display": ms_display,
                        "go_display": go_display,
                    }

            merged[code] = {
                "code": code,
                "official_display": ms_display,
                "definition": definition,
                "definition_source": definition_source,
                "conflict": conflict,
                "conflict_detail": conflict_detail,
            }

        payload = {
            "source": "MS + SES-GO",
            "ms": {
                "role": "canonical_code_display",
                **ms_meta,
                "endpoint": MS_VALUESET_URL,
                "canonical_system": MS_SYSTEM,
            },
            "ses_go": {
                "role": "definition_enrichment",
                **go_meta,
                "endpoint": GO_CODESYSTEM_URL,
            },
            "merged_concept_count": len(merged),
            "definitions_enriched": enriched,
            "conflicts": conflicts,
            "concepts": merged,
        }

        return payload

    def load(self) -> dict:
        """The verified snapshot. Fails closed: an altered file is never used."""
        if self._payload is None:
            try:
                document = json.loads(self.snapshot_file.read_text(encoding="utf-8"))
                manifest, payload = document["manifest"], document["payload"]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise TerminologyIntegrityError("Snapshot de terminologia ausente ou ilegível") from exc
            if (manifest.get("format") != SNAPSHOT_FORMAT
                    or hashlib.sha256(_canonical(payload)).hexdigest() != manifest.get("sha256")):
                raise TerminologyIntegrityError("Snapshot de terminologia diverge do seu SHA-256")
            validate_payload(payload)
            self._payload = payload
        return self._payload

    def refresh(self, *, allow_shrink: bool = False) -> dict:
        """Explicit update: download, validate and atomically replace the snapshot.

        Any failure leaves the previous snapshot untouched. Review the diff before
        committing the new file: that review is what publishes it.
        """
        payload = self._download_and_merge()
        validate_payload(payload)
        try:
            previous = len(self.load()["concepts"])
        except TerminologyIntegrityError:
            previous = 0
        if not allow_shrink and len(payload["concepts"]) < 0.8 * previous:
            raise TerminologyIntegrityError(
                f"Nova terminologia tem {len(payload['concepts'])} conceitos, antes {previous}; "
                "use --allow-shrink após revisar")
        manifest = {"format": SNAPSHOT_FORMAT, "sha256": hashlib.sha256(_canonical(payload)).hexdigest(),
                    "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "sources": [{"role": "canonical_code_display", "url": MS_VALUESET_URL,
                                 "version": payload["ms"].get("version")},
                                {"role": "definition_enrichment", "url": GO_CODESYSTEM_URL,
                                 "version": payload["ses_go"].get("version")}],
                    "concept_count": len(payload["concepts"])}
        temporary = self.snapshot_file.with_name(self.snapshot_file.name + f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps({"manifest": manifest, "payload": payload},
                                        ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, self.snapshot_file)
        self._payload = None
        return manifest

    def lookup(self, code: str | None) -> dict | None:
        if code is None:
            return None
        return self.load()["concepts"].get(str(code))

    def resolve_text(self, text: str) -> list[str]:
        """Resolve public codes using canonical labels and non-conflicting definitions.

        No guessed codes or acronym expansion. Short queries match labels exactly
        to avoid incidental substrings in full definitions.
        """
        def normalize(value):
            value = unicodedata.normalize("NFKD", str(value or ""))
            return " ".join("".join(c for c in value if not unicodedata.combining(c)).casefold().split())
        term = normalize(text)
        if not term:
            return []
        codes = []
        for code, concept in self.load()["concepts"].items():
            label = normalize(concept.get("official_display"))
            definition = normalize(concept.get("definition")) if not concept.get("conflict") else ""
            if label == term or (len(term) >= 4 and (term in label or term in definition)):
                codes.append(str(code))
        return sorted(set(codes))

    def metadata(self) -> dict:
        p = self.load()
        return {
            "source": p["source"],
            "merged_concept_count": p["merged_concept_count"],
            "definitions_enriched": p["definitions_enriched"],
            "conflicts": p["conflicts"],
            "ms": p["ms"],
            "ses_go": p["ses_go"],
        }


terminology = ImmunobiologicalTerminology()
