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


def init_db(engine) -> None:
    from . import models  # noqa: F401 — import registers the mapped tables
    Base.metadata.create_all(engine)
    _create_triggers(engine)


def _create_triggers(engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(
            # Enforces the double-entry invariant at the database level: a
            # journal may not grow past its expected leg count, and its legs
            # must balance to zero when the final leg lands.
            "CREATE TRIGGER IF NOT EXISTS posting_validate "
            "AFTER INSERT ON posting "
            "BEGIN "
            "  SELECT CASE "
            "    WHEN (SELECT COUNT(*) FROM posting "
            "          WHERE journal_id = NEW.journal_id) "
            "         > (SELECT expected_legs FROM journal "
            "            WHERE id = NEW.journal_id) "
            "    THEN RAISE(ABORT, 'posting exceeds journal leg count') "
            "  END; "
            "  SELECT CASE "
            "    WHEN (SELECT COUNT(*) FROM posting "
            "          WHERE journal_id = NEW.journal_id) "
            "         = (SELECT expected_legs FROM journal "
            "            WHERE id = NEW.journal_id) "
            "     AND (SELECT COALESCE(SUM(CASE direction "
            "                     WHEN 'debit' THEN amount "
            "                     ELSE -amount END), 0) "
            "          FROM posting WHERE journal_id = NEW.journal_id) != 0 "
            "    THEN RAISE(ABORT, 'journal legs must balance to zero') "
            "  END; "
            "END")
        # Journal content is append-only: the sealed fields (hash, legs,
        # amounts, references) can never change. Status and posted_at are
        # lifecycle fields that transition pending → posted/cancelled.
        conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS journal_content_immutable "
            "BEFORE UPDATE ON journal "
            "WHEN NEW.entry_hash != OLD.entry_hash "
            "  OR NEW.prev_hash != OLD.prev_hash "
            "  OR NEW.expected_legs != OLD.expected_legs "
            "  OR NEW.dedupe_hash != OLD.dedupe_hash "
            "  OR NEW.type != OLD.type "
            "  OR NEW.currency != OLD.currency "
            "  OR NEW.occurred_on != OLD.occurred_on "
            "  OR NEW.client_ref != OLD.client_ref "
            "  OR NEW.reversal_of IS NOT OLD.reversal_of "
            "  OR NEW.hold_id IS NOT OLD.hold_id "
            "  OR NEW.fx_pair IS NOT OLD.fx_pair "
            "  OR NEW.fx_rate IS NOT OLD.fx_rate "
            "BEGIN SELECT RAISE(ABORT, 'journal content is append-only'); "
            "END")
        for table in ("journal", "posting", "audit_log"):
            for op in ("DELETE",):
                conn.exec_driver_sql(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} "
                    f"BEFORE {op} ON {table} "
                    f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); "
                    f"END")
        conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS posting_no_update "
            "BEFORE UPDATE ON posting "
            "BEGIN SELECT RAISE(ABORT, 'posting is append-only'); END")
        conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS audit_log_no_update "
            "BEFORE UPDATE ON audit_log "
            "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END")
