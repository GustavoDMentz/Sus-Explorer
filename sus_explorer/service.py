from __future__ import annotations

import unicodedata

import os
import re
import time
import traceback
from typing import TypedDict
from uuid import uuid4

from .llm import OllamaAnalyst
from .lexicon import MONTH_PATTERN, fold
from .rag import (KnowledgeStore, INSUFFICIENT_CONTEXT, answer_with_context,
                  select_context_hits)
from .document_catalog import documentary_domain, classify_intent
from .duckdb_executor import DuckDBQueryExecutor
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


class AskResponse(TypedDict, total=False):
    """What ``SUSExplorer.ask`` returns to the interface: one declared contract (SW-08)."""
    needs_clarification: bool
    clarification_question: str | None
    missing: list[str]
    missing_internal: list[str]
    plan: dict
    planner_source: str | None
    result: dict | None
    answer: str | None
    sources: list[dict]
    failure: dict
    rag_diagnostics: dict
    query_id: str
    history_status: str
    version_history: dict
    intent: str | None
    profiling: dict


def _response(**fields) -> AskResponse:
    """Fields every response carries (nothing to clarify, nothing calculated), then the specifics."""
    payload: AskResponse = {"needs_clarification": False, "clarification_question": None, "missing": [],
                            "missing_internal": [], "plan": {}, "result": None, "answer": None}
    payload.update(fields)
    return payload


class _Trace:
    """Timings of one request and the single place where a response is closed and logged."""

    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.profiling: dict[str, int | str | bool] = {"trace_id": str(uuid4())}
        self.intent: str | None = None

    @property
    def trace_id(self) -> str:
        return str(self.profiling["trace_id"])

    def elapsed(self, name: str, started: float) -> None:
        self.profiling[name] = int((time.perf_counter() - started) * 1000)

    def total_ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)

    def stage_failed(self, stage: str, exc: Exception) -> None:
        event("query_stage_failed", level="ERROR", trace_id=self.trace_id, stage=stage,
              error_type=type(exc).__name__, error_detail=str(exc), traceback=traceback.format_exc())

    def finish(self, payload: AskResponse) -> AskResponse:
        self.profiling["total_ms"] = self.total_ms()
        payload["profiling"] = self.profiling
        payload.setdefault("intent", self.intent)
        rag = payload.get("rag_diagnostics") or {}
        event("query_completed", trace_id=self.trace_id, intent=self.intent,
              classification_ms=self.profiling.get("classification_ms"),
              embedding_ms=rag.get("embedding_ms"),
              database_connect_ms=rag.get("database_connect_ms"),
              vector_query_ms=rag.get("vector_query_ms"),
              retrieval_ms=self.profiling.get("retrieval_ms"),
              context_ms=self.profiling.get("context_ms"),
              context_chars=rag.get("context_chars"),
              inference_ms=rag.get("inference_ms"),
              ollama=rag.get("ollama"), total_ms=self.profiling["total_ms"],
              fallback_reason=rag.get("fallback_reason"),
              error_type=rag.get("error_type"),
              failure_code=(payload.get("failure") or {}).get("code"))
        return payload


