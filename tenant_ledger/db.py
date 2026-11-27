from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def make_engine(url: str):
    engine = create_engine(url, connect_args={"check_same_thread": False})
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):
            # pysqlite must not manage transactions itself: SQLAlchemy owns
            # BEGIN/COMMIT so SAVEPOINTs work as designed.
            dbapi_conn.isolation_level = None
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        @event.listens_for(engine, "begin")
        def _sqlite_begin(dbapi_conn):
            # write-intent transactions: concurrent writers serialize at
            # BEGIN instead of failing at read-snapshot upgrade
            raw = (getattr(dbapi_conn, "driver_connection", None)
                   or getattr(dbapi_conn, "connection", None)
                   or dbapi_conn)
            raw.execute("BEGIN IMMEDIATE")
    return engine


def make_sessionmaker(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)
