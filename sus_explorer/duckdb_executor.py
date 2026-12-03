"""Quantitative SI-PNI queries against reconciled local Parquet only."""
from __future__ import annotations

import os
import time

import duckdb

from .data.parquet_store import published_path
from .data.persistence.ingest_csv import UFS
from .data.persistence.database import connect_reader
from .query_result import QueryResult, months, require_ready_plan
from . import disclosure
from .terminology import terminology


GROUP = {
    'municipality': 'no_municipio_estabelecimento',
    'sex': 'coalesce(tp_sexo_paciente, co_sexo)',
    'age': "CASE WHEN try_cast(nu_idade_paciente AS INTEGER) BETWEEN 0 AND 120 THEN concat((try_cast(nu_idade_paciente AS INTEGER)//5)*5, '-', (try_cast(nu_idade_paciente AS INTEGER)//5)*5+4) END",
    'dose': 'coalesce(ds_tipo_dose, ds_dose_vacina, co_dose_vacina, co_dose)',
    'facility': 'coalesce(co_cnes_estabelecimento, co_cnes)',
    'system_origin': 'coalesce(ds_sistema_origem, co_sistema_origem)',
    'race': 'coalesce(no_raca_cor_paciente, co_raca_cor_paciente, co_raca_cor)',
    'vaccine': 'co_vacina',
}


