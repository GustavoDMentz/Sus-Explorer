"""A new question replaces the visible result, including after unavailable data."""
from pathlib import Path
from unittest.mock import Mock

from streamlit.testing.v1 import AppTest


APP = str(Path(__file__).resolve().parents[2] / "app.py")


def test_each_new_query_replaces_the_current_visual_state(monkeypatch):
    import sus_explorer.service
    service = Mock()
    quantitative = {"needs_clarification": False, "plan": {"operation": "count"},
                    "result": {"operation": "count", "data": {"doses": 10}, "provenance": {}},
                    "answer": "Resultado quantitativo."}
    documentary = {"needs_clarification": False, "plan": {"operation": "document"},
                   "result": None, "answer": "Resposta documental atual.", "sources": []}
    unavailable = {"needs_clarification": False, "result": None,
                   "failure": {"code": "DATA_UNAVAILABLE", "message": "Dados indisponíveis."}}
    service.ask.side_effect = [quantitative, documentary, unavailable, quantitative]
    monkeypatch.setattr(sus_explorer.service, "SUSExplorer", lambda: service)
    at = AppTest.from_file(APP)
    at.session_state["local_explorer"] = service
    at.run()

    def submit(question):
        at.text_area(key="query_question").set_value(question)
        at.button(key="FormSubmitter:query_form-Explorar").click().run()
        assert not at.exception

    submit("Consulta quantitativa")
    assert at.session_state["query_result"] == quantitative
    submit("Consulta documental")
    assert at.session_state["query_result"] == documentary
    submit("Dados de competência ausente")
    assert at.session_state["query_state"] == "failed"
    submit("Consulta seguinte")
    assert at.session_state["query_result"] == quantitative
