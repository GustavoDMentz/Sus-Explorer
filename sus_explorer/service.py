from __future__ import annotations

import unicodedata

import os
import re
import time
from uuid import uuid4

from .llm import OllamaAnalyst
from .rag import (KnowledgeStore, answer_with_context, is_document_only,
                  select_context_hits, needs_document_context)
from .document_catalog import documentary_domain
from .data_provider import DataProviderRouter
from .query_history import record_query, safe_provenance, event, observe_result
from .schemas import DAILY_QUERY_UNSUPPORTED
from .scope import scope_message, unsupported_scope
from .query_errors import classify_query_error
from .deterministic_answer import render as deterministic_answer


_DAILY_INTENT = re.compile(
    r"\b(?:dia\s+\d{1,2}|por\s+dia|dia\s+a\s+dia|"
    r"(?:últimos?|primeiro|segundo|terceiro)\s+dias?|"
    r"todos?\s+os?\s+dias|diári[ao]s?|hoje|ontem|anteontem)\b|"
    r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|"
    r"\b\d{4}-\d{2}-\d{2}\b|"
    r"\b\d{1,2}\s+de\s+"
    r"(?:janeiro|fevereiro|março|marco|abril|maio|junho|julho|agosto|"
    r"setembro|outubro|novembro|dezembro)\b",
    re.IGNORECASE,
)


FIELD_LABELS = {
    "year": "ano",
    "month": "mês",
    "day": "dia",
    "period": "período",
    "uf": "UF",
    "municipality": "município",
    "start_year": "ano inicial",
    "start_month": "mês inicial",
    "end_year": "ano final",
    "end_month": "mês final",
    "temporal_analysis": "ordem da diferença temporal",
}


def humanize_fields(fields: list[str]) -> list[str]:
    return [
        FIELD_LABELS.get(field, field)
        for field in fields
    ]


def _document_section(content: str) -> str | None:
    """Expose a human section label, never the internal chunk identifier."""
    match = re.search(r"^#{1,6}\s+(.+)$", content, re.MULTILINE)
    return match.group(1).strip() if match else None


