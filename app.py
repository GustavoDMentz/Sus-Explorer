from __future__ import annotations

import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from uuid import uuid4
import pandas as pd
import streamlit as st
from sus_explorer.service import SUSExplorer
from sus_explorer.schemas import QueryPlan
from copy import deepcopy
from sus_explorer.rag import INSUFFICIENT_CONTEXT
from sus_explorer.streamlit_views import origin_label, render_result, render_document_sources
from sus_explorer.streamlit_ui import (install_app_shell, metric_card, query_loading, service_guidance,
                                      status_message)
from sus_explorer.availability import inspect_availability, published_partitions, LOCAL_ACQUIRED
from sus_explorer.data.csv_source import UFS
from sus_explorer.data.persistence.database import connect_reader
from sus_explorer.text_safety import strip_remote_images
from sus_explorer.rate_limit import allow_query
from sus_explorer.streamlit_auth import logout_button, require_access
from sus_explorer import __version__
from sus_explorer.lexicon import MONTH_NAMES, UF_NAMES
from sus_explorer.structured_query import AGE_BANDS, DATE_BASES, GROUPS, OPERATIONS, SEXES, build_plan

st.set_page_config(page_title='SUS Explorer', page_icon='◈', layout='wide',
                   initial_sidebar_state='expanded')
install_app_shell()
ACCESS = require_access()  # nothing below runs, and no data is read, without access
logout_button()


def get_explorer():
    """Return the application service configured for this session."""
    explorer = st.session_state.get('local_explorer')
    if explorer is None:
        raise RuntimeError('O serviço de consulta não está disponível.')
    return explorer


def configure_local_ai():
    if st.session_state.get('local_explorer') is None:
        try:
            st.session_state['local_explorer'] = SUSExplorer()
        except Exception:
            st.sidebar.error('Não foi possível iniciar o serviço de consulta. Tente novamente em instantes.')


def display_datetime(value):
    """Render database/catalogue timestamps for people, never as raw ISO/UTC."""
    if value is None:
        return '—'
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.astimezone(ZoneInfo('America/Sao_Paulo')).strftime('%d/%m/%Y %H:%M') + ' (horário de Brasília)'
    except (TypeError, ValueError):
        return '—'


def display_bytes(value):
    if not isinstance(value, int) or value < 0:
        return '—'
    return f'{value / (1024 ** 3):.2f} GiB'


def begin_query():
    """Start a new visual query generation before its synchronous work begins."""
    question = str(st.session_state.get('query_question') or '').strip()
    st.session_state.pop('query_result', None)
    st.session_state.pop('query_error', None)
    st.session_state.pop('query_input_message', None)
    st.session_state.pop('analytical_versions', None)
    st.session_state.pop('result_question', None)

    if not question:
        st.session_state['query_state'] = 'initial'
        st.session_state['query_input_message'] = 'Digite uma pergunta para consultar.'
        st.session_state.pop('pending_query', None)
        return

    if not allow_query(ACCESS['user']):
        st.session_state['query_state'] = 'initial'
        st.session_state['query_input_message'] = 'Muitas consultas em pouco tempo. Aguarde um minuto.'
        st.session_state.pop('pending_query', None)
        return

    generation = str(uuid4())
    st.session_state['active_query_generation'] = generation
    st.session_state['pending_query'] = {'generation': generation, 'question': question}
    st.session_state['query_state'] = 'processing'


def visual_state_for(payload):
    """Map one service payload to one mutually exclusive result-area state."""
    if payload.get('failure'):
        return 'failed'
    if payload.get('needs_clarification'):
        return 'clarification_required'
    if payload.get('answer') == INSUFFICIENT_CONTEXT:
        return 'evidence_insufficient'
    return 'complete'


def remember_query(question, payload):
    """Keep a small, session-only list; never write questions to PostgreSQL."""
    if payload.get('needs_clarification') or not payload.get('result'):
        return
    entries = st.session_state.setdefault('session_query_history', [])
    entries.insert(0, {
        'question': question,
        'query_id': payload.get('query_id'),
        'operation': (payload.get('plan') or {}).get('operation', '—'),
        'result': deepcopy(payload),
    })
    del entries[20:]


