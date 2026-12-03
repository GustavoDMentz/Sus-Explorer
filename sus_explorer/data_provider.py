"""Route local quantitative queries to DuckDB over published Parquet."""
from __future__ import annotations

from .duckdb_executor import DuckDBQueryExecutor


class DataProviderRouter:
    def __init__(self, *, executor=None):
        self.executor = executor or DuckDBQueryExecutor()

    def execute(self, plan):
        return self.executor.execute(plan)