class SUSExplorer:
    def __init__(self, *, ollama_model=None):
        self.llm = OllamaAnalyst(model=ollama_model)
        self.knowledge = KnowledgeStore(self.llm.client)
        self.executor = DataProviderRouter()
        self.pni = self.executor  # existing internal call sites use this attribute
        self.history_enabled = os.getenv("POSTGRES_HISTORY_ENABLED") == "1"
        self.version_history_enabled = os.getenv("ANALYTICAL_HISTORY_ENABLED") == "1"

    def _record_history(self, query_id, plan, result, status, duration_ms):
        if not getattr(self, "history_enabled", False):
            return "disabled"
        try:
            provenance = safe_provenance(result) if result is not None else {}
            source = (result.provenance.get("source_provenance", result.provenance)
                      if result is not None else {})
            executor = source.get("executor", "unknown") if result is not None else "unknown"
            record_query(query_id=query_id, plan=plan, executor=executor,
                         status=status, duration_ms=duration_ms,
                         provenance=provenance)
            return "saved"
        except Exception as exc:
            event("query_history_unavailable", level="WARNING",
                  error_type=type(exc).__name__)
            return "unavailable"

    def _observe_result(self, plan, result):
        if not getattr(self, 'version_history_enabled', False):
            return {"status": "disabled"}
        try:
            return {"status": "saved", **observe_result(plan=plan, result=result)}
        except Exception as exc:
            event("analytical_history_unavailable", level="WARNING",
                  error_type=type(exc).__name__)
            return {"status": "unavailable"}

    def ask(self, question: str) -> dict:
        request_started = time.perf_counter()
        profiling: dict[str, int | str | bool] = {"trace_id": str(uuid4())}

        def elapsed(name: str, started: float) -> None:
            profiling[name] = int((time.perf_counter() - started) * 1000)

        def finish(payload: dict) -> dict:
            profiling["total_ms"] = int((time.perf_counter() - request_started) * 1000)
            payload["profiling"] = profiling
            return payload
        # Validate before REGEX, Ollama or PostgreSQL access.
        if not isinstance(question, str):
            raise ValueError("Question must be a non-empty string")
        # NFKC folds look-alike characters; control and zero-width characters are
        # dropped so they cannot hide instructions from the user or the logs.
        question = "".join(
            c for c in unicodedata.normalize("NFKC", question)
            if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf")
        )
        if not question.strip():
            raise ValueError("Question must be a non-empty string")
        if len(question.encode("utf-8")) > 4096:
            raise ValueError("Question exceeds the 4096-byte limit")
        unsupported = unsupported_scope(question)
        if unsupported and not is_document_only(question):
            return finish({
                "needs_clarification": True,
                "clarification_question": scope_message(unsupported),
                "missing": [],
                "missing_internal": [],
                "plan": {},
                "planner_source": "scope_guard",
                "result": None,
                "answer": None,
            })
        if is_document_only(question):
            try:
                diagnostics = {"intent": "document", "routing": "document_router"}
                domain = documentary_domain(question)
                search = getattr(self.knowledge, "search_with_diagnostics", None)
                retrieval_started = time.perf_counter()
                if search:
                    try:
                        hits, retrieval_diagnostics = search(question, metadata={"domain": domain})
                    except TypeError:  # compatibility with constrained test/adaptor stores
                        hits, retrieval_diagnostics = search(question)
                    diagnostics.update(retrieval_diagnostics, documentary_domain=domain)
                else:
                    try:
                        hits = self.knowledge.search(question, metadata={"domain": domain})
                    except TypeError:
                        hits = self.knowledge.search(question)
                    diagnostics.update(candidate_count=len(hits), accepted_count=len(hits), documentary_domain=domain)
                elapsed("retrieval_ms", retrieval_started)
                context_hits = select_context_hits(hits, diagnostics)
                diagnostics["context_chunk_count"] = len(context_hits)
                generation_started = time.perf_counter()
                answer = answer_with_context(self.llm.client, question, {}, context_hits, diagnostics,
                                             synthesize=True)
                elapsed("generation_ms", generation_started)
                diagnostics["total_ms"] = int((time.perf_counter() - request_started) * 1000)
            except Exception as exc:
                failure = classify_query_error(exc, stage="retrieval")
                return finish({"needs_clarification": False, "clarification_question": None,
                    "missing": [], "missing_internal": [], "plan": {"operation": "document"},
                    "planner_source": "document_router", "result": None, "answer": None,
                    "failure": failure.model_dump(), "sources": [], "history_status": "disabled",
                    "version_history": {"status": "disabled"}})
            return finish({
                "needs_clarification": False,
                "clarification_question": None,
                "missing": [],
                "missing_internal": [],
                "plan": {"operation": "document"},
                "planner_source": "document_router",
                "result": None,
                "answer": answer,
                "rag_diagnostics": diagnostics,
                "sources": [{
                    "documentId": hit["document_id"],
                    "citationId": f"{hit['original_reference']}#chunk-{hit['chunk_index']}",
                    "title": hit.get("display_title", hit["title"]), "reference": hit.get("reference_url"),
                    "organization": hit.get("organization"),
                    "section": _document_section(hit.get("content", "")),
                    "chunkIndex": hit["chunk_index"], "score": hit["score"],
                } for hit in context_hits],
                "history_status": "disabled",
                "version_history": {"status": "disabled"},
            })
        if _DAILY_INTENT.search(question):
            return finish({
                "needs_clarification": True,
                "clarification_question": DAILY_QUERY_UNSUPPORTED,
                "missing": [],
                "missing_internal": [],
                "plan": {},
                "result": None,
                "answer": None,
            })
        planning_started = time.perf_counter()
        try:
            plan = self.llm.plan(question)
        except Exception as exc:
            elapsed("planning_ms", planning_started)
            failure = classify_query_error(exc, stage="planning")
            return finish({"needs_clarification": False, "clarification_question": None,
                           "missing": [], "missing_internal": [], "plan": {}, "result": None,
                           "answer": None, "sources": [], "failure": failure.model_dump()})
        elapsed("planning_ms", planning_started)
        planner_source = getattr(self.llm, "last_planner_source", None)

        if plan.status == "needs_clarification":
            return finish({
                "needs_clarification": True,
                "clarification_question": (
                    plan.clarification_question
                    or "Preciso de mais informações para fazer a consulta."
                ),
                "missing": humanize_fields(plan.missing),
                "missing_internal": plan.missing,
                "plan": plan.model_dump(),
                "planner_source": planner_source,
                "result": None,
                "answer": None,
            })

        missing = self._missing_fields(plan)

        if missing:
            readable = humanize_fields(missing)

            if missing == ["year"]:
                question_text = "De qual ano?"
            elif missing == ["uf"]:
                question_text = "De qual estado (UF)?"
            else:
                question_text = (
                    "Preciso que você informe: "
                    + ", ".join(readable)
                    + "."
                )

            return finish({
                "needs_clarification": True,
                "clarification_question": question_text,
                "missing": readable,
                "missing_internal": missing,
                "plan": plan.model_dump(),
                "planner_source": planner_source,
                "result": None,
                "answer": None,
            })

        query_id = uuid4()
        started = time.perf_counter()
        result = None
        try:
            sql_started = time.perf_counter()
            result = (self.executor if hasattr(self, "executor") else self.pni).execute(plan)
            elapsed("sql_ms", sql_started)
            version_history = self._observe_result(plan, result)
            rag_started = time.perf_counter()
            knowledge = getattr(self, "knowledge", None)
            document_context_requested = needs_document_context(question, plan.operation)
            diagnostics = {"intent": "hybrid" if document_context_requested else "analytic",
                           "routing": "analytical_planner", "planner_source": planner_source}
            if knowledge is not None and document_context_requested:
                search = getattr(knowledge, "search_with_diagnostics", None)
                if search:
                    try:
                        hits, retrieval_diagnostics = search(question, metadata={"domain": "product"})
                    except TypeError:
                        hits, retrieval_diagnostics = search(question)
                    diagnostics.update(retrieval_diagnostics)
                else:
                    try:
                        hits = knowledge.search(question, metadata={"domain": "product"})
                    except TypeError:
                        hits = knowledge.search(question)
                    diagnostics.update(candidate_count=len(hits), accepted_count=len(hits))
            else:
                hits = []
            retrieval_ms = int((time.perf_counter() - rag_started) * 1000)
            context_hits = select_context_hits(hits, diagnostics if document_context_requested else None)
            if document_context_requested:
                diagnostics["context_chunk_count"] = len(context_hits)
            if document_context_requested:
                from .analytics.temporal_query import temporal_answer_payload
                payload = temporal_answer_payload(plan, result) if plan.operation == "temporal" else result.model_dump()
                generation_started = time.perf_counter()
                try:
                    answer = answer_with_context(self.llm.client, question, payload, context_hits, diagnostics)
                except Exception as exc:
                    answer = deterministic_answer(plan, result)
                    diagnostics["generation_fallback"] = classify_query_error(exc, stage="generation").code
                elapsed("generation_ms", generation_started)
            else:
                generation_started = time.perf_counter()
                # A simple deterministic plan does not need a second model call.
                if planner_source == "regex":
                    answer = deterministic_answer(plan, result)
                    profiling["generation_mode"] = "deterministic"
                else:
                    try:
                        answer = self.llm.answer(question, plan, result)
                        profiling["generation_mode"] = "ollama"
                    except Exception as exc:
                        answer = deterministic_answer(plan, result)
                        profiling["generation_mode"] = "deterministic_fallback"
                        profiling["generation_failure"] = classify_query_error(exc, stage="generation").code
                elapsed("generation_ms", generation_started)
            event("rag_answer_completed", retrieval_ms=retrieval_ms,
                  generation_ms=int((time.perf_counter() - rag_started) * 1000) - retrieval_ms,
                  retrieved_chunks=len(hits), included_chunks=len(context_hits))
            if document_context_requested:
                diagnostics["total_ms"] = int((time.perf_counter() - request_started) * 1000)
        except Exception as exc:
            if "sql_ms" not in profiling:
                elapsed("sql_ms", started)
            self._record_history(query_id, plan, result, "FAILED",
                                 int((time.perf_counter() - started) * 1000))
            failure = classify_query_error(exc, stage="sql" if result is None else "processing")
            event("query_failed", level="WARNING", trace_id=profiling["trace_id"],
                  stage=failure.stage, code=failure.code, error_type=type(exc).__name__)
            acquisition = getattr(exc, "details", None)
            return finish({"needs_clarification": False, "clarification_question": None,
                           "missing": [], "missing_internal": [], "plan": plan.model_dump(),
                           "planner_source": planner_source, "result": None, "answer": None,
                           "sources": [], "query_id": str(query_id),
                           "failure": failure.model_dump(), "history_status": "disabled",
                           "version_history": {"status": "disabled"},
                           **({"acquisition": acquisition} if isinstance(acquisition, dict) else {})})
        history_status = self._record_history(
            query_id, plan, result, "SUCCESS",
            int((time.perf_counter() - started) * 1000),
        )

        return finish({
            "needs_clarification": False,
            "clarification_question": None,
            "missing": [],
            "missing_internal": [],
            "plan": plan.model_dump(),
            "planner_source": planner_source,
            "result": result.model_dump(),
            "answer": answer,
            **({"rag_diagnostics": diagnostics} if document_context_requested else {}),
            "sources": [{"documentId": h["document_id"], "citationId": f"{h['original_reference']}#chunk-{h['chunk_index']}", "title": h.get("display_title", h["title"]),
                         "reference": h.get("reference_url"), "organization": h.get("organization"), "chunkIndex": h["chunk_index"],
                         "score": h["score"]} for h in context_hits],
            "query_id": str(query_id),
            "history_status": history_status,
            "version_history": version_history,
        })

    @staticmethod
    def _missing_fields(plan) -> list[str]:
        missing = []

        if not plan.uf:
            missing.append("uf")

        if plan.operation in {
            "count",
            "group",
            "latency",
        }:
            # Ano é obrigatório.
            #
            # Mês NÃO é obrigatório:
            # year=2024, month=None significa o ano inteiro.
            if plan.year is None:
                missing.append("year")
            if plan.operation == "group" and not plan.group_by:
                missing.append("group_by")

        elif plan.operation in {"timeseries", "temporal"}:
            required = {
                "start_year": plan.start_year,
                "start_month": plan.start_month,
                "end_year": plan.end_year,
                "end_month": plan.end_month,
            }

            for field, value in required.items():
                if value is None:
                    missing.append(field)

            if plan.operation == "temporal" and plan.temporal_analysis is None:
                missing.append("temporal_analysis")

        elif plan.operation is None:
            raise ValueError(
                "O planner não definiu uma operação."
            )

        return list(dict.fromkeys(missing))