def execute_yoy_comparison(payload):
    updated = deepcopy(payload)
    plan_data = deepcopy(payload['plan'])
    temporal = plan_data.get('temporal_analysis') or {'order':1}
    plan_data.update(operation='temporal', temporal_analysis=temporal | {'comparison':'yoy'})
    plan = QueryPlan.model_validate(plan_data)
    query_id = uuid4()
    started = time.perf_counter()
    try:
        result = get_explorer().pni.execute(plan)
    except Exception:
        if os.getenv('POSTGRES_HISTORY_ENABLED') == '1':
            get_explorer()._record_history(
                query_id, plan, None, 'FAILED', int((time.perf_counter() - started) * 1000)
            )
        raise
    version_info = get_explorer()._observe_result(plan, result)
    updated['version_history'] = version_info if isinstance(version_info, dict) else {'status': 'disabled'}
    updated['result'] = result.model_dump()
    updated['plan'] = plan.model_dump()
    updated['answer'] = None  # do not reuse an explanation of a different comparison
    updated['query_id'] = str(query_id)
    updated['history_status'] = (
        get_explorer()._record_history(
            query_id, plan, result, 'SUCCESS', int((time.perf_counter() - started) * 1000)
        ) if os.getenv('POSTGRES_HISTORY_ENABLED') == '1' else 'disabled'
    )
    return updated


configure_local_ai()
try:
    publications = published_partitions(connect_db=connect_reader)
except Exception:
    publications = None
latest_period = max(((item['year'], item['month']) for item in publications.values()), default=None) if publications is not None else None
latest_year = latest_period[0] if latest_period else None
available_months = ({item['month'] for item in publications.values() if item['year'] == latest_year}
                    if latest_year else set())
available_ufs = {item['uf'] for item in publications.values()} if publications is not None else set()
latest_ufs = ({item['uf'] for item in publications.values()
               if (item['year'], item['month']) == latest_period} if latest_period else set())
period_label = (f'{MONTH_NAMES[latest_period[1] - 1].capitalize()} de {latest_period[0]}'
                if latest_period else '—')
competence_value = f'{len(available_months)} de 12' if publications is not None else '—'
doses_value = f"{sum(item['rows'] for item in publications.values()):,}".replace(',', '.') if publications is not None else '—'
coverage_value = f'{len(available_ufs)} de {len(UFS)}' if publications is not None else '—'

with st.sidebar:
    st.markdown('<div class="sidebar-identity"><div class="sidebar-brand">◈ <span>SUS Explorer</span></div><div class="sidebar-tagline">Inteligência verificável para dados públicos de vacinação</div></div>', unsafe_allow_html=True)
    st.caption(f'Versão {__version__}')
    st.markdown('<div class="sidebar-section-label">NAVEGAÇÃO</div>', unsafe_allow_html=True)
    navigation = (
        ('Explorar', ':material/home:', 'nav_explore'),
        ('Histórico', ':material/history:', 'nav_history'),
        ('Disponibilidade', ':material/database:', 'nav_availability'),
        ('Fontes e diagnóstico', ':material/description:', 'nav_sources'),
    )
    active_section = st.session_state.get('active_section', 'Explorar')
    for label, icon, key in navigation:
        if st.button(label, icon=icon, key=key, use_container_width=True,
                     type='primary' if active_section == label else 'secondary'):
            st.session_state['active_section'] = label
            st.rerun()
    with st.expander('Sessão'):
        st.checkbox('Guardar histórico nesta sessão', value=True, key='session_history_enabled',
                    help='Até 20 consultas nesta janela do navegador.')

