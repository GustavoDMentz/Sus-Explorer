from __future__ import annotations
import re
import unicodedata
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .lexicon import UF_CODES


Operation = Literal["count", "group", "timeseries", "latency", "temporal"]
PlanStatus = Literal["ready", "needs_clarification"]
ResultClassification = Literal["DIRECT", "DERIVED", "ENRICHED"]
MAX_MONTHLY_INTERVAL_MONTHS = 36
VALID_UFS = frozenset(UF_CODES)
# Dimensions a plan may group by; duckdb_executor.GROUP maps each to SQL (SW-12).
GROUP_BY_VALUES = frozenset({"uf", "municipality", "sex", "age", "dose", "facility",
                             "system_origin", "race", "vaccine"})
MAX_TEXT_FILTER_CHARS = 128
DAILY_QUERY_UNSUPPORTED = (
    "Consultas diárias não são suportadas. Reformule a pergunta para um mês ou ano."
)


def monthly_interval_months(
    start_year: int, start_month: int, end_year: int, end_month: int,
    *, minimum_year: int = 2019,
) -> int:
    """Validate a bounded inclusive calendar interval before reading partitions."""
    if any(type(value) is not int for value in
           (start_year, start_month, end_year, end_month)):
        raise ValueError("Monthly interval requires integer years and months")
    if not minimum_year <= start_year <= 2100 or not minimum_year <= end_year <= 2100:
        raise ValueError("Monthly year outside supported range")
    if not 1 <= start_month <= 12 or not 1 <= end_month <= 12:
        raise ValueError("Monthly month must be between 1 and 12")
    count = (end_year - start_year) * 12 + end_month - start_month + 1
    if count < 1:
        raise ValueError("Monthly start must not follow end")
    if count > MAX_MONTHLY_INTERVAL_MONTHS:
        raise ValueError(f"Monthly interval exceeds {MAX_MONTHLY_INTERVAL_MONTHS} months")
    return count


class TemporalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: Annotated[int, Field(strict=True, ge=1, le=3)]
    comparison: Literal["mom", "yoy"] = "mom"
    metric: Literal["doses"] = "doses"
    granularity: Literal["monthly"] = "monthly"


