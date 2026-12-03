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
from sus_explorer.streamlit_views import render_result
from sus_explorer.text_safety import strip_remote_images

st.set_page_config(page_title='SUS Explorer', page_icon='💉', layout='wide',
                   initial_sidebar_state='expanded')
st.title('SUS Explorer')
st.caption('Dados públicos de vacinação · consultas verificáveis em doses e registros')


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
    st.session_state.pop('acquisition_estimate', None)
    st.session_state.pop('result_question', None)

    if not question:
        st.session_state['query_state'] = 'initial'
        st.session_state['query_input_message'] = 'Digite uma pergunta para consultar.'
        st.session_state.pop('pending_query', None)
        return

    generation = str(uuid4())
    st.session_state['active_query_generation'] = generation
    st.session_state['pending_query'] = {'generation': generation, 'question': question}
    st.session_state['query_state'] = 'processing'


def visual_state_for(payload):
    """Map one service payload to one mutually exclusive result-area state."""
    if payload.get('failure'):
        return 'acquisition_required' if payload.get('acquisition') else 'failed'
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

with st.sidebar:
    st.header('Como consultar')
    st.write('Pergunte por período, localidade, vacina ou distribuição. Selecione um exemplo para preencher a pergunta.')
    examples = [
        'Quantas doses foram aplicadas no Rio Grande do Sul em 2023?',
        'Quais foram as cinco vacinas mais aplicadas em Porto Alegre em 2025?',
        'Quantas doses contra influenza foram aplicadas em Canoas em 2025?',
        'Compare o número de doses aplicadas no RS em 2022 e 2023.',
        'Qual foi a variação mensal das doses no RS de janeiro a junho de 2026?',
    ]
    for index, example in enumerate(examples):
        if st.button(example, key=f'example_query_{index}', use_container_width=True):
            st.session_state['query_question'] = example
    with st.expander('Recursos desta sessão'):
        st.checkbox('Guardar histórico nesta sessão', value=True, key='session_history_enabled', help='Até 20 consultas nesta janela do navegador.')

explorer_tab, history_tab, catalog_tab, sources_tab = st.tabs(
    ['Explorador de dados', 'Histórico', 'Disponibilidade dos dados', 'Fontes e proveniência']
)

