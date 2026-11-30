from __future__ import annotations

import os
import time
from uuid import uuid4
import pandas as pd
import streamlit as st
from sus_explorer.service import SUSExplorer
from sus_explorer.schemas import QueryPlan
from copy import deepcopy
from sus_explorer.streamlit_views import render_result
from sus_explorer.text_safety import strip_remote_images

st.set_page_config(page_title='SUS Explorer', page_icon='💉', layout='wide',
                   initial_sidebar_state='expanded')
st.title('SUS Explorer')
st.caption('Dados públicos de vacinação · consultas verificáveis em doses e registros')


def get_explorer():
    """Per-session explorer backed by server configured Ollama and PostgreSQL."""
    explorer = st.session_state.get('local_explorer')
    if explorer is None:
        raise RuntimeError('Ollama ou PostgreSQL não está disponível para consulta.')
    return explorer


def configure_local_ai():
    """Ollama and RAG are server configured; no per-user API key is needed."""
    if st.session_state.get('local_explorer') is None:
        try:
            st.session_state['local_explorer'] = SUSExplorer()
        except Exception:
            st.sidebar.error('Não foi possível iniciar Ollama/RAG. Verifique a configuração local.')
    st.sidebar.caption('IA local: Ollama · documentos: PostgreSQL/pgvector')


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
    st.write('Informe a UF e o período. Para análise temporal, use um intervalo mensal.')
    st.caption('Exemplos')
    st.write('Qual foi a variação mensal das doses no RS de janeiro a junho de 2026?')
    st.write('A vacinação contra influenza no RS está acelerando de janeiro a junho de 2026?')
    st.write('Quantas doses foram aplicadas em Porto Alegre, RS, em maio de 2026?')
    st.caption('A consulta usa dados já importados no PostgreSQL. Alterar a visualização não refaz a consulta.')
    with st.expander('Recursos desta sessão'):
        st.checkbox('Reconhecer datas e consultas simples automaticamente (REGEX)', value=True, key='regex_planner_enabled', help='Reconhece apenas padrões completos e seguros. Perguntas mais complexas usam o provedor de IA configurado.')
        st.checkbox('Guardar histórico nesta sessão', value=True, key='session_history_enabled', help='Até 20 consultas, somente na memória desta sessão do Streamlit. Não requer PostgreSQL.')
        st.caption('O histórico persistente exige configuração administrativa e não é ativado por este controle.')

explorer_tab, history_tab, catalog_tab, sources_tab = st.tabs(
    ['Explorador de dados', 'Histórico', 'Disponibilidade dos dados', 'Fontes e proveniência']
)

