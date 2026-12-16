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


def period(plan):
    year = plan.get('year') if isinstance(plan, dict) else plan.year
    month = plan.get('month') if isinstance(plan, dict) else plan.month
    if year is None:
        return None
    return f'{MONTHS[month - 1]} de {year}' if month else str(year)


def location(plan):
    uf = plan.get('uf') if isinstance(plan, dict) else plan.uf
    city = plan.get('municipality_name') if isinstance(plan, dict) else plan.municipality_name
    if city and uf:
        return f'{city} ({uf})'
    return city or UF_NAMES.get(uf, uf) or 'Brasil'


def count_answer(plan, data):
    value = ((data.get('count_display') or 'contagem suprimida') if data.get('suppressed')
             else number(data.get('doses')))
    when = f'Em {period(plan)}, ' if period(plan) else ''
    answer = f'{when}{location(plan)} contabilizou **{value} registros de vacinação**.'
    vaccine = plan.get('vaccine_text') if isinstance(plan, dict) else plan.vaccine_text
    vaccine_code = plan.get('vaccine_code') if isinstance(plan, dict) else plan.vaccine_code
    uf = plan.get('uf') if isinstance(plan, dict) else plan.uf
    if not vaccine and not vaccine_code and not uf:
        answer = answer[:-1] + ', considerando todas as vacinas presentes na base disponível.'
    return answer


def group_answer(plan, data):
    rows = data.get('rows') or []
    if not rows:
        return 'A consulta não encontrou grupos com registros para os filtros informados.'
    first = rows[0]
    label = (first.get('official_display') or first.get('display') or first.get('value')
             or first.get('code') or 'grupo não identificado')
    # The label comes from the source file: it is data, never markup.
    label = re.sub(r'([\\`*_\[\]<>])', r'\\\1', str(label))
    value = (first.get('count_display') or 'contagem suprimida') if first.get('count') is None else number(first['count'])
    when = f'Em {period(plan)}, ' if period(plan) else ''
    return f'{when}considerando {location(plan)}, o grupo com mais registros de vacinação foi **{label}: {value}**.'
