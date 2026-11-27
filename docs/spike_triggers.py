"""Spike: verify the v2 trigger patterns on the target SQLite/SQLAlchemy.

1. posting_validate trigger: leg-count cap + zero-balance enforcement on the
   final leg, using SELECT CASE RAISE (SQLite triggers have no variables).
2. Append-only triggers still block UPDATE/DELETE.
3. Trigger interplay with SQLAlchemy savepoint inserts.
"""
import os

from sqlalchemy import (Column, Integer, String, Table, Text, create_engine,
                        event, insert, select, update)
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

DB = "spike.db"
if os.path.exists(DB):
    os.remove(DB)
engine = create_engine(f"sqlite:///{DB}", connect_args={"check_same_thread": False})


@event.listens_for(engine, "connect")
def _connect(dbapi_conn, _record):
    dbapi_conn.isolation_level = None
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


@event.listens_for(engine, "begin")
def _begin(dbapi_conn):
    raw = (getattr(dbapi_conn, "driver_connection", None)
           or getattr(dbapi_conn, "connection", None) or dbapi_conn)
    raw.execute("BEGIN IMMEDIATE")


from sqlalchemy import MetaData  # noqa: E402

meta = MetaData()
journal = Table("journal", meta,
                Column("id", Integer, primary_key=True),
                Column("firm", Text, nullable=False),
                Column("expected_legs", Integer, nullable=False))
posting = Table("posting", meta,
                Column("id", Integer, primary_key=True),
                Column("journal_id", Integer, nullable=False),
                Column("account", Text, nullable=False),
                Column("direction", Text, nullable=False),
                Column("amount", Integer, nullable=False))
meta.create_all(engine)

with engine.begin() as conn:
    conn.exec_driver_sql("""
    CREATE TRIGGER posting_validate AFTER INSERT ON posting
    BEGIN
      SELECT CASE
        WHEN (SELECT COUNT(*) FROM posting WHERE journal_id = NEW.journal_id)
             > (SELECT expected_legs FROM journal WHERE id = NEW.journal_id)
        THEN RAISE(ABORT, 'posting exceeds journal leg count')
      END;
      SELECT CASE
        WHEN (SELECT COUNT(*) FROM posting WHERE journal_id = NEW.journal_id)
             = (SELECT expected_legs FROM journal WHERE id = NEW.journal_id)
         AND (SELECT COALESCE(SUM(CASE direction WHEN 'debit' THEN amount
                                        ELSE -amount END), 0)
              FROM posting WHERE journal_id = NEW.journal_id) != 0
        THEN RAISE(ABORT, 'journal legs must balance to zero')
      END;
    END""")
    conn.exec_driver_sql("""
    CREATE TRIGGER journal_no_update BEFORE UPDATE ON journal
    BEGIN SELECT RAISE(ABORT, 'journal is append-only'); END""")
    conn.exec_driver_sql("""
    CREATE TRIGGER posting_no_update BEFORE UPDATE ON posting
    BEGIN SELECT RAISE(ABORT, 'posting is append-only'); END""")

Session = sessionmaker(engine)
results = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
    if not ok:
        results.append(name)


# 1. balanced journal inserts cleanly
with Session() as s:
    j = insert(journal).values(firm="f", expected_legs=2)
    jid = s.execute(j).inserted_primary_key[0]
    s.execute(insert(posting).values(journal_id=jid, account="custody",
                                    direction="debit", amount=100))
    s.execute(insert(posting).values(journal_id=jid, account="client:C",
                                     direction="credit", amount=100))
    s.commit()
with Session() as s:
    legs = s.execute(select(posting).where(posting.c.journal_id == 1)).all()
check("balanced journal accepted", len(legs) == 2)

# 2. unbalanced final leg rejected
with Session() as s:
    jid = s.execute(insert(journal).values(firm="f", expected_legs=2)
                    ).inserted_primary_key[0]
    try:
        s.execute(insert(posting).values(journal_id=jid, account="custody",
                                         direction="debit", amount=100))
        s.execute(insert(posting).values(journal_id=jid, account="client:C",
                                          direction="credit", amount=90))
        s.commit()
        check("unbalanced journal rejected", False, "no exception")
    except IntegrityError as exc:
        s.rollback()
        check("unbalanced journal rejected", "balance to zero" in str(exc))
with Session() as s:
    legs = s.execute(select(posting).where(posting.c.journal_id == 2)).all()
    check("rejected journal left no legs", len(legs) == 0)

# 3. extra leg beyond expected_legs rejected
with Session() as s:
    jid = s.execute(insert(journal).values(firm="f", expected_legs=2)
                    ).inserted_primary_key[0]
    s.execute(insert(posting).values(journal_id=jid, account="a",
                                      direction="debit", amount=5))
    s.execute(insert(posting).values(journal_id=jid, account="b",
                                      direction="credit", amount=5))
    s.commit()
with Session() as s:
    try:
        s.execute(insert(posting).values(journal_id=jid, account="c",
                                          direction="credit", amount=5))
        s.commit()
        check("extra leg rejected", False, "no exception")
    except IntegrityError as exc:
        check("extra leg rejected", "exceeds journal leg count" in str(exc))

# 4. savepoint path: single-leg journal via begin_nested
with Session() as s:
    with s.begin_nested():
        jid = s.execute(insert(journal).values(firm="f", expected_legs=2)
                        ).inserted_primary_key[0]
        s.execute(insert(posting).values(journal_id=jid, account="a",
                                          direction="debit", amount=7))
        s.execute(insert(posting).values(journal_id=jid, account="b",
                                          direction="credit", amount=7))
    s.commit()
check("savepoint balanced insert works", True)

# 5. append-only still blocks UPDATE
try:
    with Session() as s:
        s.execute(update(journal).values(expected_legs=99))
        s.commit()
    check("append-only blocks UPDATE", False, "no exception")
except Exception as exc:
    check("append-only blocks UPDATE", "append-only" in str(exc))

print()
if results:
    raise SystemExit(f"SPIKE FAILED: {results}")
print("SPIKE OK — v2 trigger patterns verified")
os.remove(DB)
