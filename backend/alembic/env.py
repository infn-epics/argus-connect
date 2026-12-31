from alembic import context
from sqlalchemy import create_engine, text

from app import models  # noqa: F401  (the tables register themselves)
from app.config import database_url
from app.db import Base

# Several replicas start together: only one migrates, the others wait and find it done.
LOCK = 727274001


def run() -> None:
    engine = create_engine(database_url())
    with engine.connect() as conn:
        conn.execute(text("select pg_advisory_lock(:k)"), {"k": LOCK})
        conn.commit()
        try:
            context.configure(connection=conn, target_metadata=Base.metadata, compare_type=True)
            with context.begin_transaction():
                context.run_migrations()
            conn.commit()
        finally:
            conn.rollback()
            conn.execute(text("select pg_advisory_unlock(:k)"), {"k": LOCK})
            conn.commit()
    engine.dispose()


run()
