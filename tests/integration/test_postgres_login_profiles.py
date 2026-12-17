"""Least-privilege logins against a real PostgreSQL (see README.md).

Mirrors scripts/postgres/init/10-app-roles.sh: one login per group role. The dedicated
migrator login is a superuser because immutable migration 002 changes role attributes.
"""
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from sus_explorer.data.persistence import database
from sus_explorer.data.persistence.database import connect, connect_migrator
from sus_explorer.data.persistence.migrate import migrate
from sus_explorer.data.persistence.purge import purge
from sus_explorer.schemas import QueryPlan

pytestmark = pytest.mark.skipif(
    os.getenv("SUS_EXPLORER_TEST_DB") != "1",
    reason="Set SUS_EXPLORER_TEST_DB=1 with a disposable PostgreSQL database",
)

GROUPS = ("sus_explorer_migrator", "sus_explorer_runtime", "sus_explorer_reader", "sus_explorer_history",
          "sus_explorer_indexer")
PASSWORD = "disposable-profile-password"


def denied(connection, statement, values=()):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection.transaction():
            connection.execute(statement, values)


@pytest.fixture
def profiles(monkeypatch):
    suffix = uuid4().hex[:12]
    logins = {"migrator": f"adm_{suffix}", "ingest": f"ing_{suffix}",
              "history": f"his_{suffix}", "reader": f"rdr_{suffix}", "indexer": f"idx_{suffix}"}
    schema = "profiles_test_" + uuid4().hex
    database_name = os.environ["POSTGRES_DB"]
    superuser = connect()
    for group in GROUPS:
        superuser.execute(sql.SQL(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {name}) THEN "
            "CREATE ROLE {ident} NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOREPLICATION NOBYPASSRLS; END IF; END $$").format(
                name=sql.Literal(group), ident=sql.Identifier(group)))
    superuser.execute("CREATE EXTENSION IF NOT EXISTS vector")
    attributes = {profile: ("SUPERUSER" if profile == "migrator" else "NOSUPERUSER")
                  for profile in logins}
    groups = {"migrator": "sus_explorer_migrator", "ingest": "sus_explorer_runtime",
              "history": "sus_explorer_history", "reader": "sus_explorer_reader",
              "indexer": "sus_explorer_indexer"}
    for profile, login in logins.items():
        superuser.execute(sql.SQL("CREATE ROLE {} LOGIN {} NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD {}").format(
            sql.Identifier(login), sql.SQL(attributes[profile]), sql.Literal(PASSWORD)))
    for profile, group in groups.items():
        superuser.execute(sql.SQL("GRANT {} TO {}").format(
            sql.Identifier(group), sql.Identifier(logins[profile])))
        # The bootstrap script revokes CONNECT from PUBLIC: grant it, as it does.
        superuser.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(database_name), sql.Identifier(logins[profile])))
    superuser.commit()

    def login_connection(profile):
        return psycopg.connect(
            host=os.environ["POSTGRES_HOST"], port=os.environ["POSTGRES_PORT"], dbname=database_name,
            user=logins[profile], password=PASSWORD, options=f"-c search_path={schema},pg_catalog",
            row_factory=dict_row)

    for profile, login in logins.items():
        monkeypatch.setenv(f"POSTGRES_{profile.upper()}_USER", login)
        monkeypatch.setenv(f"POSTGRES_{profile.upper()}_PASSWORD", PASSWORD)
    monkeypatch.setenv("POSTGRES_SCHEMA", schema)
    try:
        yield superuser, login_connection, schema, logins
    finally:
        superuser.rollback()
        superuser.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
        for login in logins.values():
            superuser.execute(sql.SQL("DROP OWNED BY {} CASCADE").format(sql.Identifier(login)))
            superuser.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))
        superuser.commit()
        superuser.close()


def test_migrations_run_as_the_migrator_profile_and_leave_every_table_to_its_group(profiles):
    superuser, login_connection, schema, _ = profiles
    with login_connection("migrator") as admin:
        applied = migrate(admin, schema=schema)
        assert migrate(admin, schema=schema) == []
    assert applied[-1] == "020_remove_phase2_tables.sql" and len(applied) == 20
    owners = {row["tablename"]: row["tableowner"] for row in superuser.execute(
        "SELECT tablename, tableowner FROM pg_tables WHERE schemaname = %s", (schema,)).fetchall()}
    owners.pop("schema_migrations", None)             # bookkeeping table, created by the runner
    # A fresh database holds no phase-2 rows, so migration 020 removed those tables (SW-05).
    assert not {"datasus_raw_records", "immunization_records", "acquisition_jobs"} & set(owners)
    assert owners and set(owners.values()) == {"sus_explorer_migrator"}     # includes the RAG tables (010)


def _migrated(profiles):
    superuser, _, schema, _ = profiles
    migrate(superuser, schema=schema)
    superuser.commit()


