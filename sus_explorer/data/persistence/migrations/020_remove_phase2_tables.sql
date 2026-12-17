-- Tables of the PostgreSQL analytical phase (ADR-0001), never written by the current
-- ingestion (ADR-0002) but still created, granted and "audited" (SW-05).
--
-- They are removed only when all of them are empty. A database that still holds rows
-- from that phase keeps every table unchanged and gets a warning: export or purge the
-- rows first (purge --scope partition), then remove the tables by hand if desired.
-- Shared trigger functions (reject_history_mutation protects datasus_purge_audit) stay.
DO $$
DECLARE
    remaining bigint;
BEGIN
    SELECT (SELECT count(*) FROM datasus_raw_record_observations)
         + (SELECT count(*) FROM datasus_raw_record_revisions)
         + (SELECT count(*) FROM immunization_records)
         + (SELECT count(*) FROM datasus_raw_records)
         + (SELECT count(*) FROM acquisition_jobs)
      INTO remaining;
    IF remaining = 0 THEN
        DROP TABLE datasus_raw_record_observations, datasus_raw_record_revisions,
                   immunization_records, datasus_raw_records, acquisition_jobs;
    ELSE
        RAISE WARNING 'Tabelas da fase PostgreSQL mantidas: % linha(s). Exporte ou expurgue antes de removê-las.',
            remaining;
    END IF;
END $$;