class QueryPlan(BaseModel):
    # A field the contract cannot represent must fail, not silently widen the query.
    model_config = ConfigDict(extra="forbid")

    status: PlanStatus = "ready"
    temporal_analysis: TemporalRequest | None = None

    clarification_question: str | None = None
    missing: list[str] = Field(default_factory=list)

    operation: Operation | None = None

    year: int | None = Field(default=None, ge=2020, le=2100)
    month: int | None = Field(default=None, ge=1, le=12)
    date_basis: Literal["competence", "application"] = "competence"
    day: int | None = Field(default=None, ge=1, le=31)

    start_year: int | None = None
    start_month: int | None = None
    end_year: int | None = None
    end_month: int | None = None

    uf: str | None = None
    municipality_code: str | None = None
    municipality_name: str | None = None

    vaccine_code: str | None = None
    vaccine_text: str | None = None

    age_min: int | None = None
    age_max: int | None = None
    sex: Literal["M", "F"] | None = None

    group_by: str | None = None
    top_n: int = 20

    @model_validator(mode="before")
    @classmethod
    def validate_temporal_input(cls, values):
        if isinstance(values, dict) and values.get("operation") in ("temporal", "timeseries"):
            if values.get("operation") == "temporal":
                unknown = set(values) - set(cls.model_fields)
                if unknown:
                    raise ValueError("Unsupported temporal plan fields")
            fields = ("start_year", "start_month", "end_year", "end_month")
            if values.get("operation") == "temporal":
                fields += ("age_min", "age_max")
            for name in fields:
                if values.get(name) is not None and type(values[name]) is not int:
                    raise ValueError(f"{name} must be an integer")
        return values

    def temporal_missing_fields(self) -> list[str]:
        return [name for name in (
            "uf", "start_year", "start_month", "end_year", "end_month", "temporal_analysis"
        ) if getattr(self, name) is None or getattr(self, name) == ""]

    def validate_temporal(self) -> None:
        if self.uf and self.uf not in VALID_UFS:
            raise ValueError("Invalid temporal UF")
        if self.top_n != 20 or any(getattr(self, name) is not None for name in ("year", "month", "day", "group_by")):
            raise ValueError("Temporal plans require an explicit monthly interval, without day/group_by")
        for name in ("age_min", "age_max"):
            value = getattr(self, name)
            if value is not None and not 0 <= value <= 200:
                raise ValueError("Invalid temporal age filter")
        if self.age_min is not None and self.age_max is not None and self.age_min > self.age_max:
            raise ValueError("Temporal age_min must not exceed age_max")
        if self.municipality_code and not re.fullmatch(r"[0-9]{6,7}", self.municipality_code):
            raise ValueError("Temporal municipality_code must be a public IBGE code")
        if self.municipality_code and self.municipality_name:
            raise ValueError("Choose municipality_code or municipality_name for temporal filtering")
        if self.vaccine_code and not re.fullmatch(r"[0-9]{1,8}", self.vaccine_code):
            raise ValueError("Temporal vaccine_code must be an explicit numeric code")
        for name in ("municipality_name", "vaccine_text"):
            value = getattr(self, name)
            if value is not None and (not value.strip() or len(value) > 128 or
                                      any(not (c.isalpha() or c.isdigit() or c in " -().'/") for c in value) or
                                      "://" in value):
                raise ValueError(f"Invalid temporal {name}")

    def validate_bounds(self) -> None:
        """Bound every field the LLM can fill, whatever the operation.

        The executor only uses parameterized SQL, but unbounded values would still
        reach provenance, history and expensive LIKE scans.
        """
        if self.uf and self.uf not in VALID_UFS:
            raise ValueError("Invalid UF")
        if self.municipality_code and not re.fullmatch(r"[0-9]{6,7}", self.municipality_code):
            raise ValueError("municipality_code must be a 6 or 7 digit IBGE code")
        if self.vaccine_code and not re.fullmatch(r"[0-9]{1,8}", self.vaccine_code):
            raise ValueError("vaccine_code must be numeric")
        for name in ("municipality_name", "vaccine_text"):
            value = getattr(self, name)
            if value is not None and (
                len(value) > MAX_TEXT_FILTER_CHARS or "://" in value
                or any(unicodedata.category(c).startswith("C") for c in value)
            ):
                raise ValueError(f"Invalid {name}")
        for name in ("age_min", "age_max"):
            value = getattr(self, name)
            if value is not None and not 0 <= value <= 200:
                raise ValueError(f"{name} must be between 0 and 200")
        if self.age_min is not None and self.age_max is not None and self.age_min > self.age_max:
            raise ValueError("age_min must not exceed age_max")
        if not 1 <= self.top_n <= 100:
            raise ValueError("top_n must be between 1 and 100")
        if self.group_by is not None and len(self.group_by) > 32:
            raise ValueError("Invalid group_by")
        if self.clarification_question is not None and len(self.clarification_question) > 500:
            raise ValueError("clarification_question too long")
        if len(self.missing) > 20 or any(len(item) > 64 for item in self.missing):
            raise ValueError("Invalid missing fields")

    @model_validator(mode="after")
    def validate_plan(self):
        if self.uf:
            self.uf = self.uf.upper()
        self.validate_bounds()

        if self.operation in ("timeseries", "temporal"):
            minimum_year = 2020 if self.operation == "temporal" else 2019
            for name in ("start_year", "end_year", "start_month", "end_month"):
                value = getattr(self, name)
                if value is not None:
                    lower, upper = (minimum_year, 2100) if name.endswith("year") else (1, 12)
                    if not lower <= value <= upper:
                        raise ValueError(f"Invalid monthly {name}")
            if self.start_year is not None and self.end_year is not None and self.start_year > self.end_year:
                raise ValueError("Monthly start must not follow end")
            if all(getattr(self, name) is not None for name in
                   ("start_year", "start_month", "end_year", "end_month")):
                monthly_interval_months(
                    self.start_year, self.start_month, self.end_year, self.end_month,
                    minimum_year=minimum_year,
                )

        if self.operation == "temporal":
            self.validate_temporal()
            if self.status == "ready" and (missing := self.temporal_missing_fields()):
                self.status = "needs_clarification"
                self.missing = missing
                self.clarification_question = "Informe os parâmetros temporais ausentes: " + ", ".join(missing)
        elif self.temporal_analysis is not None:
            raise ValueError("temporal_analysis requires operation=temporal")

        if self.day is not None:
            self.status = "needs_clarification"
            self.missing = []
            self.clarification_question = DAILY_QUERY_UNSUPPORTED

        # Se o planner já reconheceu falta de informação,
        # não exige plano executável.
        if self.status == "needs_clarification":
            if not self.clarification_question:
                raise ValueError(
                    "needs_clarification exige clarification_question"
                )
            return self

        if self.operation is None:
            raise ValueError("Plano ready exige operation.")
        if self.operation in ("count", "group", "latency"):
            self.validate_aggregate_interval()
        return self

    def validate_aggregate_interval(self) -> None:
        """An aggregate over months either names one period or one complete interval.

        A partial interval, or one that disagrees with year/month, has no single
        meaning; executing it would silently count a different period.
        """
        start_year, start_month = self.start_year, self.start_month
        end_year, end_month = self.end_year, self.end_month
        bounds = (start_year, start_month, end_year, end_month)
        if all(value is None for value in bounds):
            return
        if start_year is None or start_month is None or end_year is None or end_month is None:
            raise ValueError("Monthly interval requires start_year, start_month, end_year and end_month")
        monthly_interval_months(start_year, start_month, end_year, end_month)
        if self.month is not None:
            raise ValueError("Choose month or a monthly interval, not both")
        if self.year is not None and not start_year <= self.year <= end_year:
            raise ValueError("year lies outside the monthly interval")

    def has_interval(self) -> bool:
        return all(getattr(self, name) is not None for name in
                   ("start_year", "start_month", "end_year", "end_month"))