def test_reader_profile_is_read_only_everywhere(profiles):
    _migrated(profiles)
    _, login_connection, _, _ = profiles
    with login_connection("reader") as reader:
        for table in ("datasus_ingestion_runs", "knowledge_documents", "knowledge_chunks"):
            assert reader.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == 0
        denied(reader, "SELECT count(*) FROM knowledge_indexing_attempts")
        denied(reader, "INSERT INTO knowledge_documents (title, source, source_type, original_reference, "
                       "content_hash, embedding_model) VALUES ('t','s','markdown','r','" + "a" * 64 + "','m')")
        denied(reader, "INSERT INTO query_history DEFAULT VALUES")
        denied(reader, "INSERT INTO datasus_ingestion_runs DEFAULT VALUES")
        denied(reader, "DELETE FROM datasus_ingestion_runs")
        denied(reader, "CREATE TABLE attacker_table (id integer)")


def test_indexer_login_writes_only_the_knowledge_tables(profiles):
    _migrated(profiles)
    _, login_connection, _, _ = profiles
    with login_connection("indexer") as indexer:
        indexer.execute("""INSERT INTO knowledge_documents (title, source, source_type, original_reference,
            content_hash, content, embedding_model) VALUES ('t', 's', 'text', 'r', %s, 'texto', 'm')""", ("a" * 64,))
        indexer.commit()
        assert not indexer.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()["rolsuper"]
        denied(indexer, "DELETE FROM knowledge_documents")
        denied(indexer, "SELECT count(*) FROM query_history")
        denied(indexer, "SELECT count(*) FROM datasus_ingestion_runs")
        denied(indexer, "CREATE TABLE attacker_table (id integer)")


def test_history_login_writes_history_only(profiles):
    _migrated(profiles)
    _, login_connection, _, _ = profiles
    with login_connection("history") as history:
        history.execute("""INSERT INTO query_history (id, operation, parameters, executor, status, duration_ms, provenance)
            VALUES (%s, 'count', '{}'::jsonb, 'duckdb', 'SUCCESS', 1, '{}'::jsonb)""", (uuid4(),))
        history.commit()
        assert history.execute("SELECT count(*) AS n FROM query_history").fetchone()["n"] == 1
        denied(history, "SELECT count(*) FROM datasus_ingestion_runs")
        denied(history, "INSERT INTO datasus_purge_audit DEFAULT VALUES")
        denied(history, "DELETE FROM query_history")
        denied(history, "UPDATE analytical_result_versions SET result_hash = repeat('a', 64)")
        denied(history, "TRUNCATE analytical_result_versions")
        denied(history, "SELECT count(*) FROM knowledge_documents")


def test_ingest_login_cannot_read_the_rag_tables(profiles):
    _migrated(profiles)
    _, login_connection, _, _ = profiles
    with login_connection("ingest") as ingest:
        denied(ingest, "SELECT count(*) FROM knowledge_documents")
        denied(ingest, "DROP TABLE datasus_ingestion_runs")
        denied(ingest, "DELETE FROM datasus_purge_audit")


def test_migrator_login_is_scoped_to_migration_jobs_and_owns_schema_objects(profiles):
    _migrated(profiles)
    _, login_connection, _, _ = profiles
    with login_connection("migrator") as admin:
        admin.execute("""INSERT INTO knowledge_documents (title, source, source_type, original_reference,
            content_hash, content, embedding_model) VALUES ('t', 's', 'markdown', 'r', %s, 'texto', 'm')""", ("a" * 64,))
        admin.commit()
        assert admin.execute("SELECT count(*) AS n FROM knowledge_documents").fetchone()["n"] == 1
        assert admin.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()["rolsuper"]
    with login_connection("reader") as reader:
        assert not reader.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()["rolsuper"]


def test_connect_resolves_each_profile_to_its_login_and_only_migrator_is_superuser(profiles):
    _migrated(profiles)
    _, _, _, logins = profiles
    for profile in ("reader", "ingest", "history", "indexer", "migrator"):
        with database.connect(profile) as connection:
            assert connection.execute("SELECT current_user AS u").fetchone()["u"] == logins[profile]
            is_superuser = connection.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()["rolsuper"]
            assert is_superuser is (profile == "migrator")


def test_phase2_tables_with_rows_are_kept(profiles, tmp_path):
    # SW-05: migration 020 only removes the phase-2 tables when all are empty.
    import shutil
    from sus_explorer.data.persistence.migrate import MIGRATIONS

    superuser, _, schema, _ = profiles
    earlier = tmp_path / "until_019"
    earlier.mkdir()
    for path in sorted(MIGRATIONS.glob("0[01][0-9]_*.sql")):
        shutil.copy(path, earlier / path.name)
    migrate(superuser, earlier, schema=schema)
    superuser.execute(sql.SQL("""INSERT INTO {}.acquisition_jobs (id, request_key, source, partitions)
                         VALUES (%s, %s, 'opendatasus_csv', '["ano=2026/mes=05/uf=RS"]')""").format(
                          sql.Identifier(schema)), (uuid4(), "a" * 64))
    superuser.commit()
    assert migrate(superuser, schema=schema) == ["020_remove_phase2_tables.sql"]
    superuser.commit()
    kept = {row["tablename"] for row in superuser.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = %s", (schema,)).fetchall()}
    assert {"acquisition_jobs", "datasus_raw_records", "immunization_records"} <= kept
