"""Presentation of aggregate results only; no query or analytics calculations."""
from decimal import Decimal, InvalidOperation, localcontext
import math
import json
from fractions import Fraction
from copy import deepcopy

import altair as alt
import pandas as pd
import streamlit as st

from .text_safety import strip_remote_images
from .streamlit_provenance import PROVENANCE_STYLES, NEUTRAL_REFERENCE
from .answer_format import number, count_answer, group_answer


LABELS = {1: 'Variação mensal', 2: 'Mudança na variação mensal',
          3: 'Mudança na segunda diferença'}


def chart_number(value):
    """Only plot numbers that survive browser representation without silent loss."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) <= 2**53 - 1 else None
    try:
        exact = Decimal(str(value))
        number = float(exact)
        return number if math.isfinite(number) and Decimal(str(number)) == exact else None
    except (InvalidOperation, ValueError, OverflowError):
        return None


def calendar_rows(result):
    """Presentation-only placeholders; never alter or impute source observations."""
    rows = result.get('data', {}).get('rows', [])
    if not rows or result.get('operation') == 'temporal':
        return rows
    periods = [pd.Period(row['period'], freq='M') for row in rows]
    if periods != sorted(set(periods)):
        raise ValueError('monthly periods must be ordered and unique')
    by_period = {row['period']: row for row in rows}
    return [by_period.get(str(period), {'period': str(period), 'doses': None})
            for period in pd.period_range(periods[0], periods[-1], freq='M')]


def monthly_table(result):
    temporal = result.get('operation') == 'temporal'
    records = []
    for row in calendar_rows(result):
        record = {'Período': row['period'], 'Doses/registros (DIRECT)':
                  str(row.get('value' if temporal else 'doses')) if row.get('value' if temporal else 'doses') is not None else '—'}
        for key, metric in row.get('metrics', {}).items():
            record[f'{key} (DERIVED)'] = str(metric['value']) if metric['value'] is not None else '—'
            if key.startswith('yoy_'):
                record[f'Referência ({key})'] = metric.get('reference_period', '—')
                record[f'Volume de referência ({key})'] = str(metric.get('reference_value')) if metric.get('reference_value') is not None else '—'
            record[f'Razão ({key})'] = '; '.join(
                f"{reason['code']} ({reason['period']})" for reason in metric.get('unavailable_reasons', []))
        records.append(record)
    return pd.DataFrame(records)


MONTHS = ('jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez')


def month_label(period):
    return f"{MONTHS[int(period[5:7])-1]}/{period[2:4]}"


def percent_display(value):
    ratio = Fraction(value)
    with localcontext() as context:
        context.prec = max(40, len(str(abs(ratio.numerator))) + len(str(ratio.denominator)) + 4)
        return number(Decimal(ratio.numerator) / Decimal(ratio.denominator), 2)


def monthly_chart(result, key=None, *, show_extreme=True):
    """Calendar spacing, bounded tick labels and explicit gap-separated segments."""
    rows = calendar_rows(result)
    records, segment, previous = [], 0, None
    percent_key = key in ('pct_change', 'yoy_pct')
    for row in rows:
        period = pd.Period(row['period'], freq='M')
        metric = row.get('metrics', {}).get(key, {}) if key else {}
        value = metric.get('value') if key else row.get('value' if result['operation'] == 'temporal' else 'doses')
        # Percent plotting is a rounded presentation of an exact rational backend value.
        if percent_key and value is not None:
            try:
                number = float(Fraction(value))
                number = number if math.isfinite(number) else None
            except OverflowError:
                number = None
        else:
            number = chart_number(value)
        if previous is not None and period.ordinal != previous.ordinal + 1:
            segment += 1
        if number is None:
            segment += 1
        else:
            records.append({'Período': period.to_timestamp(), 'Mês': month_label(row['period']),
                            'Valor': number, 'Valor visual': min(number, 100) if percent_key and not show_extreme else number,
                            'Interrompida': bool(percent_key and not show_extreme and Fraction(value) > 100),
                            'Anotação': percent_display(value) + '%' if percent_key else '',
                            'Valor formatado': percent_display(value) + '%' if percent_key else dose_display(value),
                            'Exato': str(value), 'Trecho': str(segment),
                            'Unidade': '%' if percent_key else metric.get('unit', result.get('provenance', {}).get('units', {}).get(key, 'doses/registros')),
                            'Direção': 'Aumento' if number > 0 else 'Redução' if number < 0 else 'Sem mudança',
                            'Diferença absoluta': str(row.get('metrics', {}).get('yoy_delta', {}).get('value')) if key == 'yoy_pct' else str(metric.get('absolute_change', row.get('metrics', {}).get('delta_1', {}).get('value', '—'))),
                            'Mês de referência': metric.get('reference_period', 'Mês anterior' if key else '—'),
                            'Volume de referência': str(metric.get('reference_value', '—'))})
        previous = period
    if not records:
        return None
    frame = pd.DataFrame(records)
    chart = alt.Chart(frame)
    if key:
        chart = chart.mark_bar(size=18, color=PROVENANCE_STYLES['DERIVED']['color'])
    else:
        chart = chart.mark_line(point=alt.OverlayMarkDef(size=65), color=PROVENANCE_STYLES['DIRECT']['color'])
    chart = chart.encode(
        x=alt.X('Período:T', title=None, scale=alt.Scale(domain=[pd.Period(rows[0]['period'],freq='M').to_timestamp().isoformat(),pd.Period(rows[-1]['period'],freq='M').to_timestamp().isoformat()]), axis=alt.Axis(values=[pd.Period(r['period'],freq='M').to_timestamp() for r in rows[::max(1, math.ceil(len(rows)/8))]], labelAngle=0, labelExpr="['jan','fev','mar','abr','mai','jun','jul','ago','set','out','nov','dez'][month(datum.value)] + '/' + timeFormat(datum.value, '%y')")),
        y=alt.Y('Valor visual:Q', title='Variação (%)' if percent_key else 'Doses (YoY)' if key == 'yoy_delta' else result.get('provenance', {}).get('units', {}).get(key, 'Doses/registros'), scale=alt.Scale(zero=True, domain=[min(-100, frame['Valor visual'].min()), 100]) if percent_key and not show_extreme else alt.Scale(zero=True), axis=alt.Axis(grid=True, labelFontSize=12)),
        detail='Trecho:N', tooltip=['Mês:N', 'Valor formatado:N', 'Unidade:N', 'Direção:N', 'Mês de referência:N'],
    ).properties(height=340).configure_axis(labelFontSize=12, titleFontSize=13).configure_view(stroke=None)
    if percent_key and not show_extreme and frame['Interrompida'].any():
        base = chart.copy()
        base.config = alt.Undefined
        interruption = alt.Chart().transform_filter('datum.Interrompida').mark_text(
            text='//', color=PROVENANCE_STYLES['DERIVED']['text'], fontSize=19, fontWeight='bold', dy=8
        ).encode(x=base.encoding.x, y=alt.Y('Valor visual:Q'))
        annotation = alt.Chart().transform_filter('datum.Interrompida').mark_text(
            color=NEUTRAL_REFERENCE, fontSize=20, fontWeight='bold', dy=-18
        ).encode(x=base.encoding.x, y=alt.Y('Valor visual:Q'), text='Anotação:N',
                 tooltip=['Valor formatado:N', 'Mês:N'])
        return alt.layer(base, interruption, annotation, data=frame).properties(
            padding={'top':35, 'bottom':10, 'left':10, 'right':10}
        ).configure_axis(labelFontSize=12, titleFontSize=13).configure_view(stroke=None)
    return chart


def percentage_summary(rows):
    available = [(row['period'], Fraction(row['metrics']['pct_change']['value'])) for row in rows
                 if row.get('metrics', {}).get('pct_change', {}).get('value') is not None]
    phrases = []
    for period, value in available[-2:]:
        action = 'aumentou' if value > 0 else 'diminuiu' if value < 0 else 'não mudou'
        previous = str(pd.Period(period, freq='M') - 1)
        phrases.append(f"Em {month_label(period)}, o volume {action}" +
                       (f" {percent_display(abs(value))}%" if value else ' (0%)') +
                       f" em relação a {month_label(previous)}.")
    return ' '.join(phrases) or 'Não há pares mensais consecutivos com variação percentual calculável.'


def dose_display(value):
    if value is None:
        return '—'
    exact = Fraction(value)
    if exact.denominator == 1:
        return number(exact.numerator)
    with localcontext() as context:
        context.prec = max(40, len(str(abs(exact.numerator))) + len(str(exact.denominator)) + 4)
        decimal = Decimal(exact.numerator) / Decimal(exact.denominator)
        return number(format(decimal, 'f').rstrip('0').rstrip('.'))


def contextual_summary(summary):
    if summary['observed_months'] == 0:
        return 'Não há volumes mensais observados para descrever o comportamento da série.'
    peak = summary['peak']
    periods = ', '.join(month_label(p) for p in peak['periods'])
    parts = [f"O maior volume mensal observado foi {dose_display(peak['value'])} doses/registros, em {periods}."]
    minimum = summary['minimum']
    if minimum['value'] != peak['value']:
        parts.append(f"O menor volume observado foi {dose_display(minimum['value'])}, em " +
                     ', '.join(month_label(p) for p in minimum['periods']) + '.')
    increases = summary.get('increases_before_last_peak', [])
    if increases:
        increase = max(increases, key=lambda t: Fraction(t['absolute_change']))
        parts.append(f"O maior aumento até esse máximo ocorreu de {month_label(increase['from_period'])} a {month_label(increase['period'])}: {dose_display(increase['previous_value'])} → {dose_display(increase['value'])} doses/registros.")
    declines = summary['declines_after_last_peak']
    if declines:
        parts.append('Após o último mês de maior volume, houve redução frente ao mês anterior em ' +
                     ', '.join(month_label(t['period']) for t in declines[:3]) +
                     (' e outros meses.' if len(declines) > 3 else '.'))
    if summary['total_is_partial']:
        parts.append('Há meses indisponíveis; o total soma somente os volumes observados.')
    return ' '.join(parts)


def _plot_dynamics(chart):
    if chart is None:
        return
    baseline = alt.Chart(pd.DataFrame({'zero': [0]})).mark_rule(color=NEUTRAL_REFERENCE).encode(y='zero:Q')
    base = chart.copy()
    base.config = alt.Undefined
    st.altair_chart((base + baseline).configure_axis(labelFontSize=12, titleFontSize=13).configure_view(stroke=None), width='stretch')


def render_monthly(payload, question='', comparison_executor=None):
    from .analytics.percentage import summarize_series
    result = deepcopy(payload['result'])
    result['data']['rows'] = calendar_rows(result)
    rows = result['data']['rows']
    temporal = result['operation'] == 'temporal'
    provenance = result.get('provenance', {})
    canonical = [{'period': row['period'], 'value':
                  Decimal(row.get('value' if temporal else 'doses'))
                  if isinstance(row.get('value' if temporal else 'doses'), str)
                  else row.get('value' if temporal else 'doses'),
                  'observation_status': row.get('observation_status')} for row in rows]
    summary = result['data'].get('summary') or summarize_series(canonical)
    if payload.get('answer'):
        st.markdown(strip_remote_images(payload['answer']))
    st.subheader('Análise mensal')
    st.caption(f"{month_label(rows[0]['period'])} — {month_label(rows[-1]['period'])} · Doses/registros, não pessoas vacinadas")
    origin = provenance.get('source_provenance', provenance)
    if origin.get('missing_partitions'):
        st.caption('A cobertura dos dados é parcial; a série considera apenas os registros disponíveis.')
    with st.expander('Resumo da série'):
        st.write('Total observado' + (' (parcial)' if summary['total_is_partial'] else '') + ': **' + dose_display(summary['observed_total']) + '** registros de vacinação.')
        st.write('Maior volume mensal: **' + dose_display(summary['peak']['value']) + '** em ' + (', '.join(month_label(p) for p in summary['peak']['periods']) or 'período indisponível') + '.')
        greatest = summary['greatest_absolute_changes']
        if greatest:
            st.caption('Maior mudança mensal absoluta: ' + dose_display(greatest[0]['absolute_change']) + ' registros (' + ', '.join(f"{month_label(t['from_period'])} → {month_label(t['period'])}" for t in greatest) + ').')
    st.caption(f"{summary['observed_months']} meses observados · {summary['unavailable_months']} meses indisponíveis")

    st.subheader('Volume mensal')
    chart = monthly_chart(result)
    if chart is not None:
        st.altair_chart(chart, width='stretch')
    else:
        st.info('Não há valores representáveis no gráfico; consulte a tabela exata.')
    missing = [month_label(r['period']) for r in canonical if r['value'] is None]
    if missing:
        st.info('Sem dados: ' + ', '.join(missing) + '. Ausência não significa zero.')

    if temporal:
        st.subheader('Dinâmica mensal')
        order = provenance['order']
        comparison_options = ['Mensal (MoM)', 'Interanual (YoY)']
        comparison = st.selectbox('Base da comparação', comparison_options,
            index=1 if provenance.get('comparison') == 'yoy' else 0,
            key='temporal_comparison_' + provenance.get('source_series_ref', str(rows[0]['period'])) + '_' + provenance.get('comparison', 'mom'))
        st.caption('MoM: mês anterior. YoY: mesmo mês do ano anterior. YoY pode ajudar na leitura sazonal, mas não elimina mudanças de calendário, disponibilidade de dados ou população-alvo.')
        if 'influenza' in (provenance.get('filters', {}).get('vaccine_text') or '').casefold():
            st.caption('Para imunobiológicos sazonais, considere a opção Interanual (YoY); a escolha continua explícita.')
        yoy = comparison == 'Interanual (YoY)'
        yoy_available = any('yoy_pct' in r.get('metrics', {}) for r in rows)
        if yoy and not yoy_available:
            st.info('YoY exige consultar os mesmos meses do ano anterior com os mesmos filtros. Esse histórico será somente referência, fora do intervalo principal.')
            if comparison_executor and st.button('Calcular YoY com referência histórica'):
                try:
                    with st.spinner('Consultando referência histórica e calculando YoY…'):
                        updated = comparison_executor(payload)
                    st.session_state['query_result'] = updated
                    st.rerun()
                except Exception:
                    st.error('Não foi possível consultar a referência interanual. O resultado anterior foi preservado.')
            st.caption('O cálculo atualizará a série principal e consultará a referência, preservando o período e os filtros.')
            # Show primary volumes and details while history has not been requested.
        ready_comparison = not yoy or yoy_available
        percent_available = any('pct_change' in r.get('metrics', {}) for r in rows)
        selection = st.radio('Métrica derivada', ['Variação percentual', 'Diferença absoluta'], horizontal=True) if percent_available else 'Diferença absoluta'
        key = ('yoy_pct' if yoy else 'pct_change') if selection == 'Variação percentual' else ('yoy_delta' if yoy else f'delta_{order}')
        extremes = summary['extreme_increases'] if not yoy else [
            {'from_period': r['metrics']['yoy_pct']['reference_period'], 'period':r['period'],
             'previous_value':r['metrics']['yoy_pct']['reference_value'], 'value':r['value'],
             'absolute_change':r['metrics']['yoy_delta']['value'], 'pct_change':r['metrics']['yoy_pct']['value']}
            for r in rows if r.get('metrics', {}).get('yoy_pct', {}).get('value') is not None
            and Fraction(r['metrics']['yoy_pct']['value']) > 100]
        show_extreme = True
        if key in ('pct_change', 'yoy_pct'):
            st.caption('Variação do volume mensal em %. Não são pontos percentuais.')
            if extremes:
                st.warning('Variações acima de +100% podem resultar de uma base de comparação pequena. Elas são válidas e permanecem exatas no resultado e na tabela. Compare também os volumes em doses.')
                show_extreme = st.checkbox('Mostrar escala percentual completa, incluindo aumentos acima de +100%', value=False)
                if not show_extreme:
                    st.caption('Barra interrompida: valor superior ao limite visual de +100%. O percentual real aparece na anotação e no tooltip; nenhum resultado foi alterado.')
                for transition in extremes:
                    st.write(f"**{month_label(transition['from_period'])} → {month_label(transition['period'])}**: " +
                             f"{dose_display(transition['previous_value'])} → {dose_display(transition['value'])} doses/registros " +
                             f"(diferença: {dose_display(transition['absolute_change'])}; +{percent_display(transition['pct_change'])}%).")
        else:
            st.caption('Diferença YoY: y(t) − y(t-12) · doses' if yoy else f"{LABELS[order]} · {provenance['formula']} · {provenance['units'][key]}")
        unavailable = [month_label(r['period']) for r in rows if r.get('metrics', {}).get(key, {}).get('value') is None]
        if unavailable:
            st.caption('Métrica indisponível: ' + ', '.join(unavailable))
        chart = monthly_chart(result, key, show_extreme=show_extreme) if ready_comparison else None
        if chart is not None:
            _plot_dynamics(chart)
        else:
            st.info('Não há barras calculáveis nesta visão. Consulte os destaques e os detalhes científicos.')

    st.subheader('Interpretação')
    st.write(contextual_summary(summary))
    render_document_sources(payload)
    if temporal and yoy and yoy_available:
        available_yoy = [r for r in rows if r['metrics']['yoy_pct']['value'] is not None]
        if available_yoy:
            latest = available_yoy[-1]
            metric = latest['metrics']['yoy_pct']
            st.write(f"Em {month_label(latest['period'])}, a variação interanual foi {percent_display(metric['value'])}% em relação a {month_label(metric['reference_period'])}.")
    filters = provenance.get('filters', payload.get('plan', {}))
    vaccine_text = filters.get('vaccine_text') or ''
    if ('influenza' in vaccine_text.casefold() and summary.get('increases_before_last_peak')
            and summary['declines_after_last_peak']):
        st.caption('O padrão pode ser compatível com uma dinâmica sazonal de vacinação, mas os dados de doses aplicadas, isoladamente, não permitem atribuir as mudanças à campanha nem confirmar sazonalidade.')
    st.caption('Descrição dos volumes observados; não demonstra causalidade, cobertura vacinal ou significância estatística.')

    with st.expander('Detalhes científicos e tabela exata'):
        table = monthly_table(result)
        display_table = table.rename(columns=lambda column: column.replace(' (DIRECT)', '').replace(' (DERIVED)', ''))
        st.dataframe(display_table, hide_index=True, width='stretch')
        if temporal:
            st.caption(f"Diferença solicitada: {provenance['formula']} · {provenance['units'][f'delta_{provenance['order']}']}")
            st.caption('Uma segunda diferença negativa pode representar crescimento ainda positivo, porém desacelerando.')
        if provenance.get('yoy'):
            reference = provenance['yoy']
            st.caption(f"Referência interanual: {reference['reference_period']['start']} a {reference['reference_period']['end']}, com os mesmos filtros.")
        st.caption('Nulls não são zero; diferenças não atravessam lacunas. Números sem representação segura no navegador permanecem na tabela exata.')
        for warning in result.get('warnings', []):
            if not warning.startswith('Algumas partições mensais não estavam disponíveis:'):
                st.warning(warning)
        st.download_button('Baixar tabela CSV', display_table.to_csv(index=False).encode('utf-8-sig'), 'sus_explorer_mensal.csv', 'text/csv', on_click='ignore')


def render_document_sources(payload):
    if payload.get('sources'):
        with st.expander('Fontes documentais consultadas'):
            for source in payload['sources']:
                label = source['title']
                if source.get('organization'):
                    label += " · " + source['organization']
                if source.get('section'):
                    label += " · " + source['section']
                if source.get('reference'):
                    st.markdown(f"[{label}]({source['reference']})")
                else:
                    st.write(strip_remote_images(label))
                if source.get('excerpt'):
                    st.text(source['excerpt'])  # literal: never interpreted as Markdown


ORIGIN_LABELS = {
    'official_metadata': 'O ZIP de origem conferiu com o tamanho e o ETag do catálogo oficial '
                         '(verificação de consistência, não uma assinatura da fonte).',
    'operator_sha256': 'O SHA-256 do CSV conferiu com o valor informado pelo operador; '
                       'a fonte oficial não publica checksum.',
    'operator_declared': 'Origem declarada pelo operador, não verificada.',
}


def origin_label(origin):
    """What was checked about the source, and that the local files matched their digests."""
    text = ORIGIN_LABELS.get(origin.get('source_origin'), ORIGIN_LABELS['operator_declared'])
    if origin.get('local_integrity') == 'parquet_sha256_verified':
        text += ' Arquivos locais conferidos por SHA-256 antes e depois da leitura.'
    return text


def render_analytic_source(payload):
    plan = payload.get('plan') or {}
    if not plan:
        return
    interval = (f"{plan['start_month']:02d}/{plan['start_year']} a {plan['end_month']:02d}/{plan['end_year']}"
                if all(plan.get(name) is not None for name in ('start_month', 'start_year', 'end_month', 'end_year')) else None)
    basis = 'Data de aplicação' if plan.get('date_basis') == 'application' else 'Competência de publicação'
    # Show the age band the query really used, not the one that was asked for.
    result_provenance = (payload.get('result') or {}).get('provenance') or {}
    age_min, age_max = (result_provenance.get('source_provenance', result_provenance).get('age_filter')
                        or [plan.get('age_min'), plan.get('age_max')])
    filters = [f"{basis}: {plan['month']:02d}/{plan['year']}" if plan.get('month') and plan.get('year') else f"{basis}: {plan['year']}" if plan.get('year') else None,
               f"Período: {interval}" if interval else None,
               f"Abrangência: {plan.get('uf') or 'Brasil'}", "Métrica: doses/registros",
               f"Município: {plan['municipality_name']}" if plan.get('municipality_name') else None,
               f"Vacina: {plan['vaccine_text']}" if plan.get('vaccine_text') else None,
               f"Código da vacina: {plan['vaccine_code']}" if plan.get('vaccine_code') else None,
               f"Sexo: {plan['sex']}" if plan.get('sex') else None,
               f"Idade mínima: {age_min}" if age_min is not None else None,
               f"Idade máxima: {age_max}" if age_max is not None else None,
               f"Agrupamento: {plan['group_by']}" if plan.get('group_by') else None]
    with st.expander('Origem e recorte dos dados'):
        provenance = (payload.get('result') or {}).get('provenance') or {}
        origin = provenance.get('source_provenance', provenance)
        st.write('Registros SI-PNI em arquivos Parquet, consultados com DuckDB. ' + origin_label(origin))
        st.write(' · '.join(item for item in filters if item))
        for item in origin.get('partition_sources') or []:
            st.caption(f"{item['partition']}: CSV SHA-256 {str(item.get('source_sha256'))[:16]}… · "
                       f"Parquet SHA-256 {str(item.get('parquet_sha256'))[:16]}…")
        if origin.get('missing_partitions'):
            st.write('Cobertura parcial: faltam dados publicados para parte do período ou das UFs consultadas.')


def render_result(payload, question='', comparison_executor=None):
    result = payload.get('result') or {}
    operation = result.get('operation')
    if operation in ('timeseries', 'temporal') and result.get('data', {}).get('rows'):
        render_monthly(payload, question, comparison_executor)
        render_analytic_source(payload)
        return
    data = result.get('data', {})
    plan = payload.get('plan') or {}
    if operation == 'count':
        answer = (count_answer(plan, data, result.get('provenance')) if plan.get('operation') == 'count'
                  and payload.get('intent') != 'hybrid' else payload.get('answer') or 'Resultado indisponível.')
        st.markdown(strip_remote_images(answer))
    elif operation == 'group' and data.get('rows'):
        rows = data['rows']
        labels = [str(row.get('official_display') or row.get('value') or row.get('code') or row.get('display') or '—') for row in rows]
        frame = pd.DataFrame({'Grupo': labels, 'Registros de vacinação': [chart_number(row['count']) for row in rows]})
        answer = (group_answer(plan, data, result.get('provenance')) if plan.get('operation') == 'group'
                  and payload.get('intent') != 'hybrid' else payload.get('answer'))
        if answer:
            st.markdown(strip_remote_images(answer))
        st.subheader('Registros por grupo')
        st.altair_chart(alt.Chart(frame).mark_bar(color=PROVENANCE_STYLES['DIRECT']['color']).encode(
            x='Registros de vacinação:Q', y=alt.Y('Grupo:N', sort='-x'), tooltip=['Grupo', 'Registros de vacinação']), width='stretch')
        table_rows = []
        for label, row in zip(labels, rows):
            entry = {'Grupo': label, 'Registros de vacinação':
                     number(row['count']) if row.get('count') is not None else row.get('count_display') or 'valor suprimido'}
            if row.get('definition') and row.get('definition_source') and not row.get('conflict'):
                entry['Definição'] = row['definition']
                entry['Fonte da definição'] = row['definition_source']
            table_rows.append(entry)
        st.dataframe(pd.DataFrame(table_rows), hide_index=True, width='stretch')
    elif operation == 'latency':
        st.subheader('Latência operacional em dias')
        columns = st.columns(3)
        for column, key, label in zip(columns, ('median_days', 'p90_days', 'p95_days'),
                                      ('Mediana', 'P90', 'P95')):
            value = data.get(key)
            column.metric(label, number(value) if value is not None else '—')
        st.caption(f"Registros válidos: {data.get('count_display') if data.get('suppressed') else number(data.get('n_valid'))}")
    if operation not in ('count', 'group', 'latency') and payload.get('answer'):
        st.markdown(strip_remote_images(payload['answer']))
    render_document_sources(payload)
    provenance = result.get('provenance') or {}
    origin = provenance.get('source_provenance', provenance)
    if origin.get('missing_partitions'):
        st.caption('A cobertura dos dados é parcial; o total considera apenas os registros disponíveis.')
    for warning in result.get('warnings', []):
        if not warning.startswith('Algumas partições mensais não estavam disponíveis:'):
            st.warning(warning)
    render_analytic_source(payload)