class DuckDBQueryExecutor:
    def __init__(self, *, min_cell_count=None):
        self.min_cell_count = disclosure.configured_min_cell_count(min_cell_count)

    def execute(self, plan):
        plan = require_ready_plan(plan)
        if plan.operation == 'temporal':
            from .analytics.temporal_query import execute_temporal
            return execute_temporal(plan, self.execute)
        if plan.operation not in {'count', 'group', 'timeseries', 'latency'}:
            raise ValueError('Operação não suportada')
        started = time.perf_counter()
        periods = (list(months(plan.start_year, plan.start_month, plan.end_year, plan.end_month))
                   if plan.operation == 'timeseries' else
                   [(plan.year, plan.month)] if plan.month else
                   [(plan.year, month) for month in range(1, 13)])
        selected_ufs = [plan.uf] if plan.uf else sorted(UFS)
        files = [(year, month, f'ano={year}/mes={month:02d}/uf={uf}')
                 for year, month in periods for uf in selected_ufs]
        labels = [label for _, _, label in files]
        with connect_reader() as db:
            published = db.execute("""SELECT DISTINCT ON (metadata->>'partition') metadata, records_received, records_inserted
                FROM datasus_ingestion_runs WHERE status='SUCCESS' AND resource_type='immunization'
                  AND metadata->>'storage'='parquet' AND metadata->>'partition'=ANY(%s)
                ORDER BY metadata->>'partition', id DESC""", (labels,)).fetchall()
        reconciled = {row['metadata']['partition']: published_path(row['metadata']) for row in published
                      if row['metadata'].get('source_rows') == row['records_received']
                      and row['metadata'].get('parquet_rows') == row['records_inserted']}
        available = [(year, month, reconciled[label]) for year, month, label in files
                     if reconciled.get(label) is not None]
        missing = [label for _, _, label in files if reconciled.get(label) is None]
        if not available:
            raise FileNotFoundError('Nenhuma partição Parquet publicada para o período solicitado')
        connection = duckdb.connect(':memory:')
        try:
            connection.execute('SET memory_limit = ?', [os.getenv('DUCKDB_MEMORY_LIMIT', '4GB')])
            connection.execute('SET threads = ?', [int(os.getenv('DUCKDB_THREADS', '2'))])
            temp = os.getenv('DUCKDB_TEMP_DIRECTORY')
            if temp:
                connection.execute('SET temp_directory = ?', [temp])
            paths = [str(path) for _, _, path in available]
            connection.read_parquet(paths).create_view('records')
            predicates, values = [], []
            for expression, value in (
                ('co_municipio_estabelecimento = ?', plan.municipality_code),
                ('upper(no_municipio_estabelecimento) = ?', plan.municipality_name.upper() if plan.municipality_name else None),
                ('co_vacina = ?', plan.vaccine_code),
                ('coalesce(tp_sexo_paciente,co_sexo) = ?', plan.sex),
                ('try_cast(nu_idade_paciente AS INTEGER) >= ?', plan.age_min),
                ('try_cast(nu_idade_paciente AS INTEGER) <= ?', plan.age_max),
            ):
                if value is not None:
                    predicates.append(expression); values.append(value)
            if plan.vaccine_text:
                predicates.append('(upper(coalesce(ds_vacina, sg_imunobiologico, ds_nome, \'\')) LIKE ? OR co_vacina IN (SELECT unnest(?)))')
                values.extend(['%' + plan.vaccine_text.upper() + '%', terminology.resolve_text(plan.vaccine_text)])
            where = ' WHERE ' + ' AND '.join(predicates) if predicates else ''
            if plan.operation == 'count':
                data = {'doses': connection.execute('SELECT count(*) FROM records' + where, values).fetchone()[0]}
            elif plan.operation == 'group':
                expression = GROUP.get(plan.group_by)
                if expression is None: raise ValueError('group_by inválido')
                total = connection.execute('SELECT count(*) FROM records' + where, values).fetchone()[0]
                grouped = connection.execute(f'SELECT {expression} AS value, count(*) AS n FROM records{where} GROUP BY 1 ORDER BY n DESC, value NULLS LAST LIMIT ?', [*values, min(plan.top_n, 100)]).fetchall()
                rows = [{'value': value, 'count': count} for value, count in grouped]
                if plan.group_by == 'vaccine':
                    rows = [{'code': value, 'count': count,
                             'display': (terminology.lookup(value) or {}).get('official_display'),
                             'official_display': (terminology.lookup(value) or {}).get('official_display'),
                             'definition': (terminology.lookup(value) or {}).get('definition'),
                             'definition_source': (terminology.lookup(value) or {}).get('definition_source'),
                             'terminology_conflict': bool((terminology.lookup(value) or {}).get('conflict')),
                             'source_displays': [], 'source_display_variants': 0} for value, count in grouped]
                data = {'group_by': plan.group_by, 'rows': rows, 'total_after_filters': total}
            elif plan.operation == 'timeseries':
                data = {'rows': [{'period': f'{year}-{month:02d}', 'doses': connection.execute(
                    'SELECT count(*) FROM read_parquet(?)' + where,
                    [[str(path) for y, m, path in available if (y, m) == (year, month)], *values]).fetchone()[0]}
                    for year, month in periods if any((y, m) == (year, month) for y, m, _ in available)]}
            else:
                row = connection.execute('''SELECT count(*), quantile_cont(days,0.5), quantile_cont(days,0.9), quantile_cont(days,0.95)
                    FROM (SELECT date_diff('second', try_cast(dt_vacina AS TIMESTAMP), try_cast(dt_entrada_rnds AS TIMESTAMP))/86400.0 AS days
                    FROM records''' + where + ''') WHERE days >= 0''', values).fetchone()
                data = dict(zip(('n_valid','median_days','p90_days','p95_days'), (row[0], *(round(v,3) if v is not None else None for v in row[1:]))))
        finally:
            connection.close()
        suppressed = disclosure.apply(plan.operation, data, self.min_cell_count)
        provenance = {'source': 'SI-PNI / Parquet', 'executor': 'duckdb', 'uf_partition': plan.uf,
                      'partitions': [str(path.parent.relative_to(path.parents[3])).replace('\\', '/')
                                     for _, _, path in available],
                      'partitions_consulted': len(available), 'missing_partitions': missing,
                      'elapsed_seconds': round(time.perf_counter()-started,3), 'microdata_sent_to_llm': False,
                      'disclosure_control': {'min_cell_count': self.min_cell_count, 'suppressed_cells': suppressed,
                                             'age_band_years': disclosure.AGE_BAND_YEARS}}
        return QueryResult(plan.operation, data, provenance,
                           ['Algumas partições mensais não estavam disponíveis: ' + ', '.join(missing)] if missing else [])
