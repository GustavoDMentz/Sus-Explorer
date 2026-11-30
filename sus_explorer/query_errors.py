"""Public, non-sensitive failures for the analytical query pipeline."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QueryFailure:
    code: str
    stage: str
    message: str
    retryable: bool = False

    def model_dump(self) -> dict:
        return {"code": self.code, "stage": self.stage,
                "message": self.message, "retryable": self.retryable}


def classify_query_error(exc: BaseException, *, stage: str) -> QueryFailure:
    """Map implementation exceptions to stable UI/API contracts.

    Exception text is deliberately not returned: database, model and driver
    details may contain topology or configuration information.
    """
    from .ollama import OllamaError
    from .llm import PlannerResponseError
    from .acquisition import AcquisitionRequired
    from .data.remote.demas_api import (DemasApiIncomplete, DemasApiRateLimited,
                                        DemasApiResponseError, DemasApiUnavailable)

    if isinstance(exc, FileNotFoundError):
        return QueryFailure("DATA_UNAVAILABLE", "availability",
            "Não há competências completas importadas para o período e a UF solicitados. "
            "Isso não significa zero doses.")
    if isinstance(exc, AcquisitionRequired):
        return QueryFailure("ACQUISITION_REQUIRED", "acquisition",
            "A fonte remota não atende esta consulta integralmente; é preciso adquirir as competências oficiais indicadas.")
    if isinstance(exc, DemasApiRateLimited):
        return QueryFailure("SOURCE_RATE_LIMITED", "source",
            "A fonte oficial limitou temporariamente as consultas. Tente novamente mais tarde.", True)
    if isinstance(exc, DemasApiUnavailable):
        return QueryFailure("SOURCE_UNAVAILABLE", "source",
            "A fonte oficial de vacinação está indisponível no momento.", True)
    if isinstance(exc, DemasApiIncomplete):
        return QueryFailure("SOURCE_QUERY_UNSUPPORTED", "source",
            "A fonte oficial não consegue atender esta consulta integralmente com segurança.")
    if isinstance(exc, DemasApiResponseError):
        return QueryFailure("SOURCE_RESPONSE_INVALID", "source",
            "A fonte oficial retornou uma resposta incompatível com o contrato esperado.", True)
    if isinstance(exc, PlannerResponseError):
        return QueryFailure("INVALID_PLAN", "planning",
            "Não foi possível interpretar a pergunta em um plano seguro. Reformule indicando período e local.")
    if isinstance(exc, OllamaError):
        detail = str(exc).casefold()
        if "tempo limite" in detail:
            return QueryFailure("MODEL_TIMEOUT", stage,
                "O modelo local excedeu o tempo desta etapa. Os dados não foram alterados.", True)
        if "indisponível" in detail or "ausente" in detail:
            return QueryFailure("MODEL_UNAVAILABLE", stage,
                "O modelo local não está disponível nesta etapa.", True)
        return QueryFailure("MODEL_FAILURE", stage,
            "O modelo local não pôde concluir esta etapa.", True)
    if isinstance(exc, TimeoutError):
        return QueryFailure("SQL_TIMEOUT" if stage == "sql" else "TIMEOUT", stage,
            "A operação excedeu o tempo de segurança configurado.", True)
    if isinstance(exc, RuntimeError) and "Could not connect to PostgreSQL" in str(exc):
        return QueryFailure("DATABASE_UNAVAILABLE", "sql",
            "Não foi possível conectar ao PostgreSQL de leitura.", True)
    if isinstance(exc, ValueError):
        return QueryFailure("INVALID_PLAN", stage,
            "A consulta contém filtros ou combinações não suportadas com segurança.")
    return QueryFailure("QUERY_FAILED", stage,
        "A consulta não pôde ser concluída. Consulte o diagnóstico técnico para o identificador de rastreamento.", True)