with explorer_tab:
    st.info('**Resultados verificáveis**  \nAs respostas utilizam registros oficiais e informam as fontes e os períodos analisados. '
            'Os resultados são agregados: doses e registros não representam pessoas únicas.')
    with st.form('query_form'):
        question = st.text_area('Sua pergunta', key='query_question', max_chars=1000,
                                placeholder='Qual foi a variação mensal das doses no RS de janeiro a junho de 2026?')
        st.form_submit_button('Explorar', type='primary', on_click=begin_query)

    # This is the only place where the current query can render. Replacing this
    # placeholder clears all previous response deltas before synchronous work.
    result_area = st.empty()
    pending_query = st.session_state.get('pending_query')
    if st.session_state.get('query_state') == 'processing' and pending_query:
        generation = pending_query['generation']
        pending_question = pending_query['question']
        try:
            with result_area.container():
                with st.spinner('Consultando os dados e preparando o resultado...', show_time=False):
                    explorer = get_explorer()
                    explorer.llm.deterministic_enabled = True
                    payload = explorer.ask(pending_question)
            if st.session_state.get('active_query_generation') == generation:
                st.session_state['query_result'] = payload
                st.session_state['result_question'] = pending_question
                st.session_state['query_state'] = visual_state_for(payload)
                st.session_state.pop('pending_query', None)
                if st.session_state.get('session_history_enabled', True):
                    remember_query(pending_question, payload)
        except ValueError as exc:
            if st.session_state.get('active_query_generation') == generation:
                st.session_state['query_state'] = 'failed'
                st.session_state.query_error = ('Pergunta inválida: escreva um texto de até 1000 caracteres.'
                                                if str(exc).startswith('Question') else 'Não foi possível concluir a consulta. Tente novamente.')
                st.session_state.pop('pending_query', None)
        except Exception:
            if st.session_state.get('active_query_generation') == generation:
                st.session_state['query_state'] = 'failed'
                st.session_state.query_error = 'Não foi possível concluir a consulta. Tente novamente.'
                st.session_state.pop('pending_query', None)
        if st.session_state.get('active_query_generation') == generation:
            st.rerun()

    with result_area.container():
        if st.session_state.get('query_input_message'):
            st.warning(st.session_state.query_input_message)
        elif st.session_state.get('query_error'):
            st.error(st.session_state.query_error)

        payload = st.session_state.get('query_result')
        if payload:
            if payload.get('failure'):
                failure = payload['failure']
                if acquisition := payload.get('acquisition'):
                    from sus_explorer.acquisition_presentation import describe_partitions
                    st.warning('Os dados oficiais necessários ainda não estão disponíveis para esta consulta.')
                    st.write('Faltam registros de: ' + describe_partitions(acquisition.get('partitions', [])))
                    if st.button('Verificar tamanho do download', key='estimate_acquisition'):
                        try:
                            from sus_explorer.acquisition import estimate_acquisition
                            st.session_state['acquisition_estimate'] = estimate_acquisition(acquisition.get('partitions', []))
                        except Exception:
                            st.error('Não foi possível consultar o catálogo oficial agora. Nenhum download foi iniciado.')
                    if estimate := st.session_state.get('acquisition_estimate'):
                        total = estimate.get('known_compressed_bytes', 0)
                        staging = estimate.get('minimum_staging_bytes', 0)
                        st.caption('Volume estimado para download: ' + f'{total / (1024 ** 3):.2f} GiB' +
                                   ' · espaço necessário: ' + f'{staging / (1024 ** 3):.2f} GiB')
                        estimate_rows = [{"Período": describe_partitions([row["partition"]]),
                                          "Disponível": "Sim" if row.get("available") else "Não",
                                          "Tamanho estimado": row.get("compressed_bytes")}
                                         for row in estimate.get('rows', [])]
                        st.dataframe(pd.DataFrame(estimate_rows), hide_index=True, width='stretch')
                    authorize_key = 'authorize_acquisition_' + str(payload.get('query_id', 'current'))
                    if st.checkbox('Autorizo o download dos dados oficiais.', key=authorize_key):
                        if st.button('Obter dados oficiais', key='queue_' + authorize_key):
                            estimate = st.session_state.get('acquisition_estimate') or {}
                            expected = sorted(acquisition.get('partitions', []))
                            if estimate.get('partitions') != expected or estimate.get('catalog_errors') or any(
                                    not row.get('available') for row in estimate.get('rows', [])):
                                st.warning('Verifique uma estimativa oficial completa antes de enfileirar. Nenhum download foi iniciado.')
                            else:
                                try:
                                    from sus_explorer.acquisition_jobs import create_job
                                    create_job(expected)
                                    st.success('Solicitação registrada. Aguardando processamento.')
                                except Exception:
                                    st.error('Não foi possível registrar a solicitação. Nenhum download foi iniciado.')
                else:
                    st.error(failure.get('message', 'A consulta não pôde ser concluída.'))
            elif payload.get('needs_clarification'):
                st.warning(strip_remote_images(payload.get('clarification_question') or 'Informe os parâmetros ausentes.'))
            elif payload.get('result'):
                if payload.get('history_status') == 'unavailable':
                    st.warning('A consulta foi concluída, mas não foi possível registrar no histórico.')
                vh = payload.get('version_history') or {}
                if vh.get('status') == 'saved':
                    st.caption('Resultado verificado ' + ('com alteração desde a última observação.' if vh.get('changed') else 'sem alteração desde a última observação.'))
                elif vh.get('status') == 'unavailable':
                    st.warning('Consulta concluída, mas não foi possível salvar o histórico analítico.')
                render_result(payload, st.session_state.get('result_question', ''), execute_yoy_comparison)
            elif payload.get('answer'):
                st.subheader('Resposta')
                st.write(strip_remote_images(payload['answer']))
                if payload.get('sources'):
                    with st.expander('Fontes documentais consultadas'):
                        seen_sources = set()
                        for source in payload['sources']:
                            key = (source.get('title'), source.get('reference'))
                            if key in seen_sources:
                                continue
                            seen_sources.add(key)
                            label = source.get('title') or 'Documento oficial'
                            organization = source.get('organization') or 'Órgão não informado'
                            section = source.get('section')
                            article = f" · {section}" if section else ''
                            if source.get('reference'):
                                st.markdown(f"[{label}]({source['reference']}) · {organization}{article}")
                            else:
                                st.write(strip_remote_images(f"{label} · {organization}{article}"))