with explorer_tab:
    st.info('Cálculos no backend Python, com proveniência. O modelo de IA recebe apenas resultados agregados, nunca linhas individuais. '
            'Contagens muito pequenas podem permitir identificar pessoas: interprete-as com cuidado.')
    with st.form('query_form'):
        question = st.text_area('Sua pergunta', key='query_question', max_chars=1000,
                                placeholder='Qual foi a variação mensal das doses no RS de janeiro a junho de 2026?')
        submitted = st.form_submit_button('Explorar', type='primary')

    if submitted:
        if not question.strip():
            st.warning('Digite uma pergunta para consultar.')
        else:
            st.session_state.pop('query_result', None)
            st.session_state.pop('query_error', None)
            st.session_state.pop('analytical_versions', None)
            st.session_state.pop('acquisition_estimate', None)
            try:
                with st.spinner('Planejando, consultando os dados e preparando o resultado. Aguarde…', show_time=True):
                    explorer = get_explorer()
                    explorer.llm.deterministic_enabled = st.session_state.get('regex_planner_enabled', True)
                    st.session_state.query_result = explorer.ask(question.strip())
                st.session_state.result_question = question.strip()
                if st.session_state.get('session_history_enabled', True):
                    remember_query(question.strip(), st.session_state.query_result)
            except ValueError as exc:
                # Entrada recusada pela validação (vazia, longa demais): mensagem própria.
                if str(exc).startswith('Question'):
                    st.session_state.query_error = 'Pergunta inválida: escreva um texto de até 1000 caracteres.'
                else:
                    st.session_state.query_error = 'Não foi possível concluir a consulta. Confira a configuração e tente novamente.'
            except Exception:
                st.session_state.query_error = 'Não foi possível concluir a consulta. Confira a configuração e tente novamente.'

    if st.session_state.get('query_error'):
        st.error(st.session_state.query_error)

    if payload := st.session_state.get('query_result'):
        if payload.get('profiling'):
            with st.expander('Diagnóstico local de desempenho', expanded=False):
                st.json(payload['profiling'])
        if payload.get('failure'):
            failure = payload['failure']
            st.error(failure.get('message', 'A consulta não pôde ser concluída.'))
            st.caption('Diagnóstico: ' + failure.get('code', 'QUERY_FAILED') +
                       ' · etapa: ' + failure.get('stage', 'unknown'))
            if acquisition := payload.get('acquisition'):
                st.warning('Aquisição explícita necessária: a consulta não será respondida até que as partições sejam reconciliadas.')
                st.write('Competências necessárias: ' + ', '.join(acquisition.get('partitions', [])))
                st.caption(acquisition.get('estimate_status', ''))
                if st.button('Verificar tamanho oficial antes de adquirir', key='estimate_acquisition'):
                    try:
                        from sus_explorer.acquisition import estimate_acquisition
                        st.session_state['acquisition_estimate'] = estimate_acquisition(acquisition.get('partitions', []))
                    except Exception:
                        st.error('Não foi possível consultar o catálogo oficial agora. Nenhum download foi iniciado.')
                if estimate := st.session_state.get('acquisition_estimate'):
                    total = estimate.get('known_compressed_bytes', 0)
                    staging = estimate.get('minimum_staging_bytes', 0)
                    st.caption('ZIPs comprimidos únicos conhecidos: ' + f'{total / (1024 ** 3):.2f} GiB' +
                               ' · espaço livre mínimo no staging: ' + f'{staging / (1024 ** 3):.2f} GiB' +
                               '. PostgreSQL, índices e WAL exigem orçamento separado.')
                    st.dataframe(pd.DataFrame(estimate.get('rows', [])), hide_index=True, width='stretch')
                authorize_key = 'authorize_acquisition_' + str(payload.get('query_id', 'current'))
                if st.checkbox('Autorizo enfileirar esta aquisição oficial.', key=authorize_key):
                    if st.button('Enfileirar aquisição', key='queue_' + authorize_key):
                        estimate = st.session_state.get('acquisition_estimate') or {}
                        expected = sorted(acquisition.get('partitions', []))
                        if estimate.get('partitions') != expected or estimate.get('catalog_errors') or any(
                                not row.get('available') for row in estimate.get('rows', [])):
                            st.warning('Verifique uma estimativa oficial completa antes de enfileirar. Nenhum download foi iniciado.')
                        else:
                            try:
                                from sus_explorer.acquisition_jobs import create_job
                                queued = create_job(expected)
                                st.success('Job ' + str(queued['id']) + ' enfileirado com status ' + queued['status'] + '.')
                            except Exception:
                                st.error('Não foi possível enfileirar a aquisição. Confira migrations e o worker, sem iniciar download automaticamente.')
                st.caption('O job será executado pelo worker de ingestão, que tem credencial separada.')
                with st.expander('Alternativa técnica para operação assistida', expanded=False):
                    st.caption('O fluxo normal é enfileirar acima. Estes comandos não são necessários para usar a interface.')
                    for command in acquisition.get('commands', []):
                        st.code(command, language='powershell')
        elif payload.get('needs_clarification'):
            pass
        if payload.get('rag_diagnostics'):
            with st.expander('Diagnóstico da recuperação documental', expanded=False):
                st.json(payload['rag_diagnostics'])
        source = payload.get('planner_source')
        if source in ('regex', 'ollama'):
            st.caption('Planejamento: ' + ('REGEX (determinístico)' if source == 'regex' else source.capitalize() + ' (IA)'))
        if payload.get('needs_clarification'):
            st.warning(strip_remote_images(payload.get('clarification_question') or 'Informe os parâmetros ausentes.'))
            with st.expander('Plano parcial'):
                st.json(payload.get('plan', {}))
        elif payload.get('result'):
            if payload.get('history_status') == 'unavailable':
                st.warning('A consulta foi concluída, mas o histórico PostgreSQL não pôde ser gravado.')
            vh = payload.get('version_history') or {}
            if vh.get('status') == 'saved':
                st.caption('Histórico analítico: versão ' + str(vh['version']) +
                           (' · resultado alterado' if vh.get('changed') else ' · sem alteração'))
                if st.button('Ver versões desta consulta', key='load_analytical_versions'):
                    try:
                        from sus_explorer.data.persistence.result_versions import get_versions
                        st.session_state['analytical_versions'] = get_versions(vh['query_key'])
                    except Exception:
                        st.error('Não foi possível verificar as versões históricas.')
                if versions := st.session_state.get('analytical_versions'):
                    if versions and versions[-1]['version'] == vh['version']:
                        st.dataframe(pd.DataFrame([{
                            'Versão': v['version'], 'Primeira observação': v['first_seen_at'],
                            'Última observação': v['last_seen_at'],
                            'Verificações': v['observations'],
                        } for v in versions]), hide_index=True, width='stretch')
            elif vh.get('status') == 'unavailable':
                st.warning('Consulta concluída, mas o histórico analítico não pôde ser salvo.')
            render_result(payload, st.session_state.get('result_question', ''), execute_yoy_comparison)

