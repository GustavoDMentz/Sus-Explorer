"""Purge must remove the published files, not only database rows."""
import os
from uuid import uuid4

import pytest
from psycopg import sql

from sus_explorer.data.persistence.database import connect
from sus_explorer.data.persistence.ingest_parquet import ingest_parquet_many
from sus_explorer.data.persistence.migrate import migrate
from sus_explorer.data.persistence.purge import PurgeError, purge

pytestmark = pytest.mark.skipif(os.getenv("SUS_EXPLORER_TEST_DB") != "1",
                                reason="Requires disposable PostgreSQL")

PARTITION = "ano=2026/mes=05/uf=RS"
REASON = "teste sintético de retenção"


def test_partition_and_stale_purges_remove_files(tmp_path, monkeypatch):
    schema = "purge_test_" + uuid4().hex
    root = tmp_path / "parquet"
    monkeypatch.setenv("PARQUET_DATA_DIR", str(root))
    monkeypatch.setenv("ETL_TRANSFORM_WORKERS", "1")
    source = tmp_path / "synthetic.csv"
    source.write_text("co_documento;co_vacina;dt_vacina;co_municipio_estabelecimento;sg_uf_estabelecimento\n"
                      "a;9;2026-05-01;431490;RS\nb;x;2026-05-01;431490;RS\n", "latin-1")
    with connect() as db:
        try:
            migrate(db, schema=schema)
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
            db.commit()
            for force in (False, True):  # the second run supersedes the first file
                ingest_parquet_many(source, year=2026, month=5, ufs=["RS"], resource_id="synthetic",
                                    connection=db, force=force)
            directory = root / PARTITION
            assert len(list(directory.glob("*.parquet"))) == 2
            for path in (*directory.glob("*.parquet"), *(root / ".rejected").iterdir()):
                os.utime(path, (0, 0))

            stale = purge(db, scope="stale_files", older_than_days=1, reason=REASON, execute=True)
            assert stale["parquet_files"] == 1 and len(list(directory.glob("*.parquet"))) == 1

            removed = purge(db, scope="partition", partition=PARTITION, reason=REASON, execute=True)
            assert removed["parquet_files"] == 1 and not list(directory.glob("*.parquet"))
            with pytest.raises(PurgeError, match="Nada encontrado"):
                purge(db, scope="partition", partition=PARTITION, reason=REASON, execute=True)
        finally:
            db.rollback()
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
            db.commit()
