from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import settings

# A database whose machine is gone does not refuse, it says nothing: give up after seconds and answer 503, instead of
# holding every request for the minutes that TCP would wait.
engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=settings.pool_size, max_overflow=settings.pool_size,
                       connect_args={"connect_timeout": 5, "tcp_user_timeout": 15000})
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
