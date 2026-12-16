-- Hardening after the security audit.
--
-- 1. The application no longer reads the legacy record tables, so the reader loses them.
--    The data stays for the schema owner until it is purged.
REVOKE SELECT ON datasus_raw_records, datasus_raw_record_revisions,
    datasus_raw_record_observations, immunization_records FROM sus_explorer_reader;

-- 2. Document indexing fetches external HTML and talks to the model server: give it a
--    group that can only write the RAG tables, instead of the superuser migrator.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sus_explorer_indexer') THEN
        CREATE ROLE sus_explorer_indexer NOLOGIN NOINHERIT NOSUPERUSER
            NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
END
$$;
ALTER ROLE sus_explorer_indexer NOLOGIN NOINHERIT NOSUPERUSER
    NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
REVOKE sus_explorer_migrator, sus_explorer_runtime, sus_explorer_reader, sus_explorer_history
    FROM sus_explorer_indexer;

DO $$
BEGIN
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO sus_explorer_indexer', current_schema());
END
$$;
GRANT SELECT, INSERT, UPDATE ON knowledge_documents, knowledge_indexing_attempts TO sus_explorer_indexer;
GRANT SELECT, INSERT, UPDATE, DELETE ON knowledge_chunks TO sus_explorer_indexer;

-- 3. Purges also remove published files, including ones no run references any more.
ALTER TABLE datasus_purge_audit DROP CONSTRAINT datasus_purge_audit_scope_check;
ALTER TABLE datasus_purge_audit ADD CONSTRAINT datasus_purge_audit_scope_check
    CHECK (scope IN ('partition', 'old_revisions', 'stale_files'));
ALTER TABLE datasus_purge_audit DROP CONSTRAINT purge_scope_target;
ALTER TABLE datasus_purge_audit ADD CONSTRAINT purge_scope_target CHECK (
    (scope = 'partition' AND partition IS NOT NULL AND older_than_days IS NULL)
    OR (scope IN ('old_revisions', 'stale_files') AND partition IS NULL AND older_than_days IS NOT NULL));
