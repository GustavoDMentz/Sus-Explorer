"""Quantitative SI-PNI queries against reconciled local Parquet only."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import duckdb

from .data.csv_source import UFS
from .data.parquet_store import stat_signature
from .data.persistence.database import connect_reader
from .availability import published_partitions
from .query_result import QueryResult, months, require_ready_plan
from . import disclosure
from .terminology import terminology


def _filled(*columns: str) -> str:
    """First non-empty column. Partitions published before SW-22 store empty fields as ''."""
    return 'coalesce(' + ', '.join(f"nullif(trim({column}), '')" for column in columns) + ')'


SEX = _filled('tp_sexo_paciente', 'co_sexo')
NOT_INFORMED = 'Não informado'
GROUP = {
    'uf': 'sg_uf_estabelecimento',
    # By IBGE code: 232 names repeat across UFs, and spellings vary (SW-23).
    'municipality': 'co_municipio_estabelecimento',
    'sex': SEX,
    'age': "CASE WHEN try_cast(nu_idade_paciente AS INTEGER) BETWEEN 0 AND 120 THEN concat((try_cast(nu_idade_paciente AS INTEGER)//5)*5, '-', (try_cast(nu_idade_paciente AS INTEGER)//5)*5+4) END",
    'dose': _filled('ds_tipo_dose', 'ds_dose_vacina', 'co_dose_vacina', 'co_dose'),
    'facility': _filled('co_cnes_estabelecimento', 'co_cnes'),
    'system_origin': _filled('ds_sistema_origem', 'co_sistema_origem'),
    'race': _filled('no_raca_cor_paciente', 'co_raca_cor_paciente', 'co_raca_cor'),
    'vaccine': 'co_vacina',
}


TERMINOLOGY_WARNING = ('A terminologia oficial está indisponível; os nomes das vacinas não '
                       'puderam ser exibidos.')


@lru_cache(maxsize=1)
def _query_slots():
    count = int(os.getenv('DUCKDB_MAX_CONCURRENT', '2'))
    if not 1 <= count <= 16:
        raise ValueError('DUCKDB_MAX_CONCURRENT fora do intervalo')
    return threading.BoundedSemaphore(count)


@contextmanager
def _query_slot():
    """Bound concurrent scans: each one may use up to DUCKDB_MEMORY_LIMIT."""
    slots = _query_slots()
    if not slots.acquire(timeout=float(os.getenv('DUCKDB_QUEUE_TIMEOUT', '30'))):
        raise TimeoutError('Muitas consultas simultâneas')
    try:
        yield
    finally:
        slots.release()


def _connect(paths: list[str]):
    """An in-memory DuckDB that can read the published files and nothing else."""
    connection = duckdb.connect(':memory:')
    try:
        connection.execute('SET memory_limit = ?', [os.getenv('DUCKDB_MEMORY_LIMIT', '1GB')])
        connection.execute('SET threads = ?', [int(os.getenv('DUCKDB_THREADS', '2'))])
        temp = os.getenv('DUCKDB_TEMP_DIRECTORY')
        if temp:
            connection.execute('SET temp_directory = ?', [temp])
            connection.execute('SET allowed_directories = ?', [[temp]])
        for setting in ('autoinstall_known_extensions', 'autoload_known_extensions',
                        'allow_community_extensions'):
            connection.execute(f'SET {setting} = false')
        connection.execute('SET max_temp_directory_size = ?', [os.getenv('DUCKDB_MAX_TEMP_SIZE', '2GB')])
        connection.execute('SET allowed_paths = ?', [paths])
        connection.execute('SET enable_external_access = false')
        connection.execute('SET lock_configuration = true')
    except Exception:
        connection.close()
        raise
    return connection


def _vaccine_codes(text: str, warnings: list[str]) -> list[str]:
    # Fail closed: without the verified terminology the filter could silently undercount.
    try:
        return terminology.resolve_text(text)
    except Exception as exc:
        logging.getLogger(__name__).error('terminology_unavailable error_type=%s', type(exc).__name__)
        raise RuntimeError('Terminologia de vacinas indisponível ou adulterada; '
                           'o filtro por vacina não pode ser aplicado com segurança') from None


def _concept(code, warnings: list[str]) -> dict:
    try:
        return terminology.lookup(code) or {}
    except Exception as exc:
        logging.getLogger(__name__).warning('terminology_unavailable error_type=%s', type(exc).__name__)
        if TERMINOLOGY_WARNING not in warnings:
            warnings.append(TERMINOLOGY_WARNING)
        return {}


def _source_provenance(used: list[dict]) -> dict:
    """Digests of exactly what was read, so a result can be traced and compared."""
    sources = {item.get('source_sha256') for item in used}
    combined = sorted((item['year'], item['month'], item['uf'], item.get('source_sha256') or '',
                       item.get('parquet_sha256') or '') for item in used)
    origins = sorted({item.get('source_origin') or 'operator_declared' for item in used})
    result = {'source_metadata_sha256': hashlib.sha256(json.dumps(combined).encode()).hexdigest(),
              'local_integrity': 'parquet_sha256_verified',
              # The weakest origin among the partitions read describes the whole result.
              'source_origin': next((o for o in ('operator_declared', 'operator_sha256', 'official_metadata')
                                     if o in origins), 'operator_declared'),
              'partition_sources': [{'partition': f"ano={item['year']}/mes={item['month']:02d}/uf={item['uf']}",
                                     'source_sha256': item.get('source_sha256'),
                                     'parquet_sha256': item.get('parquet_sha256'),
                                     'source_origin': item.get('source_origin') or 'operator_declared'}
                                    for item in sorted(used, key=lambda i: (i['year'], i['month'], i['uf']))]}
    only = next(iter(sources)) if len(sources) == 1 else None
    if only:
        result['source_sha256'] = only
    return result


class DuckDBQueryExecutor:
    def __init__(self, *, min_cell_count=None):
        self.min_cell_count = disclosure.configured_min_cell_count(min_cell_count)

    def execute(self, plan):
        plan = require_ready_plan(plan)
        # Ages are only ever filtered by whole bands: exact ages allow differencing.
        age_min, age_max, age_changed = disclosure.snap_age_range(plan.age_min, plan.age_max)
        notices = [disclosure.age_warning(age_min, age_max)] if age_changed else []
        if age_changed:
            plan = plan.model_copy(update={'age_min': age_min, 'age_max': age_max})
        disclosure.check_age_group(age_min, age_max)
        if plan.operation == 'temporal':
            from .analytics.temporal_query import execute_temporal
            result = execute_temporal(plan, self.execute)
            result.warnings.extend(notice for notice in notices if notice not in result.warnings)
            return result
        if plan.operation not in {'count', 'group', 'timeseries', 'latency'}:
            raise ValueError('Operação não suportada')
        started = time.perf_counter()
        # A complete interval always wins: count, group and latency over "July to
        # December" must not fall back to the whole year (SW-15).
        if plan.operation == 'timeseries' or plan.has_interval():
            periods = list(months(plan.start_year, plan.start_month, plan.end_year, plan.end_month))
        elif plan.year is None:
            raise ValueError('Informe o ano ou um intervalo mensal completo')
        else:
            periods = [(plan.year, plan.month)] if plan.month else [(plan.year, month) for month in range(1, 13)]
        selected_ufs = [plan.uf] if plan.uf else sorted(UFS)
        files = [(year, month, f'ano={year}/mes={month:02d}/uf={uf}')
                 for year, month in periods for uf in selected_ufs]
        labels = [label for _, _, label in files]
        application = plan.date_basis == 'application'
        published = published_partitions(connect_db=connect_reader,
                                         labels=None if application else labels)
        if application:
            first_period = min(periods)
            available = [(item['year'], item['month'], item['path'])
                         for item in published.values()
                         if (item['year'], item['month']) >= first_period
                         and (plan.uf is None or item['uf'] == plan.uf)]
        else:
            available = [(year, month, published[label]['path']) for year, month, label in files
                         if label in published]
        missing = [label for _, _, label in files if label not in published]
        if not available:
            raise FileNotFoundError('Nenhuma partição Parquet publicada para o período solicitado')
        paths = [str(path) for _, _, path in available]
        by_path = {str(item['path']): item for item in published.values()}
        with _query_slot():
            data = self._scan(plan, paths, available, periods, missing, files, application, notices)
        # The digest was checked before the scan; refuse if a file changed meanwhile.
        if any(stat_signature(Path(path)) != by_path[path]['signature'] for path in paths):
            raise RuntimeError('Partição Parquet alterada durante a consulta')
        suppressed = disclosure.apply(plan.operation, data, self.min_cell_count)
        if suppressed:
            notices.append(disclosure.SUPPRESSION_WARNING.format(k=self.min_cell_count))
        notices.append(disclosure.PERTURBATION_NOTICE)
        provenance = {'source': 'SI-PNI / Parquet', 'executor': 'duckdb', 'uf_partition': plan.uf,
                      'date_basis': plan.date_basis,
                      'partitions': [str(path.parent.relative_to(path.parents[3])).replace('\\', '/')
                                     for _, _, path in available],
                      'partitions_consulted': len(available), 'missing_partitions': missing,
                      'elapsed_seconds': round(time.perf_counter()-started,3), 'microdata_sent_to_llm': False,
                      'age_filter': [plan.age_min, plan.age_max],
                      'disclosure_control': {'min_cell_count': self.min_cell_count, 'suppressed_cells': suppressed,
                                             'age_band_years': disclosure.AGE_BAND_YEARS,
                                             'perturbation': disclosure.PERTURBATION_METHOD,
                                             'max_noise': disclosure.MAX_NOISE},
                      **_source_provenance([by_path[path] for path in paths])}
        if missing:
            notices.insert(0, 'Algumas partições mensais não estavam disponíveis: ' + ', '.join(missing))
        return QueryResult(plan.operation, data, provenance, notices)

    def _scan(self, plan, paths, available, periods, missing, files, application, notices):
        connection = _connect(paths)
        # Bounded duration: a scan that outlives the limit is interrupted, not left running.
        timer = threading.Timer(float(os.getenv('DUCKDB_QUERY_TIMEOUT_SECONDS', '60')), connection.interrupt)
        timer.daemon = True
        timer.start()
        try:
            return self._run(connection, plan, paths, available, periods, missing, files, application, notices)
        except duckdb.InterruptException:
            raise TimeoutError('Consulta excedeu o tempo máximo') from None
        finally:
            timer.cancel()
            connection.close()

    def _run(self, connection, plan, paths, available, periods, missing, files, application, notices):
        connection.read_parquet(paths).create_view('records')
        predicates, values = [], []
        for expression, value in (
            ('co_municipio_estabelecimento = ?', plan.municipality_code),
            ('upper(no_municipio_estabelecimento) = ?', plan.municipality_name.upper() if plan.municipality_name else None),
            ('co_vacina = ?', plan.vaccine_code),
            (f'{SEX} = ?', plan.sex),
            ('try_cast(nu_idade_paciente AS INTEGER) >= ?', plan.age_min),
            ('try_cast(nu_idade_paciente AS INTEGER) <= ?', plan.age_max),
        ):
            if value is not None:
                predicates.append(expression); values.append(value)
        if plan.vaccine_text:
            predicates.append(f"(upper(coalesce({_filled('ds_vacina', 'sg_imunobiologico', 'ds_nome')}, '')) LIKE ? "
                              "OR co_vacina IN (SELECT unnest(?)))")
            values.extend(['%' + plan.vaccine_text.upper() + '%', _vaccine_codes(plan.vaccine_text, notices)])
        if application:
            start = min(periods)
            end = max(periods)
            predicates.append('try_cast(dt_vacina AS DATE) >= ? AND try_cast(dt_vacina AS DATE) < ?')
            values.extend([f'{start[0]:04d}-{start[1]:02d}-01',
                           f'{end[0] + (end[1] == 12):04d}-{end[1] % 12 + 1:02d}-01'])
        where = ' WHERE ' + ' AND '.join(predicates) if predicates else ''
        if plan.operation == 'count':
            count, key = connection.execute('SELECT count(*), coalesce(sum(cell_key), 0) FROM records' + where, values).fetchone()
            data = {'doses': count, '_cell_key': key}
            if application and data['doses'] == 0 and len(missing) == len(files):
                raise FileNotFoundError('Não há dados publicados suficientes para confirmar zero aplicações neste período')
        elif plan.operation == 'group':
            expression = GROUP.get(plan.group_by)
            if expression is None: raise ValueError('group_by inválido')
            total, total_key = connection.execute('SELECT count(*), coalesce(sum(cell_key), 0) FROM records' + where, values).fetchone()
            labels = {}
            if plan.group_by == 'municipality':
                # Label each code with the name its own records use most, and its UF.
                named = connection.execute(
                    f"SELECT {expression} AS value, count(*) AS n, coalesce(sum(cell_key), 0), "
                    f"mode(nullif(trim(no_municipio_estabelecimento), '')), mode(sg_uf_estabelecimento) "
                    f"FROM records{where} GROUP BY 1 ORDER BY n DESC, value NULLS LAST LIMIT ?",
                    [*values, min(plan.top_n, 100)]).fetchall()
                labels = {code: f'{name} ({uf})' if name else f'Município {code}'
                          for code, _, _, name, uf in named if code is not None}
                grouped = [(code, count, key) for code, count, key, _, _ in named]
            else:
                grouped = connection.execute(f'SELECT {expression} AS value, count(*) AS n, coalesce(sum(cell_key), 0) FROM records{where} GROUP BY 1 ORDER BY n DESC, value NULLS LAST LIMIT ?', [*values, min(plan.top_n, 100)]).fetchall()
            keys = {value: key for value, _, key in grouped}
            grouped = [(value, count) for value, count, _ in grouped]
            # Missing values are an explicit category, never a blank label.
            rows = [{'value': NOT_INFORMED if value is None else labels.get(value, value), 'count': count}
                    for value, count in grouped]
            if plan.group_by == 'municipality':
                for row, (value, _) in zip(rows, grouped):
                    row['code'] = value
            if plan.group_by == 'vaccine':
                concepts = {value: _concept(value, notices) for value, _ in grouped}
                rows = [{'code': value, 'count': count,
                         'display': concepts[value].get('official_display'),
                         'official_display': concepts[value].get('official_display'),
                         'definition': concepts[value].get('definition'),
                         'definition_source': concepts[value].get('definition_source'),
                         'terminology_conflict': bool(concepts[value].get('conflict')),
                         'source_displays': [], 'source_display_variants': 0} for value, count in grouped]
            for row, (value, _) in zip(rows, grouped):
                row['_cell_key'] = keys[value]
            data = {'group_by': plan.group_by, 'rows': rows, 'total_after_filters': total,
                    '_total_cell_key': total_key}
        elif plan.operation == 'timeseries':
            if application:
                base_predicates = predicates[:-1]
                base_values = values[:-2]
                base_where = ' WHERE ' + ' AND '.join(base_predicates +
                    ['try_cast(dt_vacina AS DATE) >= ? AND try_cast(dt_vacina AS DATE) < ?'])
                data = {'rows': []}
                for year, month in periods:
                    next_year, next_month = year + (month == 12), month % 12 + 1
                    count, key = connection.execute('SELECT count(*), coalesce(sum(cell_key), 0) FROM records' + base_where,
                        [*base_values, f'{year:04d}-{month:02d}-01',
                         f'{next_year:04d}-{next_month:02d}-01']).fetchone()
                    has_publication = any(y == year and m == month for y, m, _ in available)
                    data['rows'].append({'period': f'{year}-{month:02d}', '_cell_key': key,
                                         'doses': count if count or has_publication else None})
            else:
                data = {'rows': []}
                for year, month in periods:
                    month_paths = [str(path) for y, m, path in available if (y, m) == (year, month)]
                    if month_paths:
                        count, key = connection.execute(
                            'SELECT count(*), coalesce(sum(cell_key), 0) FROM read_parquet(?)' + where, [month_paths, *values]).fetchone()
                        data['rows'].append({'period': f'{year}-{month:02d}', 'doses': count, '_cell_key': key})
        else:
            row = connection.execute('''SELECT count(*), quantile_cont(days,0.5), quantile_cont(days,0.9), quantile_cont(days,0.95), coalesce(sum(cell_key), 0)
                FROM (SELECT date_diff('second', try_cast(dt_vacina AS TIMESTAMP), try_cast(dt_entrada_rnds AS TIMESTAMP))/86400.0 AS days, cell_key
                FROM records''' + where + ''') WHERE days >= 0''', values).fetchone()
            data = dict(zip(('n_valid','median_days','p90_days','p95_days'), (row[0], *(round(v,3) if v is not None else None for v in row[1:4]))))
            data['_cell_key'] = row[4]
        return data