if active_section == 'Explorar':
    st.markdown('<div class="hero"><h1>Converse com os dados do SUS</h1><p>Explore dados de vacinação, compare indicadores e obtenha respostas fundamentadas em registros oficiais do SUS.</p></div>', unsafe_allow_html=True)
    overview = st.columns(4)
    with overview[0]: metric_card('Meses disponíveis', competence_value, f'Em {latest_year}' if latest_year else '', theme='blue', icon='calendar_month')
    with overview[1]: metric_card('Última competência', period_label, 'Mês mais recente com dados', theme='green', icon='event_available')
    with overview[2]: metric_card('Doses registradas', doses_value, 'Total na base disponível', theme='violet', icon='vaccines')
    with overview[3]: metric_card('Cobertura geográfica', coverage_value, 'Unidades da Federação', theme='orange', icon='location_on')

    current_payload = st.session_state.get('query_result') or {}
    conversation = st.session_state.get('conversation_messages', [])
    current_is_last = (conversation and current_payload and
                       conversation[-1]['question'] == st.session_state.get('result_question') and
                       conversation[-1]['result'] == current_payload)
    for entry in conversation[:-1] if current_is_last else conversation:
        with st.chat_message('user', avatar=':material/person:'):
            st.write(entry['question'])
        with st.chat_message('assistant', avatar=':material/auto_awesome:'):
            previous = entry['result']
            previous_answer = (previous.get('clarification_question') if previous.get('needs_clarification')
                               else (previous.get('failure') or {}).get('message') or previous.get('answer'))
            if previous.get('result'):
                render_result(previous, entry['question'])
            else:
                st.markdown(strip_remote_images(previous_answer) if previous_answer else 'Consulte o resultado acima.')
                render_document_sources(previous)

    # This is the only place where the current query can render. Replacing this
    # placeholder clears all previous response deltas before synchronous work.
    result_area = st.empty()
    pending_query = st.session_state.get('pending_query')
    if st.session_state.get('query_state') == 'processing' and pending_query:
        generation = pending_query['generation']
        pending_question = pending_query['question']
        try:
            with result_area.container():
                with st.chat_message('user', avatar=':material/person:'):
                    st.write(pending_question)
                with st.chat_message('assistant', avatar=':material/auto_awesome:'):
                    query_loading()
            explorer = get_explorer()
            explorer.llm.deterministic_enabled = True
            context = st.session_state.get('conversation_context')
            if pending_query.get('plan'):
                # Filter form: the plan is complete and no model is used.
                payload = explorer.ask(pending_question,
                                       structured_plan=QueryPlan.model_validate(pending_query['plan']))
            else:
                payload = explorer.ask(pending_question, context=context) if context else explorer.ask(pending_question)
            if st.session_state.get('active_query_generation') == generation:
                st.session_state['query_result'] = payload
                st.session_state['result_question'] = pending_question
                st.session_state['query_state'] = visual_state_for(payload)
                st.session_state.pop('pending_query', None)
                messages = st.session_state.setdefault('conversation_messages', [])
                messages.append({'question': pending_question, 'result': deepcopy(payload)})
                del messages[:-30]  # memória da sessão limitada
                plan = payload.get('plan') or {}
                if plan.get('operation') == 'document':
                    st.session_state.pop('conversation_context', None)
                elif plan.get('operation') in {'count', 'group', 'timeseries', 'temporal', 'latency'}:
                    st.session_state['conversation_context'] = {
                        'intent': payload.get('intent') or 'analytic', 'plan': deepcopy(plan),
                        'pending': list(payload.get('missing_internal') or []),
                        'question': (context.get('question') if context and payload.get('planner_source') == 'conversation_refinement'
                                     else pending_question),
                    }
                else:
                    st.session_state.pop('conversation_context', None)
                if st.session_state.get('session_history_enabled', True):
                    remember_query(pending_question, payload)
        except ValueError as exc:
            if st.session_state.get('active_query_generation') == generation:
                st.session_state['query_state'] = 'failed'
                st.session_state['result_question'] = pending_question
                st.session_state.query_error = ('Pergunta inválida: escreva um texto de até 1000 caracteres.'
                                                if str(exc).startswith('Question') else 'Não foi possível concluir a consulta. Tente novamente.')
                st.session_state.pop('pending_query', None)
        except Exception:
            if st.session_state.get('active_query_generation') == generation:
                st.session_state['query_state'] = 'failed'
                st.session_state['result_question'] = pending_question
                st.session_state.query_error = 'Não foi possível concluir a consulta. Tente novamente.'
                st.session_state.pop('pending_query', None)
        if st.session_state.get('active_query_generation') == generation:
            st.rerun()

    with result_area.container():
        if st.session_state.get('query_input_message'):
            st.warning(st.session_state.query_input_message)
        elif st.session_state.get('query_error'):
            with st.chat_message('user', avatar=':material/person:'):
                st.write(st.session_state.get('result_question', ''))
            with st.chat_message('assistant', avatar=':material/auto_awesome:'):
                st.error(st.session_state.query_error)

        payload = st.session_state.get('query_result')
        if payload:
            state, state_label = status_message(payload)
            if state == 'service':
                st.info(f'**{state_label}** {service_guidance(payload)}')
            current_question = st.session_state.get('result_question', '')
            if current_question:
                with st.chat_message('user', avatar=':material/person:'):
                    st.write(current_question)
            if payload.get('failure'):
                failure = payload['failure']
                with st.chat_message('assistant', avatar=':material/auto_awesome:'):
                    st.error(failure.get('message', 'A consulta não pôde ser concluída.'))
            elif payload.get('needs_clarification'):
                with st.chat_message('assistant', avatar=':material/auto_awesome:'):
                    st.warning(strip_remote_images(payload.get('clarification_question') or 'Informe os parâmetros ausentes.'))
            elif payload.get('result'):
                if payload.get('history_status') == 'unavailable':
                    st.warning('A consulta foi concluída, mas não foi possível registrar no histórico.')
                vh = payload.get('version_history') or {}
                if vh.get('status') == 'saved':
                    st.caption('Resultado verificado ' + ('com alteração desde a última observação.' if vh.get('changed') else 'sem alteração desde a última observação.'))
                elif vh.get('status') == 'unavailable':
                    st.warning('Consulta concluída, mas não foi possível salvar o histórico analítico.')
                with st.chat_message('assistant', avatar=':material/auto_awesome:'):
                    render_result(payload, st.session_state.get('result_question', ''), execute_yoy_comparison)
            elif payload.get('answer'):
                with st.chat_message('assistant', avatar=':material/auto_awesome:'):
                    st.markdown(strip_remote_images(payload['answer']))
                    render_document_sources(payload)

    if (not st.session_state.get('query_result') and not st.session_state.get('pending_query')
            and not st.session_state.get('session_query_history') and latest_period and latest_ufs):
        suggested_uf = 'RS' if 'RS' in latest_ufs else sorted(latest_ufs)[0]
        month_name = MONTH_NAMES[latest_period[1] - 1]
        period_text = f'{month_name} de {latest_period[0]}'
        suggestions = [
            (f'{month_name.capitalize()}/{latest_period[0]}', f'Quantas doses foram aplicadas no {suggested_uf} em {period_text}?'),
            ('Brasil', f'Quantas doses foram aplicadas no Brasil em {period_text}?'),
            ('Vacinas', f'Quais foram as vacinas mais aplicadas no {suggested_uf} em {period_text}?'),
        ]
        st.markdown('<div class="section-label suggestions-label">SUGESTÕES COM DADOS DISPONÍVEIS</div>', unsafe_allow_html=True)
        suggestion_cols = st.columns(len(suggestions))
        for index, (label, example) in enumerate(suggestions):
            if suggestion_cols[index].button(f'{label}  ›', key=f'example_query_{index}', use_container_width=True):
                st.session_state['query_question'] = example
                begin_query()
                st.rerun()

    published_periods = sorted({(item['year'], item['month']) for item in (publications or {}).values()})
    if published_periods:
        with st.expander('Consultar por filtros (funciona sem IA)'):
            with st.form('structured_query'):
                first, second = st.columns(2)
                operation = first.selectbox('O que calcular', list(OPERATIONS), format_func=OPERATIONS.get)
                group_by = second.selectbox('Agrupar por (em "Doses por grupo")', list(GROUPS),
                                            format_func=GROUPS.get)
                uf_choice = st.selectbox('Local', [None, *UF_NAMES],
                                         format_func=lambda code: 'Brasil (todas as UFs)' if code is None
                                         else f'{UF_NAMES[code]} ({code})')
                month_label = lambda period: f'{MONTH_NAMES[period[1] - 1]} de {period[0]}'
                first, second = st.columns(2)
                start = first.selectbox('De', published_periods, index=len(published_periods) - 1,
                                        format_func=month_label)
                end = second.selectbox('Até', published_periods, index=len(published_periods) - 1,
                                       format_func=month_label)
                vaccine = st.text_input('Vacina (opcional, nome ou sigla)', max_chars=64)
                first, second, third = st.columns(3)
                sex = first.selectbox('Sexo', list(SEXES))
                age_band = second.selectbox('Faixa etária', list(AGE_BANDS))
                basis = third.selectbox('Contar pela', list(DATE_BASES), format_func=DATE_BASES.get)
                submitted = st.form_submit_button('Consultar')
            if submitted:
                try:
                    structured, description = build_plan(
                        operation=operation, start=start, end=end, uf=uf_choice, vaccine_text=vaccine,
                        sex=sex, age_band=age_band, group_by=group_by, date_basis=basis)
                except ValueError as exc:
                    st.warning(str(exc))
                else:
                    st.session_state['query_question'] = description
                    begin_query()
                    if st.session_state.get('pending_query'):
                        st.session_state['pending_query']['plan'] = structured.model_dump()
                    st.rerun()

    chat_question = st.chat_input('Pergunte sobre doses, período e localidade disponíveis', key='chat_question',
                                  max_chars=1000)
    if chat_question:
        st.session_state['query_question'] = chat_question
        begin_query()
        st.rerun()

