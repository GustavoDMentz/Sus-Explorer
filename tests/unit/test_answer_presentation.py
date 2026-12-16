from sus_explorer.answer_format import count_answer, group_answer, number
from sus_explorer.streamlit_views import monthly_chart
from streamlit.testing.v1 import AppTest
from pathlib import Path


def test_count_uses_natural_period_location_and_brazilian_number():
    plan = {'operation': 'count', 'year': 2026, 'month': 11, 'uf': 'RS'}
    assert count_answer(plan, {'doses': 550083}) == (
        'Em novembro de 2026, Rio Grande do Sul contabilizou '
        '**550.083 registros de vacinação**.\n\n'
        'Recorte calculado: Rio Grande do Sul; vacina: todas; sexo: todos; idade: todas; '
        'base: competência de publicação.')
    assert number('1234.50') == '1.234,50'


def test_group_formats_count_without_disclosing_suppressed_cell():
    plan = {'year': 2026, 'month': 11, 'uf': None}
    assert '**Rio Grande do Sul: 550.083**' in group_answer(
        plan, {'rows': [{'value': 'Rio Grande do Sul', 'count': 550083}]})
    assert '3' not in count_answer(plan, {'suppressed': True, 'doses': 3,
                                         'count_display': 'valor suprimido'})


def test_monthly_chart_tooltip_has_no_internal_provenance_reference():
    chart = monthly_chart({'operation': 'timeseries', 'data': {
        'rows': [{'period': '2026-11', 'doses': 10}]},
        'provenance': {'source_series_ref': 'official:private-snapshot'}})
    spec = chart.to_dict()
    tooltip = str(spec['encoding']['tooltip'])
    assert 'Origem' not in tooltip
    assert 'Referência' not in tooltip
    assert 'official:' not in str(spec)


def test_count_chat_uses_same_format_for_saved_answer_without_metric_card():
    app = Path(__file__).resolve().parents[2] / 'app.py'
    at = AppTest.from_file(str(app))
    at.session_state['query_result'] = {
        'plan': {'operation': 'count', 'year': 2026, 'month': 11, 'uf': 'RS'},
        'result': {'operation': 'count', 'data': {'doses': 550083}, 'provenance': {}},
        'answer': '550083 doses/registros.',
    }
    at.run()
    assert not at.exception
    visible = ' '.join(item.value for item in at.markdown)
    assert '**550.083 registros de vacinação**' in visible
    assert 'DIRECT' not in visible
    assert not at.metric
