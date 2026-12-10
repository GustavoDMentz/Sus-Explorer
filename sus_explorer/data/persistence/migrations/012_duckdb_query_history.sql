-- Keep historical rows while accepting only the current analytical executor for new writes.
ALTER TABLE query_history DROP CONSTRAINT query_history_executor_check;
ALTER TABLE query_history ADD CONSTRAINT query_history_executor_check
    CHECK (executor IN ('duckdb', 'unknown')) NOT VALID;

-- The retired acquisition queue remains stored for traceability, without active access.
REVOKE ALL ON acquisition_jobs FROM sus_explorer_reader, sus_explorer_runtime;