if active_section == 'Histórico':
    st.subheader('Histórico desta sessão')
    st.caption('Consultas mantidas somente nesta sessão do navegador.')
    if st.button('Limpar histórico da sessão', key='clear_session_history'):
        st.session_state.pop('session_query_history', None)
        st.session_state.pop('conversation_messages', None)
        st.session_state.pop('conversation_context', None)
        st.session_state.pop('query_result', None)
        st.rerun()
    entries = st.session_state.get('session_query_history', [])
    if not entries:
        st.info('Nenhuma consulta registrada nesta sessão.')
    else:
        for i, entry in enumerate(entries):
            with st.expander(f"{entry['operation']} · {entry['question'][:100]}", expanded=False):
                st.caption('Identificador: ' + str(entry.get('query_id') or '—'))
                if st.button('Abrir resultado', key=f'open_session_query_{i}'):
                    st.session_state['query_result'] = deepcopy(entry['result'])
                    st.session_state['result_question'] = entry['question']
                    st.session_state.pop('query_error', None)
                    st.session_state['active_section'] = 'Explorar'
                    st.rerun()

if active_section == 'Disponibilidade':
    st.subheader('Disponibilidade dos dados')
    st.caption('Consulte as competências reconciliadas e publicadas no armazenamento local.')
    if publications is None:
        st.error('Não foi possível consultar a disponibilidade local agora. Tente novamente.')
    else:
        st.caption(f'{competence_value} competências em {latest_year} · {coverage_value} UFs com dados' if latest_year else 'Nenhuma competência local disponível.')
    st.caption('Apenas resultados agregados chegam ao modelo de linguagem. Contagens muito pequenas são suprimidas antes da apresentação.')
    st.caption('A verificação local não acessa fontes remotas. Atualize a fonte oficial somente quando desejar consultar os metadados publicados.')
    uf_options = sorted(UFS)
    preferred_uf = 'RS' if 'RS' in available_ufs else sorted(available_ufs)[0] if available_ufs else uf_options[0]
    catalog_uf = st.selectbox('UF', uf_options, index=uf_options.index(preferred_uf), key='catalog_uf')
    catalog_year = st.number_input('Ano', min_value=2000, max_value=2100,
                                   value=latest_year or datetime.now().year, step=1, key='catalog_year')
    check_local, refresh_remote = st.columns(2)
    if check_local.button('Verificar disponibilidade local', key='catalog_check'):
        try:
            with st.spinner('Consultando a disponibilidade local…'):
                st.session_state['catalog_result'] = inspect_availability(
                    uf=catalog_uf, year=int(catalog_year), connect_db=connect_reader,
                    publications=publications)
        except Exception:
            st.session_state.pop('catalog_result', None)
            st.error('Não foi possível consultar a disponibilidade local agora. Tente novamente.')
    if ACCESS['role'] != 'admin':
        refresh_remote.caption('Atualizar a fonte oficial exige perfil de administrador.')
    elif refresh_remote.button('Atualizar fonte oficial', key='catalog_refresh_remote'):
        try:
            from sus_explorer.availability import refresh_official_catalogue
            with st.spinner('Consultando metadados publicados na fonte oficial…'):
                manifest = refresh_official_catalogue(int(catalog_year))
                st.session_state['catalog_result'] = inspect_availability(
                    uf=catalog_uf, year=int(catalog_year), connect_db=connect_reader,
                    catalogue=lambda _years: manifest, publications=publications)
        except Exception:
            st.error('Não foi possível atualizar a fonte oficial agora. A disponibilidade local não foi alterada.')
    catalog = st.session_state.get('catalog_result')
    if catalog:
        if (catalog['uf'], catalog['year']) != (catalog_uf, int(catalog_year)):
            st.info('UF ou ano alterado. Atualize a disponibilidade para consultar a seleção atual.')
        else:
            st.caption('Verificado em ' + display_datetime(catalog['checked_at']))
            visible_rows = []
            for row in catalog['rows']:
                visible_rows.append({
                    'Período': row['Período'],
                    'Disponibilidade local': row['Disponibilidade local'],
                    'Fonte oficial': row['Fonte oficial'] if catalog['remote_checked'] else 'Não consultada',
                    # Coluna sempre textual: misturar int e '—' quebra a conversão Arrow.
                    'Registros locais': str(row['Registros locais']) if row['Registros locais'] is not None else '—',
                    'Última atualização': display_datetime(row['Última atualização']),
                    'Tamanho do recurso': display_bytes(row['Tamanho do recurso']),
                    'Revisão da fonte': (row.get('Revisão da fonte') or '—') if catalog['remote_checked'] else 'Não consultada',
                })
            st.dataframe(pd.DataFrame(visible_rows), hide_index=True, width='stretch')
            if catalog['remote_checked']:
                st.caption('Fonte oficial verificada em ' + display_datetime(catalog['remote_checked_at']) + '. '
                           'Um recurso nacional acessível não comprova integridade, cobertura de uma UF ou reconciliação local.')
            else:
                st.caption('A fonte oficial ainda não foi consultada nesta seleção. A disponibilidade local continua válida mesmo quando a fonte remota não está acessível.')
            if any(row['Disponibilidade local'] != LOCAL_ACQUIRED for row in catalog['rows']):
                st.warning('Períodos sem dados reconciliados não representam zero doses.')


if active_section == 'Fontes e diagnóstico':
    st.subheader('Origem da consulta atual')
    payload = st.session_state.get('query_result')
    result = payload.get('result') if payload else None
    if not result:
        st.info('Execute uma consulta para ver a fonte, o período e os filtros aplicados.')
    else:
        provenance = result.get('provenance') or {}
        origin = provenance.get('source_provenance', provenance)
        executor = origin.get('executor', 'duckdb')
        columns = st.columns(3)
        columns[0].write('**Fonte**')
        columns[0].write('Registros SI-PNI importados pelo operador' if executor == 'duckdb' else 'Origem não verificada')
        columns[0].caption(origin_label(origin))
        columns[1].write('**Período**')
        columns[1].write(str(origin.get('period') or '—'))
        columns[2].write('**Cobertura dos dados**')
        columns[2].write('Completa' if not origin.get('missing_partitions') else 'Incompleta')
        st.caption('Doses/registros representam eventos de vacinação, não indivíduos únicos ou cobertura vacinal.')
        if origin.get('missing_partitions'):
            st.warning('Há períodos sem registros completos; o resultado pode estar incompleto.')
        if payload.get('history_status') == 'saved':
            st.caption('A consulta foi registrada no histórico analítico.')