with history_tab:
    st.subheader('Histórico desta sessão')
    st.caption('Consultas mantidas somente nesta sessão do navegador.')
    if st.button('Limpar histórico da sessão', key='clear_session_history'):
        st.session_state.pop('session_query_history', None)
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
                    st.info('Resultado restaurado. Abra a aba Explorador de dados para visualizá-lo.')

with catalog_tab:
    st.subheader('Disponibilidade dos dados')
    st.caption('Consulte a disponibilidade dos registros oficiais e gerencie os dados necessários para suas análises.')
    st.caption('A verificação local não acessa fontes remotas. Atualize a fonte oficial somente quando desejar consultar os metadados publicados.')
    catalog_uf = st.selectbox('UF', [
        'AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA', 'MT',
        'MS', 'MG', 'PA', 'PB', 'PR', 'PE', 'PI', 'RJ', 'RN', 'RS',
        'RO', 'RR', 'SC', 'SP', 'SE', 'TO',
    ], index=20, key='catalog_uf')
    catalog_year = st.number_input('Ano', min_value=2000, max_value=2100,
                                   value=2026, step=1, key='catalog_year')
    check_local, refresh_remote = st.columns(2)
    if check_local.button('Verificar disponibilidade local', key='catalog_check'):
        try:
            from sus_explorer.availability import inspect_availability
            from sus_explorer.data.persistence.database import connect_reader
            with st.spinner('Consultando a disponibilidade local…'):
                st.session_state['catalog_result'] = inspect_availability(
                    uf=catalog_uf, year=int(catalog_year), connect_db=connect_reader)
        except Exception:
            st.session_state.pop('catalog_result', None)
            st.error('Não foi possível consultar a disponibilidade local agora. Tente novamente.')
    if refresh_remote.button('Atualizar fonte oficial', key='catalog_refresh_remote'):
        try:
            from sus_explorer.availability import inspect_availability, refresh_official_catalogue
            from sus_explorer.data.persistence.database import connect_reader
            with st.spinner('Consultando metadados publicados na fonte oficial…'):
                manifest = refresh_official_catalogue(int(catalog_year))
                st.session_state['catalog_result'] = inspect_availability(
                    uf=catalog_uf, year=int(catalog_year), connect_db=connect_reader,
                    catalogue=lambda _years: manifest)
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
                    'Consulta remota': row['Consulta remota'],
                    'Registros locais': row['Registros locais'] if row['Registros locais'] is not None else '—',
                    'Última atualização': display_datetime(row['Última atualização']),
                    'Tamanho do recurso': display_bytes(row['Tamanho do recurso']),
                })
            st.dataframe(pd.DataFrame(visible_rows), hide_index=True, width='stretch')
            if catalog['remote_checked']:
                st.caption('Fonte oficial verificada em ' + display_datetime(catalog['remote_checked_at']) + '. '
                           'Um recurso nacional acessível não comprova integridade, cobertura de uma UF ou reconciliação local.')
            else:
                st.caption('A fonte oficial ainda não foi consultada nesta seleção. A disponibilidade local continua válida mesmo quando a fonte remota não está acessível.')
            if any(row['Disponibilidade local'] != 'Dados disponíveis e reconciliados' for row in catalog['rows']):
                st.warning('Períodos sem dados reconciliados não representam zero doses.')

    with st.expander('Gerenciar aquisições oficiais', expanded=False):
        st.caption('A estimativa consulta a fonte oficial e não inicia nenhum download.')
        try:
            from sus_explorer.acquisition import staging_status
            staging = staging_status()
            st.caption('Staging: ' + staging['path'] + ' · usado ' +
                       f"{staging['used_bytes'] / (1024 ** 3):.2f} GiB" + ' de ' +
                       f"{staging['total_bytes'] / (1024 ** 3):.2f} GiB" + ' · livre ' +
                       f"{staging['free_bytes'] / (1024 ** 3):.2f} GiB")
        except OSError:
            st.warning('Não foi possível medir o espaço disponível; ele será verificado antes do download.')
        st.markdown('#### Preparar população inicial')
        st.caption('Cria uma fila sequencial: um ZIP nacional por competência, filtrado e persistido para as UFs selecionadas. Nenhum arquivo é baixado nesta etapa.')
        bootstrap_columns = st.columns(3)
        bootstrap_start_year = bootstrap_columns[0].number_input('Ano inicial', min_value=2020, max_value=2100,
                                                                   value=2026, step=1, key='bootstrap_start_year')
        bootstrap_start_month = bootstrap_columns[1].selectbox('Mês inicial', list(range(1, 13)), index=4,
                                                                 key='bootstrap_start_month')
        bootstrap_limit = bootstrap_columns[2].number_input('Máximo de competências', min_value=1, max_value=120,
                                                              value=1, step=1, key='bootstrap_limit')
        bootstrap_end_columns = st.columns(2)
        bootstrap_end_year = bootstrap_end_columns[0].number_input('Ano final', min_value=2020, max_value=2100,
                                                                     value=2026, step=1, key='bootstrap_end_year')
        bootstrap_end_month = bootstrap_end_columns[1].selectbox('Mês final', list(range(1, 13)), index=4,
                                                                   key='bootstrap_end_month')
        all_bootstrap_ufs = st.checkbox('Incluir todas as UFs', value=True, key='bootstrap_all_ufs')
        bootstrap_ufs = (['AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA', 'MT',
                          'MS', 'MG', 'PA', 'PB', 'PR', 'PE', 'PI', 'RJ', 'RN', 'RS',
                          'RO', 'RR', 'SC', 'SP', 'SE', 'TO'] if all_bootstrap_ufs else
                         st.multiselect('UFs para população inicial', ['AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA', 'MT',
                                                                        'MS', 'MG', 'PA', 'PB', 'PR', 'PE', 'PI', 'RJ', 'RN', 'RS',
                                                                        'RO', 'RR', 'SC', 'SP', 'SE', 'TO'], default=['RS'], key='bootstrap_ufs'))
        try:
            from sus_explorer.bootstrap import bootstrap_jobs
            prepared_bootstrap = bootstrap_jobs(start_year=int(bootstrap_start_year), start_month=int(bootstrap_start_month),
                                                end_year=int(bootstrap_end_year), end_month=int(bootstrap_end_month),
                                                ufs=bootstrap_ufs, max_resources=int(bootstrap_limit))
        except ValueError as exc:
            prepared_bootstrap = []
            st.warning(str(exc))
        if st.button('Estimar população inicial', key='estimate_bootstrap') and prepared_bootstrap:
            try:
                from sus_explorer.acquisition import estimate_acquisition
                all_partitions = [partition for job in prepared_bootstrap for partition in job]
                st.session_state['bootstrap_estimate'] = {
                    'jobs': prepared_bootstrap, 'estimate': estimate_acquisition(all_partitions)}
            except Exception:
                st.error('Não foi possível estimar os recursos oficiais. Nenhum download foi iniciado.')
        bootstrap_state = st.session_state.get('bootstrap_estimate') or {}
        if bootstrap_state.get('jobs') == prepared_bootstrap:
            bootstrap_estimate = bootstrap_state['estimate']
            st.caption('Download total único: ' + f"{bootstrap_estimate['known_compressed_bytes'] / (1024 ** 3):.2f} GiB" +
                       ' · staging mínimo por competência: ' + f"{bootstrap_estimate['minimum_staging_bytes'] / (1024 ** 3):.2f} GiB" +
                       ' · recursos na fila: ' + str(len(prepared_bootstrap)))
            if st.checkbox('Autorizo enfileirar a população inicial estimada.', key='authorize_bootstrap'):
                if st.button('Enfileirar população inicial', key='queue_bootstrap'):
                    if bootstrap_estimate.get('catalog_errors') or any(not row.get('available') for row in bootstrap_estimate.get('rows', [])):
                        st.warning('A estimativa não confirma todos os recursos. Nenhum download foi iniciado.')
                    else:
                        try:
                            from sus_explorer.acquisition_jobs import create_job
                            for partitions in prepared_bootstrap:
                                create_job(partitions)
                            st.success('População inicial registrada. Os recursos serão processados um por vez.')
                        except Exception:
                            st.error('Não foi possível registrar a população inicial. Nenhum download foi iniciado.')
        manage_year = st.number_input('Ano da aquisição', min_value=2020, max_value=2100,
                                      value=2026, step=1, key='acquisition_year')
        manage_months = st.multiselect('Meses', list(range(1, 13)), default=[5], key='acquisition_months')
        manage_ufs = st.multiselect('UFs para aquisição', [
            'AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA', 'MT',
            'MS', 'MG', 'PA', 'PB', 'PR', 'PE', 'PI', 'RJ', 'RN', 'RS',
            'RO', 'RR', 'SC', 'SP', 'SE', 'TO',
        ], default=['RS'], key='acquisition_ufs')
        managed_partitions = [f'ano={int(manage_year)}/mes={month:02d}/uf={uf}'
                              for month in manage_months for uf in manage_ufs]
        if st.button('Estimar aquisição selecionada', key='estimate_selected_acquisition'):
            try:
                from sus_explorer.acquisition import estimate_acquisition
                st.session_state['managed_acquisition_estimate'] = estimate_acquisition(managed_partitions)
            except Exception:
                st.error('Não foi possível estimar no catálogo oficial. Nenhum arquivo foi baixado.')
        if ((managed_estimate := st.session_state.get('managed_acquisition_estimate')) and
                managed_estimate.get('partitions') == sorted(managed_partitions)):
            st.dataframe(pd.DataFrame(managed_estimate.get('rows', [])), hide_index=True, width='stretch')
            st.caption('ZIPs comprimidos únicos conhecidos: ' + f"{managed_estimate.get('known_compressed_bytes', 0) / (1024 ** 3):.2f} GiB" +
                       ' · espaço livre mínimo no staging: ' + f"{managed_estimate.get('minimum_staging_bytes', 0) / (1024 ** 3):.2f} GiB" +
                       '.')
        if st.checkbox('Autorizo a aquisição selecionada.', key='authorize_selected_acquisition'):
            if st.button('Enfileirar seleção', key='queue_selected_acquisition'):
                expected = sorted(managed_partitions)
                if (not managed_estimate or managed_estimate.get('partitions') != expected or
                        managed_estimate.get('catalog_errors') or any(
                            not row.get('available') for row in managed_estimate.get('rows', []))):
                    st.warning('Estime todas as competências selecionadas antes de enfileirar. Nenhum download foi iniciado.')
                else:
                    try:
                        from sus_explorer.acquisition_jobs import create_job
                        job = create_job(expected)
                        st.success('Solicitação registrada. Aguardando processamento.')
                    except Exception:
                        st.error('Não foi possível registrar a solicitação. Nenhum download foi iniciado.')
        try:
            from sus_explorer.acquisition_jobs import list_jobs, request_job_control
            jobs = list_jobs()
            if jobs:
                view = [{key: row.get(key) for key in (
                    'id', 'status', 'control_requested', 'expected_bytes', 'bytes_received',
                    'records_processed', 'records_persisted', 'attempts', 'created_at', 'updated_at', 'finished_at', 'error_summary'
                )} for row in jobs]
                st.dataframe(pd.DataFrame(view), hide_index=True, width='stretch')
                active = next((row for row in jobs if row['status'] not in ('SUCCESS', 'FAILED', 'CANCELLED')), None)
                if active:
                    controls = st.columns(2)
                    requested_action = 'RESUME' if active['status'] == 'PAUSED' else 'PAUSE'
                    requested_label = 'Retomar' if active['status'] == 'PAUSED' else 'Pausar'
                    for column, label, action in zip(controls, (requested_label, 'Cancelar'), (requested_action, 'CANCEL')):
                        if column.button(label, key=f'{action}_{active["id"]}'):
                            request_job_control(str(active['id']), action)
                            st.info('Solicitação registrada para a obtenção em andamento.')
                failed = next((row for row in jobs if row['status'] == 'FAILED'), None)
                if failed and st.button('Reprocessar último job com falha', key=f"retry_{failed['id']}"):
                    from sus_explorer.acquisition_jobs import create_job
                    retried = create_job(list(failed['partitions']))
                    st.success('Nova solicitação registrada.')
                pending = st.session_state.get('query_result') or {}
                if (any(row['status'] == 'SUCCESS' for row in jobs) and pending.get('acquisition') and
                        st.session_state.get('result_question') and
                        st.button('Reexecutar pergunta pendente', key='retry_pending_query')):
                    try:
                        explorer = get_explorer()
                        explorer.llm.deterministic_enabled = True
                        st.session_state['query_result'] = explorer.ask(st.session_state['result_question'])
                        st.success('Pergunta reexecutada com a disponibilidade atual.')
                    except Exception:
                        st.error('Não foi possível reexecutar a pergunta pendente agora.')
            else:
                st.info('Nenhum job de aquisição registrado.')
        except Exception:
            st.caption('O histórico de obtenções ainda não está disponível.')


