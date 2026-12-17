"""Shared, presentation-only formatting for analytical answers."""
import re
from decimal import Decimal

MONTHS = ('janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho',
          'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro')
UF_NAMES = dict(zip(
    'AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO'.split(),
    ('Acre', 'Alagoas', 'Amapá', 'Amazonas', 'Bahia', 'Ceará', 'Distrito Federal',
     'Espírito Santo', 'Goiás', 'Maranhão', 'Mato Grosso', 'Mato Grosso do Sul',
     'Minas Gerais', 'Pará', 'Paraíba', 'Paraná', 'Pernambuco', 'Piauí',
     'Rio de Janeiro', 'Rio Grande do Norte', 'Rio Grande do Sul', 'Rondônia',
     'Roraima', 'Santa Catarina', 'São Paulo', 'Sergipe', 'Tocantins')))


def number(value, decimals=None):
    if value is None:
        return '—'
    exact = Decimal(str(value))
    if decimals is not None:
        exact = exact.quantize(Decimal(1).scaleb(-decimals))
    raw = format(exact, 'f')
    whole, dot, fraction = raw.partition('.')
    sign = '-' if whole.startswith('-') else ''
    digits = whole.lstrip('-')
    grouped = f'{int(digits):,}'.replace(',', '.')
    return sign + grouped + (',' + fraction if dot else '')


def _field(plan, name):
    return plan.get(name) if isinstance(plan, dict) else getattr(plan, name, None)


def period(plan):
    """The period actually calculated, interval first, so the answer never hides it."""
    bounds = [_field(plan, name) for name in ('start_year', 'start_month', 'end_year', 'end_month')]
    if all(value is not None for value in bounds):
        start_year, start_month, end_year, end_month = bounds
        if (start_year, start_month) == (end_year, end_month):
            return f'{MONTHS[start_month - 1]} de {start_year}'
        if start_year == end_year:
            return f'{MONTHS[start_month - 1]} a {MONTHS[end_month - 1]} de {end_year}'
        return f'{MONTHS[start_month - 1]} de {start_year} a {MONTHS[end_month - 1]} de {end_year}'
    year, month = _field(plan, 'year'), _field(plan, 'month')
    if year is None:
        return None
    return f'{MONTHS[month - 1]} de {year}' if month else str(year)


def when_prefix(plan):
    text = period(plan)
    if not text:
        return ''
    return f'De {text}, ' if ' a ' in text else f'Em {text}, '


def location(plan):
    uf = plan.get('uf') if isinstance(plan, dict) else plan.uf
    city = plan.get('municipality_name') if isinstance(plan, dict) else plan.municipality_name
    if city and uf:
        return f'{city} ({uf})'
    return city or UF_NAMES.get(uf, uf) or 'Brasil'


def _field(plan, name):
    return plan.get(name) if isinstance(plan, dict) else getattr(plan, name, None)


def scope_sentence(plan, provenance=None) -> str:
    """Every dimension of the computed cut, including the ones left open.

    A restriction the planner failed to represent is then visible in the answer
    itself ("todas as vacinas"), never silently replaced by a broader count.
    """
    origin = (provenance or {}).get('source_provenance', provenance or {})
    low, high = origin.get('age_filter') or [_field(plan, 'age_min'), _field(plan, 'age_max')]
    vaccine = _field(plan, 'vaccine_text') or (f"código {_field(plan, 'vaccine_code')}" if _field(plan, 'vaccine_code') else None)
    sex = {'F': 'feminino', 'M': 'masculino'}.get(_field(plan, 'sex'), 'todos')
    age = ('todas' if low is None and high is None else f'{low} anos ou mais' if high is None
           else f'até {high} anos' if low is None else f'{low} a {high} anos')
    basis = 'data de aplicação' if _field(plan, 'date_basis') == 'application' else 'competência de publicação'
    vaccine_text = re.sub(r'([\\`*_\[\]<>])', r'\\\1', vaccine) if vaccine else 'todas'
    place = location(plan)
    if _field(plan, 'municipality_code') and not _field(plan, 'municipality_name'):
        place += f" (município IBGE {_field(plan, 'municipality_code')})"
    return (f'Recorte calculado: {place}; vacina: {vaccine_text}; sexo: {sex}; '
            f'idade: {age}; base: {basis}.')


def count_answer(plan, data, provenance=None):
    value = ((data.get('count_display') or 'contagem suprimida') if data.get('suppressed')
             else number(data.get('doses')))
    when = when_prefix(plan)
    return (f'{when}{location(plan)} contabilizou **{value} registros de vacinação**.\n\n'
            + scope_sentence(plan, provenance))


def group_answer(plan, data, provenance=None):
    rows = data.get('rows') or []
    if not rows:
        return 'A consulta não encontrou grupos com registros para os filtros informados.'
    first = rows[0]
    label = (first.get('official_display') or first.get('display') or first.get('value')
             or first.get('code') or 'grupo não identificado')
    # The label comes from the source file: it is data, never markup.
    label = re.sub(r'([\\`*_\[\]<>])', r'\\\1', str(label))
    value = (first.get('count_display') or 'contagem suprimida') if first.get('count') is None else number(first['count'])
    when = when_prefix(plan)
    return (f'{when}considerando {location(plan)}, o grupo com mais registros de vacinação foi **{label}: {value}**.\n\n'
            + scope_sentence(plan, provenance))