def _clean_question(question) -> str:
    """Validate before any regex, model or database access."""
    if not isinstance(question, str):
        raise ValueError("Question must be a non-empty string")
    # NFKC folds look-alike characters; control and zero-width characters are
    # dropped so they cannot hide instructions from the user or the logs.
    question = "".join(c for c in unicodedata.normalize("NFKC", question)
                       if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf"))
    if not question.strip():
        raise ValueError("Question must be a non-empty string")
    if len(question.encode("utf-8")) > 4096:
        raise ValueError("Question exceeds the 4096-byte limit")
    return question


def _checked_structured_plan(plan: QueryPlan | None) -> QueryPlan | None:
    if plan is None:
        return None
    plan = QueryPlan.model_validate(plan.model_dump())
    if plan.operation not in STRUCTURED_OPERATIONS:
        raise ValueError("Operação não disponível na consulta por filtros")
    return plan


class SUSExplorer:
    def __init__(self, *, ollama_model=None):
        self.llm = OllamaAnalyst(model=ollama_model)
        self.knowledge = KnowledgeStore(self.llm.client)
        self.executor = DuckDBQueryExecutor()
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
            structured_plan: QueryPlan | None = None) -> AskResponse:
        """Answer a question; with ``structured_plan`` (the filter form) no model is used.

        A structured plan skips classification and planning only: execution,
        disclosure control, history and the answer follow the same path.
        """
        trace = _Trace()
        question = _clean_question(question)
        structured_plan = _checked_structured_plan(structured_plan)
        followup_plan = None if structured_plan is not None else refine_plan(question, context)
        stopped = self._route(question, context, structured_plan, followup_plan, trace)
        if stopped is not None:
            return stopped
        if trace.intent == "document":
            return self._answer_document(question, trace)
        if structured_plan is None and _DAILY_INTENT.search(question):
            return trace.finish(_response(needs_clarification=True,
                                          clarification_question=DAILY_QUERY_UNSUPPORTED))
        planned = self._plan(question, context, structured_plan, followup_plan, trace)
        if isinstance(planned, dict):
            return planned
        plan, planner_source = planned
        return self._answer_analytic(question, context, plan, planner_source, followup_plan, trace)

    def _route(self, question, context, structured_plan, followup_plan, trace) -> AskResponse | None:
        """Classify the intent; a finished response when classification fails or the scope is unsupported."""
        classification_started = time.perf_counter()
        try:
            if structured_plan is not None:
                trace.intent, intent_source = "analytic", "structured_form"
            else:
                trace.intent, intent_source = (
                    (context["intent"], "conversation_refinement") if followup_plan
                    else classify_intent(question, getattr(self.llm, "client", None)))
            trace.elapsed("classification_ms", classification_started)
            event("question_routed", trace_id=trace.trace_id, intent=trace.intent, strategy=intent_source)
        except Exception as exc:
            trace.elapsed("classification_ms", classification_started)
            trace.stage_failed("classification", exc)
            failure = classify_query_error(exc, stage="classification")
            return trace.finish(_response(sources=[], failure=failure.model_dump()))
        unsupported = None if structured_plan is not None else unsupported_scope(question)
        if unsupported and trace.intent != "document":
            return trace.finish(_response(needs_clarification=True,
                                          clarification_question=scope_message(unsupported),
                                          planner_source="scope_guard"))
        return None

    def _answer_document(self, question: str, trace: _Trace) -> AskResponse:
        """Documentary question: literal citations chosen from the retrieved passages."""
        stage = "retrieval"
        try:
            diagnostics = {"intent": "document", "routing": "document_router", "trace_id": trace.trace_id}
            domain = documentary_domain(question)
            retrieval_started = time.perf_counter()
            hits = self._search(self.knowledge, question, domain, diagnostics)
            diagnostics["documentary_domain"] = domain
            trace.elapsed("retrieval_ms", retrieval_started)
            stage = "context"
            context_started = time.perf_counter()
            context_hits = select_context_hits(hits, diagnostics)
            trace.elapsed("context_ms", context_started)
            diagnostics["context_chunk_count"] = len(context_hits)
            event("rag_retrieved", trace_id=trace.trace_id, intent="document",
                  retrieved_chunks=len(hits), included_chunks=len(context_hits),
                  index_available=diagnostics.get("index_available"))
            generation_started = time.perf_counter()
            stage = "inference"
            answer = answer_with_context(self.llm.client, question, context_hits, diagnostics)
            trace.elapsed("generation_ms", generation_started)
            diagnostics["total_ms"] = trace.total_ms()
        except Exception as exc:
            trace.stage_failed(stage, exc)
            failure = classify_query_error(exc, stage=stage)
            return trace.finish(_response(plan={"operation": "document"}, planner_source="document_router",
                                          failure=failure.model_dump(), sources=[], history_status="disabled",
                                          version_history={"status": "disabled"}))
        return trace.finish(_response(plan={"operation": "document"}, planner_source="document_router",
                                      answer=answer, rag_diagnostics=diagnostics,
                                      sources=_presentable_sources(context_hits, diagnostics),
                                      history_status="disabled", version_history={"status": "disabled"}))

    @staticmethod
    def _search(knowledge, question: str, domain: str, diagnostics: dict) -> list[dict]:
        """Retrieve passages, recording the retrieval diagnostics."""
        search = getattr(knowledge, "search_with_diagnostics", None)
        if search:
            try:
                hits, retrieval_diagnostics = search(question, metadata={"domain": domain})
            except TypeError:  # compatibility with constrained test/adaptor stores
                hits, retrieval_diagnostics = search(question)
            diagnostics.update(retrieval_diagnostics)
            return hits
        try:
            hits = knowledge.search(question, metadata={"domain": domain})
        except TypeError:
            hits = knowledge.search(question)
        diagnostics.update(candidate_count=len(hits), accepted_count=len(hits))
        return hits

    def _plan(self, question, context, structured_plan, followup_plan,
              trace) -> tuple[QueryPlan, str | None] | AskResponse:
        """An executable plan and its source, or a finished response (failure or clarification)."""
        planning_started = time.perf_counter()
        try:
            plan = structured_plan or followup_plan or self.llm.plan(question)
        except Exception as exc:
            trace.elapsed("planning_ms", planning_started)
            failure = classify_query_error(exc, stage="planning")
            return trace.finish(_response(sources=[], failure=failure.model_dump()))
        trace.elapsed("planning_ms", planning_started)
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
            return trace.finish(_response(plan=plan.model_dump(), planner_source=planner_source,
                                          sources=[], failure=failure.model_dump()))
        if assumed_period:
            trace.profiling["assumed_period"] = f"{assumed_period[0]}-{assumed_period[1]:02d}"
        if plan.status == "needs_clarification":
            return trace.finish(_response(
                needs_clarification=True,
                clarification_question=(plan.clarification_question
                                        or "Preciso de mais informações para fazer a consulta."),
                missing=humanize_fields(plan.missing), missing_internal=plan.missing,
                plan=plan.model_dump(), planner_source=planner_source))
        missing = self._missing_fields(plan)
        if missing:
            readable = humanize_fields(missing)
            question_text = ("De qual ano?" if missing == ["year"]
                             else "De qual estado (UF)?" if missing == ["uf"]
                             else "Preciso que você informe: " + ", ".join(readable) + ".")
            return trace.finish(_response(needs_clarification=True, clarification_question=question_text,
                                          missing=readable, missing_internal=missing,
                                          plan=plan.model_dump(), planner_source=planner_source))
        return plan, planner_source

    def _answer_analytic(self, question, context, plan, planner_source, followup_plan,
                         trace) -> AskResponse:
        """Execute the plan; figures are rendered by code, documents only cited (hybrid intent)."""
        query_id = uuid4()
        started = time.perf_counter()
        result = None
        try:
            sql_started = time.perf_counter()
            result = (self.executor if hasattr(self, "executor") else self.pni).execute(plan)
            trace.elapsed("sql_ms", sql_started)
            version_history = self._observe_result(plan, result)
            rag_started = time.perf_counter()
            knowledge = getattr(self, "knowledge", None)
            document_context_requested = trace.intent == "hybrid"
            diagnostics = {"intent": "hybrid" if document_context_requested else "analytic",
                           "routing": "analytical_planner", "planner_source": planner_source}
            document_question = (context.get("question") or question) if followup_plan and context else question
            hits = (self._search(knowledge, document_question, documentary_domain(document_question), diagnostics)
                    if knowledge is not None and document_context_requested else [])
            retrieval_ms = int((time.perf_counter() - rag_started) * 1000)
            context_hits = select_context_hits(hits, diagnostics if document_context_requested else None)
            if document_context_requested:
                diagnostics["context_chunk_count"] = len(context_hits)
            # Calculated figures are always rendered by code; the model never writes them.
            generation_started = time.perf_counter()
            answer = deterministic_answer(plan, result)
            trace.profiling["generation_mode"] = "deterministic"
            if document_context_requested:
                answer += self._documentary_addendum(document_question, context_hits, diagnostics)
            trace.elapsed("generation_ms", generation_started)
            event("rag_answer_completed", retrieval_ms=retrieval_ms,
                  generation_ms=int((time.perf_counter() - rag_started) * 1000) - retrieval_ms,
                  retrieved_chunks=len(hits), included_chunks=len(context_hits))
            if document_context_requested:
                diagnostics["total_ms"] = trace.total_ms()
        except Exception as exc:
            if "sql_ms" not in trace.profiling:
                trace.elapsed("sql_ms", started)
            self._record_history(query_id, plan, result, "FAILED", int((time.perf_counter() - started) * 1000))
            failure = classify_query_error(exc, stage="sql" if result is None else "processing")
            event("query_failed", level="WARNING", trace_id=trace.trace_id,
                  stage=failure.stage, code=failure.code, error_type=type(exc).__name__)
            return trace.finish(_response(plan=plan.model_dump(), planner_source=planner_source, sources=[],
                                          query_id=str(query_id), failure=failure.model_dump(),
                                          history_status="disabled", version_history={"status": "disabled"}))
        history_status = self._record_history(query_id, plan, result, "SUCCESS",
                                              int((time.perf_counter() - started) * 1000))
        return trace.finish(_response(
            plan=plan.model_dump(), planner_source=planner_source, result=result.model_dump(), answer=answer,
            **({"rag_diagnostics": diagnostics} if document_context_requested else {}),
            sources=_presentable_sources(context_hits, diagnostics) if document_context_requested else [],
            query_id=str(query_id), history_status=history_status, version_history=version_history))

    def _documentary_addendum(self, question: str, context_hits: list[dict], diagnostics: dict) -> str:
        """Literal citations appended to a calculated answer; empty when nothing qualifies."""
        try:
            documentary = answer_with_context(self.llm.client, question, context_hits, diagnostics)
        except Exception as exc:
            documentary = INSUFFICIENT_CONTEXT
            diagnostics["generation_fallback"] = classify_query_error(exc, stage="generation").code
        return "" if documentary == INSUFFICIENT_CONTEXT else "\n\n" + documentary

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
