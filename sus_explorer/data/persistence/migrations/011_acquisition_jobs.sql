-- Persisted, operator-authorized acquisition queue. The reader can create a job
-- and request a control action, but only the ingestion runtime can advance it.
CREATE TABLE acquisition_jobs (
    id uuid PRIMARY KEY,
    request_key text NOT NULL CHECK (request_key ~ '^[0-9a-f]{64}$'),
    source text NOT NULL CHECK (source IN ('opendatasus_csv')),
    partitions jsonb NOT NULL CHECK (jsonb_typeof(partitions) = 'array' AND jsonb_array_length(partitions) > 0),
    status text NOT NULL DEFAULT 'QUEUED' CHECK (status IN (
        'QUEUED', 'DISCOVERING_SOURCE', 'DOWNLOADING', 'VALIDATING',
        'IMPORTING', 'RECONCILING', 'PAUSED', 'SUCCESS', 'FAILED', 'CANCELLED'
    )),
    control_requested text NOT NULL DEFAULT 'NONE' CHECK (control_requested IN ('NONE', 'PAUSE', 'RESUME', 'CANCEL')),
    expected_bytes bigint CHECK (expected_bytes IS NULL OR expected_bytes >= 0),
    bytes_received bigint NOT NULL DEFAULT 0 CHECK (bytes_received >= 0),
    records_processed bigint NOT NULL DEFAULT 0 CHECK (records_processed >= 0),
    records_persisted bigint NOT NULL DEFAULT 0 CHECK (records_persisted >= 0),
    source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(source_metadata) = 'object'),
    checkpoints jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(checkpoints) = 'object'),
    error_summary text CHECK (error_summary IS NULL OR char_length(error_summary) <= 2048),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    worker_id text CHECK (worker_id IS NULL OR worker_id ~ '^[A-Za-z0-9_.-]{1,128}$'),
    lease_expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    CONSTRAINT acquisition_job_finish_status CHECK (
        (status IN ('SUCCESS', 'FAILED', 'CANCELLED') AND finished_at IS NOT NULL)
        OR (status NOT IN ('SUCCESS', 'FAILED', 'CANCELLED') AND finished_at IS NULL)
    )
);

CREATE UNIQUE INDEX acquisition_jobs_active_request_key_idx
    ON acquisition_jobs (request_key)
    WHERE status IN ('QUEUED', 'DISCOVERING_SOURCE', 'DOWNLOADING', 'VALIDATING',
                     'IMPORTING', 'RECONCILING', 'PAUSED');
CREATE INDEX acquisition_jobs_queue_idx
    ON acquisition_jobs (status, created_at);

ALTER TABLE acquisition_jobs OWNER TO sus_explorer_migrator;
REVOKE ALL ON acquisition_jobs FROM PUBLIC;

DO $$
DECLARE
    schema_name text := current_schema();
BEGIN
    EXECUTE format('GRANT SELECT, INSERT ON %I.acquisition_jobs TO sus_explorer_reader', schema_name);
    EXECUTE format('GRANT UPDATE (control_requested, updated_at) ON %I.acquisition_jobs TO sus_explorer_reader', schema_name);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE ON %I.acquisition_jobs TO sus_explorer_runtime', schema_name);
END
$$;