with sources_tab:
    st.subheader('Origem da consulta atual')
    payload = st.session_state.get('query_result')
    result = payload.get('result') if payload else None
    if not result:
        st.info('Execute uma consulta para ver a fonte, o período e os filtros aplicados.')
    else:
        provenance = result.get('provenance') or {}
        origin = provenance.get('source_provenance', provenance)
        executor = origin.get('executor', 'postgres')
        columns = st.columns(3)
        columns[0].write('**Fonte**')
        columns[0].write('Registros oficiais SI-PNI' if executor in ('postgres', 'demas_api') else 'Origem não verificada')
        columns[1].write('**Período**')
        columns[1].write(str(origin.get('period') or '—'))
        columns[2].write('**Cobertura dos dados**')
        columns[2].write('Verificada' if not origin.get('missing_partitions') else 'Incompleta')
        st.caption('Doses/registros representam eventos de vacinação, não indivíduos únicos ou cobertura vacinal.')
        if origin.get('missing_partitions'):
            st.warning('Há períodos sem registros completos; o resultado pode estar incompleto.')
        if executor == 'demas_api':
            st.caption('Consulta realizada diretamente na fonte oficial. Cobertura: ' + ('confirmada' if origin.get('complete') else 'não confirmada') + '.')
        if payload.get('history_status') == 'saved':
            st.caption('A consulta foi registrada no histórico analítico.')