with history_tab:
    st.subheader('Histórico desta sessão')
    st.caption('Consultas mantidas somente na memória da sessão atual; não exige PostgreSQL.')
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
    st.caption('Verifique quais competências possuem ingestão completa no PostgreSQL, sem ler microdados na interface.')
    configured_provider = os.getenv('SUS_EXPLORER_DATA_PROVIDER', 'auto').lower()
    if configured_provider in ('auto', 'demas_api'):
        st.caption('Consultas sem cobertura local podem tentar a API oficial DEMAS. A disponibilidade remota depende dos filtros e da completude que o contrato da API permitir.')
    catalog_uf = st.selectbox('UF', [
        'AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA', 'MT',
        'MS', 'MG', 'PA', 'PB', 'PR', 'PE', 'PI', 'RJ', 'RN', 'RS',
        'RO', 'RR', 'SC', 'SP', 'SE', 'TO',
    ], index=20, key='catalog_uf')
    catalog_year = st.number_input('Ano', min_value=2000, max_value=2100,
                                   value=2026, step=1, key='catalog_year')
    if st.button('Verificar competências', key='catalog_check'):
        try:
            from sus_explorer.data_catalog import inspect_competencies
            with st.spinner('Consultando a disponibilidade das partições no PostgreSQL…'):
                new_catalog = inspect_competencies(
                    uf=catalog_uf, year=int(catalog_year)
                )
                catalog_key = (catalog_uf, int(catalog_year))
                snapshots = st.session_state.setdefault('catalog_snapshots', {})
                previous = snapshots.get(catalog_key)
                st.session_state['catalog_comparison'] = None
                if previous:
                    from sus_explorer.catalog_changes import compare_snapshots
                    st.session_state['catalog_comparison'] = compare_snapshots(previous, new_catalog)
                snapshots[catalog_key] = new_catalog
                st.session_state['catalog_result'] = new_catalog
        except Exception:
            st.session_state.pop('catalog_result', None)
            st.error('Não foi possível consultar o catálogo agora. Tente novamente.')
    catalog = st.session_state.get('catalog_result')
    if catalog:
        if (catalog['uf'], catalog['year']) != (catalog_uf, int(catalog_year)):
            st.info('UF ou ano alterado. Clique em Verificar competências para atualizar.')
        else:
            st.caption('Verificado em UTC: ' + catalog['checked_at'])
            st.dataframe(pd.DataFrame(catalog['rows']), hide_index=True, width='stretch')
            if comparison := st.session_state.get('catalog_comparison'):
                st.markdown('#### Alterações desde a verificação anterior')
                st.dataframe(pd.DataFrame(comparison), hide_index=True, width='stretch')
                st.caption('Comparação somente nesta sessão, para a mesma UF e ano. Mudanças em metadados não comprovam revisão dos registros de vacinação.')
            else:
                st.caption('Esta é a primeira verificação desta UF e ano na sessão. Verifique novamente para comparar.')
            unavailable = [row for row in catalog['rows'] if row['Situação'] != 'Disponível']
            if unavailable:
                st.warning('Algumas competências não estão completas no PostgreSQL. Isso não significa zero doses.')
            st.caption('Disponível indica uma ingestão concluída e validada. Não encontrada ou incompleta não significa zero doses.')

    with st.expander('Gerenciar aquisições oficiais', expanded=False):
        st.caption('O worker só processa jobs autorizados. A estimativa consulta o catálogo e HEADs oficiais; não inicia download.')
        try:
            from sus_explorer.acquisition import staging_status
            staging = staging_status()
            st.caption('Staging: ' + staging['path'] + ' · usado ' +
                       f"{staging['used_bytes'] / (1024 ** 3):.2f} GiB" + ' de ' +
                       f"{staging['total_bytes'] / (1024 ** 3):.2f} GiB" + ' · livre ' +
                       f"{staging['free_bytes'] / (1024 ** 3):.2f} GiB")
        except OSError:
            st.warning('Não foi possível medir o volume de staging configurado; o worker verificará o espaço antes de baixar.')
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
        if managed_estimate := st.session_state.get('managed_acquisition_estimate'):
            st.dataframe(pd.DataFrame(managed_estimate.get('rows', [])), hide_index=True, width='stretch')
            st.caption('ZIPs comprimidos únicos conhecidos: ' + f"{managed_estimate.get('known_compressed_bytes', 0) / (1024 ** 3):.2f} GiB" +
                       ' · espaço livre mínimo no staging: ' + f"{managed_estimate.get('minimum_staging_bytes', 0) / (1024 ** 3):.2f} GiB" +
                       '. O worker usa uma competência por vez; PostgreSQL, índices e WAL exigem espaço adicional.')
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
                        st.success('Job ' + str(job['id']) + ' em ' + job['status'] + '.')
                    except Exception:
                        st.error('Não foi possível criar o job. Verifique migrations e o serviço worker.')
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
                            st.info('Solicitação ' + action + ' registrada para o job ativo.')
                failed = next((row for row in jobs if row['status'] == 'FAILED'), None)
                if failed and st.button('Reprocessar último job com falha', key=f"retry_{failed['id']}"):
                    from sus_explorer.acquisition_jobs import create_job
                    retried = create_job(list(failed['partitions']))
                    st.success('Novo job ' + str(retried['id']) + ' em ' + retried['status'] + '.')
                chosen_id = st.selectbox('Detalhar job', [str(row['id']) for row in jobs], key='acquisition_job_detail')
                chosen = next(row for row in jobs if str(row['id']) == chosen_id)
                with st.expander('Proveniência e checkpoints do job', expanded=False):
                    st.json({key: chosen.get(key) for key in (
                        'source', 'partitions', 'source_metadata', 'checkpoints', 'worker_id', 'lease_expires_at'
                    )})
                pending = st.session_state.get('query_result') or {}
                if (any(row['status'] == 'SUCCESS' for row in jobs) and pending.get('acquisition') and
                        st.session_state.get('result_question') and
                        st.button('Reexecutar pergunta pendente', key='retry_pending_query')):
                    try:
                        explorer = get_explorer()
                        explorer.llm.deterministic_enabled = st.session_state.get('regex_planner_enabled', True)
                        st.session_state['query_result'] = explorer.ask(st.session_state['result_question'])
                        st.success('Pergunta reexecutada com a disponibilidade atual.')
                    except Exception:
                        st.error('Não foi possível reexecutar a pergunta pendente agora.')
            else:
                st.info('Nenhum job de aquisição registrado.')
        except Exception:
            st.caption('Histórico de jobs ficará disponível após aplicar a migration de aquisição.')


