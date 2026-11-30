from types import SimpleNamespace

import pytest

from sus_explorer.data.remote.demas_api import (
    DemasApiIncomplete, DemasApiRateLimited, OpenDataSusApiClient,
)
from sus_explorer.demas_provider import OpenDataSusProvider, RemoteQueryUnsupported
from sus_explorer.acquisition import acquisition_details
from sus_explorer.schemas import QueryPlan


class Response:
    def __init__(self, status, payload):
        self.status_code = status
        self.payload = payload

    def json(self):
        return self.payload


class Session:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        return next(self.responses)


def test_client_paginates_until_a_short_page(monkeypatch):
    monkeypatch.setenv("OPEN_DATA_SUS_API_PAGE_SIZE", "2")
    monkeypatch.setenv("OPEN_DATA_SUS_API_MAX_PAGES", "3")
    session = Session([
        Response(200, {"doses_aplicadas_pni": [{}, {}]}),
        Response(200, {"doses_aplicadas_pni": [{}]}),
    ])
    client = OpenDataSusApiClient(session=session)

    pages = list(client.iter_pages(client.endpoint(2021), uf="RS", trace_id="trace"))

    assert [len(records) for records, _ in pages] == [2, 1]
    assert "uf_estabelecimento=RS" in session.urls[0]
    assert "offset=2" in session.urls[1]


def test_client_rejects_an_unfilterable_year_before_http(monkeypatch):
    session = Session([])
    client = OpenDataSusApiClient(session=session)

    with pytest.raises(DemasApiIncomplete):
        next(client.iter_pages(client.endpoint(2026), uf="RS", trace_id="trace"))
    assert session.urls == []


def test_client_reports_rate_limit(monkeypatch):
    session = Session([Response(429, {})])
    client = OpenDataSusApiClient(session=session)

    with pytest.raises(DemasApiRateLimited):
        next(client.iter_pages(client.endpoint(2021), uf="RS", trace_id="trace"))


def test_provider_counts_only_after_complete_pagination():
    endpoint = SimpleNamespace(path="/vacinacao/doses-aplicadas-pni-2021")
    client = SimpleNamespace(
        page_size=1000,
        endpoint=lambda year: endpoint,
        iter_pages=lambda endpoint, uf, trace_id: iter([(
            [{"data_vacina": "2021-05-01"}, {"data_vacina": "2021-06-01"}], {"page": 1}
        )]),
    )
    result = OpenDataSusProvider(client=client).execute(QueryPlan(operation="count", year=2021, month=5, uf="RS"))

    assert result.data == {"doses": 1}
    assert result.provenance["complete"] is True
    assert result.provenance["microdata_sent_to_llm"] is False


def test_provider_never_discards_a_requested_filter():
    plan = QueryPlan(operation="count", year=2021, uf="RS", municipality_name="Porto Alegre")

    with pytest.raises(RemoteQueryUnsupported):
        OpenDataSusProvider._validate_capability(plan)


def test_acquisition_plan_is_month_and_uf_specific():
    details = acquisition_details(QueryPlan(operation="count", year=2026, month=5, uf="RS"), reason="no remote filter")

    assert details["partitions"] == ["ano=2026/mes=05/uf=RS"]
    assert "--year 2026 --month 5" in details["commands"][1]
    assert details["commands"][1].endswith("--ufs RS")
