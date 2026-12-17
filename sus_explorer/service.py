from __future__ import annotations

import unicodedata

import os
import re
import time
import traceback
from uuid import uuid4

from .llm import OllamaAnalyst
from .lexicon import MONTH_PATTERN, fold
from .rag import (KnowledgeStore, INSUFFICIENT_CONTEXT, answer_with_context,
                  select_context_hits, needs_document_context)
from .document_catalog import documentary_domain, classify_intent
from .data_provider import DataProviderRouter
from .query_history import record_query, safe_provenance, event, observe_result
from .schemas import DAILY_QUERY_UNSUPPORTED
from .scope import scope_message, unsupported_scope
from .query_errors import classify_query_error
from .deterministic_answer import render as deterministic_answer
from .availability import published_partitions
from .data.persistence.database import connect_reader
from .schemas import QueryPlan
from .conversation import refine_plan


# Operations the filter form can build without a model.
STRUCTURED_OPERATIONS = frozenset({"count", "group", "timeseries"})

_DAILY_INTENT = re.compile(
    r"\b(?:dia\s+\d{1,2}|por\s+dia|dia\s+a\s+dia|"
    r"(?:últimos?|primeiro|segundo|terceiro)\s+dias?|"
    r"todos?\s+os?\s+dias|diári[ao]s?|hoje|ontem|anteontem)\b|"
    r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|"
    r"\b\d{4}-\d{2}-\d{2}\b|"
    r"\b\d{1,2}\s+de\s+" + MONTH_PATTERN + r"\b",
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
    match = re.search(r"(?mi)^\s*(Art\.\s*\d+[A-Za-zº°-]*)\b|^#{1,6}\s+(.+)$", content)
    return next((part.strip() for part in match.groups() if part), None) if match else None


def _presentable_sources(hits: list[dict], diagnostics: dict) -> list[dict]:
    """Only validated, cited retrieval rows become user-facing references."""
    used = set(diagnostics.get("used_citation_ids") or [])
    sources = []
    for hit in hits:
        citation = f"{hit['original_reference']}#chunk-{hit['chunk_index']}"
        if citation not in used:
            continue
        sources.append({"title": hit.get("display_title") or hit["title"],
                        "reference": hit.get("reference_url"),
                        "organization": hit.get("organization"),
                        "section": _document_section(hit.get("content", "")),
                        # The cited text goes with the synthesis so it can be checked.
                        "excerpt": hit.get("content", "")[:700]})
    return sources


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

    def ask(self, question: str, *, context: dict | None = None,
            structured_plan: QueryPlan | None = None) -> dict:
        """Answer a question; with ``structured_plan`` (the filter form) no model is used.

        A structured plan skips classification and planning only: execution,
        disclosure control, history and the answer follow the same path.
        """
        request_started = time.perf_counter()
        profiling: dict[str, int | str | bool] = {"trace_id": str(uuid4())}
        intent = None

        def elapsed(name: str, started: float) -> None:
            profiling[name] = int((time.perf_counter() - started) * 1000)

        def finish(payload: dict) -> dict:
            profiling["total_ms"] = int((time.perf_counter() - request_started) * 1000)
            payload["profiling"] = profiling
            payload.setdefault("intent", intent)
            rag = payload.get("rag_diagnostics") or {}
            event("query_completed", trace_id=profiling["trace_id"], intent=intent,
                  classification_ms=profiling.get("classification_ms"),
                  embedding_ms=rag.get("embedding_ms"),
                  database_connect_ms=rag.get("database_connect_ms"),
                  vector_query_ms=rag.get("vector_query_ms"),
                  retrieval_ms=profiling.get("retrieval_ms"),
                  context_ms=profiling.get("context_ms"),
                  context_chars=rag.get("context_chars"),
                  inference_ms=rag.get("inference_ms"),
                  ollama=rag.get("ollama"), total_ms=profiling["total_ms"],
                  fallback_reason=rag.get("fallback_reason"),
                  error_type=rag.get("error_type"),
                  failure_code=(payload.get("failure") or {}).get("code"))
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
        if structured_plan is not None:
            structured_plan = QueryPlan.model_validate(structured_plan.model_dump())
            if structured_plan.operation not in STRUCTURED_OPERATIONS:
                raise ValueError("Operação não disponível na consulta por filtros")
        followup_plan = None if structured_plan is not None else refine_plan(question, context)
        classification_started = time.perf_counter()
        try:
            if structured_plan is not None:
                intent, intent_source = "analytic", "structured_form"
            else:
                intent, intent_source = ((context["intent"], "conversation_refinement") if followup_plan
                                         else classify_intent(question, getattr(self.llm, "client", None)))
            elapsed("classification_ms", classification_started)
            event("question_routed", trace_id=profiling["trace_id"], intent=intent,
                  strategy=intent_source)
        except Exception as exc:
            elapsed("classification_ms", classification_started)
            event("query_stage_failed", level="ERROR", trace_id=profiling["trace_id"],
                  stage="classification", error_type=type(exc).__name__,
                  error_detail=str(exc), traceback=traceback.format_exc())
            failure = classify_query_error(exc, stage="classification")
            return finish({"needs_clarification": False, "clarification_question": None,
                           "missing": [], "missing_internal": [], "plan": {}, "result": None,
                           "answer": None, "sources": [], "failure": failure.model_dump()})
        unsupported = None if structured_plan is not None else unsupported_scope(question)
        if unsupported and intent != "document":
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
        if intent == "document":
            stage = "retrieval"
            try:
                diagnostics = {"intent": "document", "routing": "document_router",
                               "trace_id": profiling["trace_id"]}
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
                stage = "context"
                context_started = time.perf_counter()
                context_hits = select_context_hits(hits, diagnostics)
                elapsed("context_ms", context_started)
                diagnostics["context_chunk_count"] = len(context_hits)
                event("rag_retrieved", trace_id=profiling["trace_id"], intent="document",
                      retrieved_chunks=len(hits), included_chunks=len(context_hits),
                      index_available=diagnostics.get("index_available"))
                generation_started = time.perf_counter()
                stage = "inference"
                answer = answer_with_context(self.llm.client, question, context_hits, diagnostics)
                elapsed("generation_ms", generation_started)
                diagnostics["total_ms"] = int((time.perf_counter() - request_started) * 1000)
            except Exception as exc:
                event("query_stage_failed", level="ERROR", trace_id=profiling["trace_id"],
                      stage=stage, error_type=type(exc).__name__,
                      error_detail=str(exc), traceback=traceback.format_exc())
                failure = classify_query_error(exc, stage=stage)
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
                "sources": _presentable_sources(context_hits, diagnostics),
                "history_status": "disabled",
                "version_history": {"status": "disabled"},
            })
        if structured_plan is None and _DAILY_INTENT.search(question):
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
            plan = structured_plan or followup_plan or self.llm.plan(question)
        except Exception as exc:
            elapsed("planning_ms", planning_started)
            failure = classify_query_error(exc, stage="planning")
            return finish({"needs_clarification": False, "clarification_question": None,
                           "missing": [], "missing_internal": [], "plan": {}, "result": None,
                           "answer": None, "sources": [], "failure": failure.model_dump()})
        elapsed("planning_ms", planning_started)
        planner_source = ("structured_form" if structured_plan is not None
                          else "conversation_refinement" if followup_plan
                          else getattr(self.llm, "last_planner_source", None))
        try:
            assumed_period = None
            if structured_plan is None:
                # These read the question text; a form already states every field.
                plan = self._date_basis(question, plan, followup_plan is not None)
                plan = self._context_year(question, plan, context)
                plan, assumed_period = self._single_available_period(question, plan)
            plan = self._optional_geography(plan)
        except Exception as exc:
            failure = classify_query_error(exc, stage="availability")
            return finish({"needs_clarification": False, "clarification_question": None,
                           "missing": [], "missing_internal": [], "plan": plan.model_dump(),
                           "planner_source": planner_source, "result": None, "answer": None,
                           "sources": [], "failure": failure.model_dump()})
        if assumed_period:
            profiling["assumed_period"] = f"{assumed_period[0]}-{assumed_period[1]:02d}"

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
            document_context_requested = intent == "hybrid"
            diagnostics = {"intent": "hybrid" if document_context_requested else "analytic",
                           "routing": "analytical_planner", "planner_source": planner_source}
            document_question = (context.get("question") or question) if followup_plan and context else question
            if knowledge is not None and document_context_requested:
                search = getattr(knowledge, "search_with_diagnostics", None)
                if search:
                    try:
                        hits, retrieval_diagnostics = search(document_question, metadata={"domain": documentary_domain(document_question)})
                    except TypeError:
                        hits, retrieval_diagnostics = search(document_question)
                    diagnostics.update(retrieval_diagnostics)
                else:
                    try:
                        hits = knowledge.search(document_question, metadata={"domain": documentary_domain(document_question)})
                    except TypeError:
                        hits = knowledge.search(document_question)
                    diagnostics.update(candidate_count=len(hits), accepted_count=len(hits))
            else:
                hits = []
            retrieval_ms = int((time.perf_counter() - rag_started) * 1000)
            context_hits = select_context_hits(hits, diagnostics if document_context_requested else None)
            if document_context_requested:
                diagnostics["context_chunk_count"] = len(context_hits)
            # Calculated figures are always rendered by code; the model never writes them.
            generation_started = time.perf_counter()
            answer = deterministic_answer(plan, result)
            profiling["generation_mode"] = "deterministic"
            if document_context_requested:
                try:
                    documentary = answer_with_context(self.llm.client, document_question, context_hits,
                                                      diagnostics)
                except Exception as exc:
                    documentary = INSUFFICIENT_CONTEXT
                    diagnostics["generation_fallback"] = classify_query_error(exc, stage="generation").code
                if documentary != INSUFFICIENT_CONTEXT:
                    answer += "\n\n" + documentary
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
            return finish({"needs_clarification": False, "clarification_question": None,
                           "missing": [], "missing_internal": [], "plan": plan.model_dump(),
                           "planner_source": planner_source, "result": None, "answer": None,
                           "sources": [], "query_id": str(query_id),
                           "failure": failure.model_dump(), "history_status": "disabled",
                           "version_history": {"status": "disabled"}})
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
            "sources": _presentable_sources(context_hits, diagnostics) if document_context_requested else [],
            "query_id": str(query_id),
            "history_status": history_status,
            "version_history": version_history,
        })

    @staticmethod
    def _context_year(question: str, plan: QueryPlan, context: dict | None) -> QueryPlan:
        previous = (context or {}).get("plan") or {}
        if (plan.operation not in {"count", "group"} or plan.year is not None
                or plan.month is None or not isinstance(previous.get("year"), int)
                or re.search(r"\b(?:19|20)\d{2}\b", question)):
            return plan
        payload = plan.model_dump()
        payload["year"] = previous["year"]
        payload["missing"] = [name for name in payload["missing"] if name not in {"year", "period"}]
        if payload["status"] == "needs_clarification" and not payload["missing"]:
            payload.update(status="ready", clarification_question=None)
        return QueryPlan.model_validate(payload)

    @staticmethod
    def _date_basis(question: str, plan: QueryPlan, refinement: bool) -> QueryPlan:
        normalized = fold(question)
        if re.search(r"\b(?:competencia|publicad[oa]s?|publicacao)\b", normalized):
            basis = "competence"
        elif re.search(r"\b(?:aplicad[ao]s?|aplicacao|data de vacinacao)\b", normalized):
            basis = "application"
        elif refinement:
            return plan
        else:
            return plan
        return plan.model_copy(update={"date_basis": basis})

    @staticmethod
    def _optional_geography(plan: QueryPlan) -> QueryPlan:
        if plan.operation not in {"count", "group", "timeseries", "latency"}:
            return plan
        optional = set()
        if not (plan.uf or plan.municipality_name or plan.municipality_code):
            optional.add("uf")
        if not any(field in optional for field in plan.missing):
            return plan
        payload = plan.model_dump()
        payload["missing"] = [field for field in plan.missing if field not in optional]
        if plan.status == "needs_clarification":
            if not payload["missing"]:
                payload.update(status="ready", clarification_question=None)
            elif payload["missing"] == ["year"]:
                payload["clarification_question"] = "De qual ano?"
        return QueryPlan.model_validate(payload)

    @staticmethod
    def _single_available_period(question: str, plan) -> tuple[QueryPlan, tuple[int, int] | None]:
        """Use the sole published month only when the question leaves its year open."""
        if (plan.operation not in {"count", "group"} or plan.year is not None
                or re.search(r"\b(?:19|20)\d{2}\b", question)
                or plan.municipality_name and not plan.uf):
            return plan, None
        publications = published_partitions(connect_db=connect_reader)
        periods = {(item["year"], item["month"]) for item in publications.values()}
        if plan.month is not None:
            years = {year for year, month in periods if month == plan.month}
            if not years and plan.date_basis == "application":
                years = {year for year, _ in periods}
            if len(years) != 1:
                return plan, None
            year, month = next(iter(years)), plan.month
        elif len(periods) == 1:
            year, month = next(iter(periods))
        else:
            return plan, None
        payload = plan.model_dump()
        payload.update(year=year, month=month)
        payload["missing"] = [name for name in payload["missing"]
                              if name not in {"year", "month", "period"}
                              and not (name == "uf" and not plan.municipality_name)]
        if plan.status == "needs_clarification" and not payload["missing"]:
            payload.update(status="ready", clarification_question=None)
        return QueryPlan.model_validate(payload), (year, month)

    @staticmethod
    def _missing_fields(plan) -> list[str]:
        missing = []

        if not plan.uf and (plan.municipality_name or plan.municipality_code or plan.operation == "temporal"):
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
            if plan.year is None and not plan.has_interval():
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
