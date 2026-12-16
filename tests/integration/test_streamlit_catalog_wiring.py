"""Streamlit wiring for local availability without external services."""
from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[2] / "app.py")


def test_catalog_renders_and_compares_postgres_status(monkeypatch):
    calls = []

    def inspect(*, uf, year):
        calls.append((uf, year))
        records = 2 if len(calls) == 1 else 3
        return {
            "uf": uf, "year": year, "checked_at": "2026-10-20T17:00:00+00:00",
            "remote_checked": False,
            "rows": [{
                "Período": f"{month:02d}/{year}",
                "Disponibilidade local": "Dados disponíveis e reconciliados" if month == 5 else "Dados não processados",
                "Fonte oficial": "Não consultada",
                "Registros locais": records if month == 5 else None,
                "Última atualização": None,
                "Tamanho do recurso": None,
            } for month in range(1, 13)],
        }

    monkeypatch.setattr("sus_explorer.availability.inspect_availability", lambda **kwargs: inspect(uf=kwargs["uf"], year=kwargs["year"]))
    monkeypatch.setenv("POSTGRES_HISTORY_ENABLED", "0")
    monkeypatch.setenv("ANALYTICAL_HISTORY_ENABLED", "0")

    app = AppTest.from_file(APP)
    app.session_state["active_section"] = "Disponibilidade"
    app.run()
    assert not app.exception
    assert "local_explorer" in app.session_state

    # Sem banco não há publicações: a escolha de UF e ano é explícita.
    app.selectbox(key="catalog_uf").set_value("RS")
    app.number_input(key="catalog_year").set_value(2026)
    app.button(key="catalog_check").click().run()
    assert not app.exception
    assert calls == [("RS", 2026)]
    assert len(app.session_state["catalog_result"]["rows"]) == 12
    assert app.session_state["catalog_result"]["rows"][4]["Registros locais"] == 2

    app.button(key="catalog_check").click().run()
    assert not app.exception
    assert calls == [("RS", 2026), ("RS", 2026)]
    assert app.session_state["catalog_result"]["rows"][4]["Registros locais"] == 3
    assert len(app.dataframe) >= 1
