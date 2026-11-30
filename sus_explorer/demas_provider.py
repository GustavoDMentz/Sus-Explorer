"""Aggregate-only provider for the official OpenDataSUS/DEMAS vaccination API."""
from __future__ import annotations

import time
from datetime import date
from uuid import uuid4

from .data.remote.demas_api import DemasApiIncomplete, OpenDataSusApiClient
from .query_result import QueryResult, require_ready_plan
from .schemas import QueryPlan


class RemoteQueryUnsupported(DemasApiIncomplete):
    """The official endpoint cannot express a QueryPlan without widening it."""


def _read_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


class OpenDataSusProvider:
    """Compute a count while retaining no remote microdata after the request."""

    def __init__(self, *, client: OpenDataSusApiClient | None = None):
        self.client = client or OpenDataSusApiClient()

    @staticmethod
    def _validate_capability(plan: QueryPlan) -> None:
        if plan.operation != "count":
            raise RemoteQueryUnsupported("A API DEMAS atual não oferece agregações nem metadados de totalização verificáveis")
        if not plan.uf:
            raise RemoteQueryUnsupported("A consulta remota exige UF de estabelecimento")
        if any(getattr(plan, field) is not None for field in (
            "municipality_code", "municipality_name", "vaccine_code", "vaccine_text", "age_min", "age_max", "sex")):
            raise RemoteQueryUnsupported("A API DEMAS não documenta filtro remoto suficiente para todos os filtros solicitados")

    def execute(self, plan: QueryPlan) -> QueryResult:
        plan = require_ready_plan(plan)
        self._validate_capability(plan)
        if plan.year is None:
            raise RemoteQueryUnsupported("A API DEMAS requer um ano explícito")
        endpoint = self.client.endpoint(plan.year)
        trace_id = str(uuid4())
        started = time.perf_counter()
        count = 0
        pages = 0
        for records, metadata in self.client.iter_pages(endpoint, uf=plan.uf, trace_id=trace_id):
            pages += 1
            for record in records:
                applied = _read_date(record.get("data_vacina"))
                if applied is None:
                    raise RemoteQueryUnsupported("A API DEMAS retornou registro sem data de vacinação utilizável")
                if applied.year != plan.year:
                    raise RemoteQueryUnsupported("A API DEMAS retornou data fora do endpoint anual")
                if plan.month is None or applied.month == plan.month:
                    count += 1
        parameters = {"uf_estabelecimento": plan.uf, "limit": self.client.page_size}
        return QueryResult("count", {"doses": count}, {
            "source": "SI-PNI / OpenDataSUS DEMAS API",
            "executor": "demas_api",
            "provider": "opendatasus_demas_api",
            "classification": "DIRECT",
            "endpoint": endpoint.path,
            "method": "GET",
            "parameters": parameters,
            "period": f"{plan.year}-{plan.month:02d}" if plan.month else str(plan.year),
            "filters": {"uf": plan.uf},
            "pages_retrieved": pages,
            "complete": True,
            "cache": "DISABLED",
            "queried_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "trace_id": trace_id,
            "elapsed_seconds": round(time.perf_counter() - started, 3),
            "microdata_sent_to_llm": False,
        })
