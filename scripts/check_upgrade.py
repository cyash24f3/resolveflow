"""Exercise a populated 003 → head → 003 → head migration in a temporary schema."""

from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from resolveflow.settings import get_settings
from resolveflow.storage.db import engine
from resolveflow.storage.models import Order, record
from resolveflow.storage.seed import seed


def main():
    url = make_url(get_settings().database_url)
    if url.host not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit("Use a disposable local PostgreSQL database.")
    schema = "upgrade_" + uuid4().hex
    with engine().begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = create_engine(url.update_query_dict({"options": "-csearch_path=" + schema}))
    try:
        with patch("resolveflow.storage.db.engine", return_value=isolated):
            cfg = Config("alembic.ini")
            command.upgrade(cfg, "003")
            with Session(isolated) as s, s.begin():
                seed(s)
                s.flush()
                records = [record(row) for row in s.scalars(select(Order).order_by(Order.id))]
                assert records
                s.execute(
                    text("""INSERT INTO runs
                 (id, workspace,actor,customer_id,request_key,request_hash,request,mode,status,facts,state,final,created_at,updated_at)
                 VALUES ('r','demo','operator','C-100','key','hash','Where is ORD-1001?','baseline','queued','{}','{}','{}',now(),now())""")
                )
                s.execute(
                    text("""INSERT INTO jobs(id,run_id,status,stage,attempts,available_at)
                              VALUES ('j','r','queued','queued',0,now())""")
                )
            for rev in ("head", "003", "head"):
                (command.upgrade if rev == "head" else command.downgrade)(cfg, rev)
                with Session(isolated) as s:
                    assert records == [
                        record(row) for row in s.scalars(select(Order).order_by(Order.id))
                    ]
                    assert s.scalar(text("SELECT status FROM jobs WHERE id='j'")) == "queued"
                if rev == "head":
                    # Statement triggers must reject edits even on an empty ledger.
                    for statement in (
                        "UPDATE effects SET quantity=0",
                        "DELETE FROM effects",
                        "TRUNCATE effects CASCADE",
                    ):
                        try:
                            with isolated.begin() as conn:
                                conn.execute(text(statement))
                        except DBAPIError as exc:
                            assert "Committed effects are append-only" in str(exc)
                        else:
                            raise AssertionError("Effect ledger mutation was allowed")
        print("Orders and pending work survived upgrade, rollback and re-upgrade.")
    finally:
        isolated.dispose()
        with engine().begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


if __name__ == "__main__":
    main()
