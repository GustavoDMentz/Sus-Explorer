"""Strict client for the official DEMAS vaccination API.

The public Swagger document is intentionally represented as a small registry here:
the runtime must never accept an URL or an endpoint selected by a prompt.  The API
returns microdata, therefore this module exposes only validated pages to the
provider; callers must project records before retaining or logging anything.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


API_HOST = "apidadosabertos.saude.gov.br"
DEFAULT_BASE_URL = f"https://{API_HOST}"
RESPONSE_KEY = "doses_aplicadas_pni"


class DemasApiError(RuntimeError):
    """Base class for a public-source failure without payload disclosure."""


class DemasApiUnavailable(DemasApiError):
    pass


class DemasApiRateLimited(DemasApiUnavailable):
    pass


class DemasApiResponseError(DemasApiError):
    pass


class DemasApiIncomplete(DemasApiError):
    pass


@dataclass(frozen=True)
class VaccinationEndpoint:
    year: int
    path: str
    remote_uf_parameter: str | None


# Verified against https://apidadosabertos.saude.gov.br/static/swagger.json on
# 2026-11-30.  `uf_paciente` (2022) is deliberately not used: QueryPlan.uf is
# establishment geography and substituting it would change the question.
ENDPOINTS = {
    2020: VaccinationEndpoint(2020, "/vacinacao/doses-aplicadas-pni-2020", "uf_estabelecimento"),
    2021: VaccinationEndpoint(2021, "/vacinacao/doses-aplicadas-pni-2021", "uf_estabelecimento"),
    2022: VaccinationEndpoint(2022, "/vacinacao/doses-aplicadas-pni-2022", None),
    2023: VaccinationEndpoint(2023, "/vacinacao/doses-aplicadas-pni-2023", "uf_estabelecimento"),
    2024: VaccinationEndpoint(2024, "/vacinacao/doses-aplicadas-pni-2024", None),
    2025: VaccinationEndpoint(2025, "/vacinacao/doses-aplicadas-pni-2025", None),
    2026: VaccinationEndpoint(2026, "/vacinacao/doses-aplicadas-pni-2026", None),
}


def _bounded_integer(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} inválido") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} fora do intervalo permitido")
    return value


class OpenDataSusApiClient:
    """GET-only, allowlisted and bounded client for DEMAS microdata pages."""

    def __init__(self, *, base_url: str | None = None, session: requests.Session | None = None):
        candidate = (base_url or os.getenv("OPEN_DATA_SUS_API_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
        parsed = urlsplit(candidate)
        if (parsed.scheme != "https" or parsed.hostname != API_HOST or parsed.path
                or parsed.query or parsed.fragment or parsed.username or parsed.password
                or parsed.port not in (None, 443)):
            raise ValueError("OPEN_DATA_SUS_API_BASE_URL inválida")
        self.base_url = candidate
        self.page_size = _bounded_integer("OPEN_DATA_SUS_API_PAGE_SIZE", 1000, 1, 1000)
        self.max_pages = _bounded_integer("OPEN_DATA_SUS_API_MAX_PAGES", 10, 1, 1000)
        self.timeout = _bounded_integer("OPEN_DATA_SUS_API_TIMEOUT_SECONDS", 30, 1, 120)
        if session is not None:
            self.session = session
        else:
            self.session = requests.Session()
            retry = Retry(total=2, connect=2, read=2, status=2, backoff_factor=0.4,
                          status_forcelist=(429, 500, 502, 503, 504), allowed_methods=frozenset({"GET"}),
                          raise_on_status=False)
            self.session.mount(self.base_url + "/", HTTPAdapter(max_retries=retry, pool_connections=2, pool_maxsize=2))

    def endpoint(self, year: int) -> VaccinationEndpoint:
        try:
            return ENDPOINTS[year]
        except KeyError as exc:
            raise DemasApiResponseError("Ano não disponibilizado pela API DEMAS") from exc

    def iter_pages(self, endpoint: VaccinationEndpoint, *, uf: str | None, trace_id: str):
        if uf and endpoint.remote_uf_parameter is None:
            raise DemasApiIncomplete("A API oficial não disponibiliza filtro de UF de estabelecimento para este ano")
        offset = 0
        for page_number in range(1, self.max_pages + 1):
            params = {"limit": self.page_size, "offset": offset}
            if uf:
                params[endpoint.remote_uf_parameter] = uf
            url = self.base_url + endpoint.path + "?" + urlencode(params)
            started = time.perf_counter()
            try:
                response = self.session.get(url, headers={"Accept": "application/json", "X-Request-ID": trace_id},
                                            timeout=(5, self.timeout), allow_redirects=False)
            except requests.RequestException as exc:
                raise DemasApiUnavailable("Não foi possível conectar à API DEMAS") from exc
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            if response.status_code == 429:
                raise DemasApiRateLimited("A API DEMAS limitou temporariamente as consultas")
            if response.status_code >= 500:
                raise DemasApiUnavailable("A API DEMAS está indisponível")
            if response.status_code != 200:
                raise DemasApiResponseError(f"API DEMAS respondeu HTTP {response.status_code}")
            try:
                body = response.json()
            except ValueError as exc:
                raise DemasApiResponseError("API DEMAS retornou JSON inválido") from exc
            records = body.get(RESPONSE_KEY) if isinstance(body, dict) else None
            if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
                raise DemasApiResponseError("Resposta da API DEMAS não atende ao contrato de vacinação")
            yield records, {"page": page_number, "offset": offset, "elapsed_ms": elapsed_ms}
            if len(records) < self.page_size:
                return
            offset += self.page_size
        raise DemasApiIncomplete("A consulta excedeu o limite seguro de páginas sem comprovar completude")
