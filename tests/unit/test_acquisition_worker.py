from contextlib import nullcontext
from uuid import uuid4

from sus_explorer.acquisition_worker import AcquisitionWorker


class _Result:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _Connection:
    def __init__(self):
        self.sql = []

    def transaction(self):
        return nullcontext()

    def execute(self, statement, _parameters=None):
        self.sql.append(statement)
        if "pg_try_advisory_lock" in statement:
            return _Result({"acquired": True})
        return _Result(None)


class _Jobs:
    def __init__(self, control="PAUSE"):
        self.connection = _Connection()
        self.control_value = control
        self.updates = []
        self.cancelled_queued = 0

    def cancel_queued(self):
        self.cancelled_queued += 1
        return 0

    def claim(self, **_kwargs):
        return {"id": uuid4(), "partitions": ["ano=2026/mes=05/uf=RS"]}

    def control(self, _job_id):
        return self.control_value

    def update(self, job_id, **kwargs):
        self.updates.append((job_id, kwargs))
        return {}


def test_worker_persists_pause_without_touching_catalog(monkeypatch):
    jobs = _Jobs("PAUSE")
    monkeypatch.setenv("ACQUISITION_LEASE_SECONDS", "900")
    worker = AcquisitionWorker(jobs, worker_id="test-worker")

    assert worker.run_once() is True
    assert jobs.cancelled_queued == 1
    assert jobs.updates[-1][1]["status"] == "PAUSED"
    assert any("pg_advisory_unlock" in sql for sql in jobs.connection.sql)


def test_worker_persists_cancel_without_starting_download(monkeypatch):
    jobs = _Jobs("CANCEL")
    monkeypatch.setenv("ACQUISITION_LEASE_SECONDS", "900")
    worker = AcquisitionWorker(jobs, worker_id="test-worker")

    assert worker.run_once() is True
    assert jobs.updates[-1][1]["status"] == "CANCELLED"
