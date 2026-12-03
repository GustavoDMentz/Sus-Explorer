from pathlib import Path
from unittest.mock import Mock

from streamlit.testing.v1 import AppTest

from sus_explorer.acquisition import acquisition_details, required_partitions
from sus_explorer.schemas import QueryPlan


APP = str(Path(__file__).resolve().parents[2] / "app.py")


def temporal_plan():
    return QueryPlan(operation="temporal", uf="RS", start_year=2026, start_month=1,
                     end_year=2026, end_month=6, temporal_analysis={"order": 1})


def test_requested_temporal_range_never_reuses_previous_annual_partitions():
    annual = QueryPlan(operation="count", uf="RS", year=2025, vaccine_text="influenza")
    current = temporal_plan()
    assert len(required_partitions(annual)) == 12
    assert required_partitions(current) == [(2026, month, "RS") for month in range(1, 7)]
    details = acquisition_details(current, reason="missing")
    assert details["partitions"] == [f"ano=2026/mes={month:02d}/uf=RS" for month in range(1, 7)]
    assert all("2025" not in item for item in details["partitions"])


def test_new_submitted_question_replaces_prior_acquisition_state(monkeypatch):
    import sus_explorer.service
    service = Mock()
    service.ask.side_effect = [
        {"needs_clarification": False, "result": None, "failure": {"message": "Dados indisponíveis."},
         "acquisition": {"partitions": [f"ano=2025/mes={month:02d}/uf=RS" for month in range(1, 13)]}},
        {"needs_clarification": False, "result": None, "failure": {"message": "Dados indisponíveis."},
         "acquisition": {"partitions": [f"ano=2026/mes={month:02d}/uf=RS" for month in range(1, 7)]}},
    ]
    monkeypatch.setattr(sus_explorer.service, "SUSExplorer", lambda: service)
    at = AppTest.from_file(APP)
    at.session_state["local_explorer"] = service
    at.run()
    submit = next(button for button in at.button if button.label == "Explorar")
    at.text_area[0].set_value("Influenza em Canoas em 2025")
    submit.click().run()
    assert "2025" in " ".join(item.value for item in at.markdown)
    at.text_area[0].set_value("Variação mensal no RS de janeiro a junho de 2026")
    submit = next(button for button in at.button if button.label == "Explorar")
    submit.click().run()
    visible = " ".join(item.value for item in at.markdown)
    assert "2026" in visible and "2025" not in visible
    assert at.session_state["result_question"].endswith("2026")


def test_partition_presentation_does_not_expose_storage_paths():
    from sus_explorer.acquisition_presentation import describe_partitions
    text = describe_partitions([f"ano=2025/mes={month:02d}/uf=RS" for month in range(1, 13)])
    assert text == "Rio Grande do Sul — janeiro a dezembro de 2025."
    assert "ano=" not in text


def test_each_new_query_replaces_the_current_visual_state(monkeypatch):
    import sus_explorer.service
    service = Mock()
    quantitative = {"needs_clarification": False, "plan": {"operation": "count"},
                    "result": {"operation": "count", "data": {"doses": 10}, "provenance": {}},
                    "answer": "Resultado quantitativo."}
    documentary = {"needs_clarification": False, "plan": {"operation": "document"},
                   "result": None, "answer": "Resposta documental atual.", "sources": []}
    acquisition = {"needs_clarification": False, "result": None,
                   "failure": {"message": "Dados indisponíveis."},
                   "acquisition": {"partitions": ["ano=2025/mes=01/uf=RS"]}}
    service.ask.side_effect = [quantitative, documentary, documentary, quantitative,
                               acquisition, quantitative, RuntimeError("falha"), quantitative,
                               quantitative, quantitative]
    monkeypatch.setattr(sus_explorer.service, "SUSExplorer", lambda: service)
    at = AppTest.from_file(APP)
    at.session_state["local_explorer"] = service
    at.run()

    def submit(question):
        at.text_area(key="query_question").set_value(question)
        at.button(key="FormSubmitter:query_form-Explorar").click().run()
        assert not at.exception

    # Quantitativa -> documental, e documental -> quantitativa.
    submit("Consulta quantitativa 1")
    assert at.session_state["query_result"] == quantitative
    submit("Consulta documental 1")
    assert at.session_state["query_result"] == documentary
    submit("Consulta documental 2")
    submit("Consulta quantitativa 2")
    assert at.session_state["query_result"] == quantitative

    # Aquisição pendente -> nova busca, erro -> nova busca, sucesso -> sucesso.
    submit("Consulta com aquisição")
    assert at.session_state["query_state"] == "acquisition_required"
    submit("Consulta após aquisição")
    assert at.session_state["query_result"] == quantitative
    submit("Consulta com erro")
    assert at.session_state["query_state"] == "failed"
    assert "query_result" not in at.session_state
    submit("Consulta após erro")
    submit("Consulta bem-sucedida seguinte")
    assert at.session_state["query_result"] == quantitative
