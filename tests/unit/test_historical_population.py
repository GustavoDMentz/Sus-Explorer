from contextlib import nullcontext

from sus_explorer.historical_population import (
    BENCHMARK_PARTITIONS, enqueue_next, next_resource, summary,
)


class _Result:
    def __init__(self, rows): self.rows = rows
    def fetchall(self): return self.rows


class _Connection:
    def __init__(self, rows): self.rows = rows
    def execute(self, *_args): return _Result(self.rows)
    def transaction(self): return nullcontext()


def _manifest(**overrides):
    return {'checked_at': '2026-12-03T00:00:00+00:00', 'errors': {}, 'competences': [{
        'year': 2020, 'month': 1, 'state': 'available', 'content_length': 1,
        'resource_id': 'official', 'url': 'https://example.invalid/a.zip',
    }], **overrides}


def test_next_resource_uses_catalogue_and_only_missing_ufs(tmp_path, monkeypatch):
    monkeypatch.setenv('PARQUET_DATA_DIR', str(tmp_path))
    file = tmp_path / 'ano=2020/mes=01/uf=AC/data.parquet'
    file.parent.mkdir(parents=True)
    file.touch()
    rows = [{'metadata': {'partition': 'ano=2020/mes=01/uf=AC', 'source_rows': 2,
                           'parquet_rows': 2, 'storage': 'parquet', 'parquet_path': str(file)},
             'status': 'SUCCESS', 'records_received': 2, 'records_inserted': 2}]
    item, _ = next_resource(_Connection(rows), catalogue=lambda **_kw: _manifest())
    assert item['partitions'][0] == 'ano=2020/mes=01/uf=AL'
    assert 'ano=2020/mes=01/uf=AC' not in item['partitions']
    assert len(item['partitions']) == 26


def test_summary_never_claims_unavailable_as_historical_coverage():
    report = summary(_Connection([]), catalogue=lambda **_kw: _manifest())
    assert report['resources_discovered'] == 1
    assert report['partitions_reconciled'] == 0
    assert report['partitions_pending'] == 27


def test_enqueue_next_requires_all_benchmark_partitions(tmp_path, monkeypatch):
    monkeypatch.setenv('PARQUET_DATA_DIR', str(tmp_path))
    for label in BENCHMARK_PARTITIONS:
        file = tmp_path / label / 'data.parquet'
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    class Jobs:
        def __init__(self): self.connection = _Connection([]); self.created = []
        def create_or_get(self, partitions): self.created.append(partitions); return {'partitions': partitions}
    jobs = Jobs()
    assert enqueue_next(jobs, catalogue=lambda **_kw: _manifest()) is None
    assert jobs.created == []

    jobs.connection.rows = [
        {'metadata': {'partition': label, 'source_rows': 1, 'parquet_rows': 1,
                      'storage': 'parquet', 'parquet_path': str(tmp_path / label / 'data.parquet')},
         'status': 'SUCCESS', 'records_received': 1, 'records_inserted': 1}
        for label in BENCHMARK_PARTITIONS
    ]
    queued = enqueue_next(jobs, catalogue=lambda **_kw: _manifest())
    assert queued['partitions'][0] == 'ano=2020/mes=01/uf=AC'
