"""Select the local reconciled store or the official remote provider per query."""
from __future__ import annotations

import os

from .acquisition import AcquisitionRequired
from .data.remote.demas_api import DemasApiIncomplete
from .demas_provider import OpenDataSusProvider
from .postgres_executor import PostgresQueryExecutor


class DataProviderRouter:
    def __init__(self, *, postgres=None, demas=None):
        self.postgres = postgres or PostgresQueryExecutor()
        self.demas = demas or OpenDataSusProvider()

    def execute(self, plan):
        mode = os.getenv("SUS_EXPLORER_DATA_PROVIDER", "auto").strip().lower()
        if mode == "postgres":
            return self.postgres.execute(plan)
        if mode == "demas_api":
            return self.demas.execute(plan)
        if mode != "auto":
            raise ValueError("SUS_EXPLORER_DATA_PROVIDER inválido")
        try:
            local = self.postgres.execute(plan)
        except FileNotFoundError:
            try:
                return self.demas.execute(plan)
            except DemasApiIncomplete as exc:
                raise AcquisitionRequired(plan, str(exc)) from None
        missing = local.provenance.get("missing_partitions", [])
        if plan.operation not in {"count", "group", "latency"} or not missing:
            return local
        try:
            return self.demas.execute(plan)
        except DemasApiIncomplete as exc:
            raise AcquisitionRequired(plan, str(exc), partitions=missing) from None