with sources_tab:
    st.subheader('Origem da consulta atual')
    payload = st.session_state.get('query_result')
    result = payload.get('result') if payload else None
    if not result:
        st.info('Execute uma consulta para ver a origem, o período e as partições analisadas.')
    else:
        provenance = result.get('provenance') or {}
        origin = provenance.get('source_provenance', provenance)
        executor = origin.get('executor', 'postgres')
        columns = st.columns(3)
        columns[0].write('**Executor analítico**')
        columns[0].write('PostgreSQL' if executor == 'postgres' else 'API oficial DEMAS' if executor == 'demas_api' else 'Origem não verificada')
        columns[1].write('**Período**')
        columns[1].write(str(origin.get('period') or '—'))
        columns[2].write('**Partições consultadas**')
        columns[2].write(str(origin.get('partitions_consulted', '—')))
        st.caption('Doses/registros representam eventos de vacinação, não indivíduos únicos ou cobertura vacinal.')
        if origin.get('partitions'):
            st.write('Partições analisadas: ' + ', '.join(origin['partitions']))
        if origin.get('missing_partitions'):
            st.warning('Partições ausentes: ' + ', '.join(origin['missing_partitions']))
        if origin.get('source_sha256s'):
            st.caption('SHA-256 da(s) origem(ns) materializada(s): ' + ', '.join(origin['source_sha256s']))
        if origin.get('ingestion_run_ids'):
            st.caption('Execução(ões) de ingestão: ' + ', '.join(
                str(run_id) for run_id in origin['ingestion_run_ids']))
        if executor == 'demas_api':
            st.caption('Fonte direta: ' + str(origin.get('method', 'GET')) + ' ' + str(origin.get('endpoint', '—')))
            st.caption('Páginas: ' + str(origin.get('pages_retrieved', '—')) + ' · completude: ' + ('confirmada' if origin.get('complete') else 'não confirmada') + ' · cache: ' + str(origin.get('cache', '—')))
            st.caption('Rastreamento da consulta: ' + str(origin.get('trace_id', '—')))
        if payload.get('history_status') == 'saved':
            st.caption('Histórico operacional salvo no PostgreSQL; o executor analítico aparece acima.')
