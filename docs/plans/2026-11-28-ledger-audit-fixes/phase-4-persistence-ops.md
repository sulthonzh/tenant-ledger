# Phase 4 — Persistence & Ops Safety: Migrations, Backup/Restore, Simulator Lock

> **Status: PROPOSED — NOT APPROVED.** Requires CHOICE-11 sign-off and
> the pre-implementation gate before any code change. Code below is the
> proposed implementation; RED expectations are derived from cited source
> lines and must be confirmed by the executor at RED time.

**Dependencies:** Phases 2-3 landed and green (migration 2 backfills the
column Phase 3 Task 5 introduces; the trigger bodies Phase 2/3 create are
presumed present).

**Verified defects (commit 4e4475f):**
- `journal_content_immutable` WHEN clause omits `memo`, `external_id`,
  `idempotency_key`, `source` (`db.py:78-89`) although `memo`,
  `external_id`, `source` are in the hash canonical (`journals.py:115-122`)
  — a memo-only UPDATE passes the trigger and silently desyncs the hash
  (masked today by `test_db.py:129-134`, which co-updates entry_hash).
  `idempotency_key` is NOT in the canonical at all, so its mutation is
  undetectable by verification — the trigger guard is its only protection.
- `CREATE TRIGGER IF NOT EXISTS` means trigger BODY changes never reach
  existing databases (`db.py:50, 76`); `create_all` never ALTERs existing
  tables (`db.py:38-41`) — no migration mechanism exists.
- No backup/restore/migration tooling anywhere in the repo.
- `ops/simulator/app.py:42` references `logger`, never defined in that
  module (the module's only `logger` reference; no `import logging`) — the
  stale-lock auto-release path (commit `10cbbe6`) raises `NameError`, so
  the advertised auto-recovery 500s instead.

**Corrections vs the previous revision (this file, gate finding 5):**
1. **Migrations reduced from three to two.** New trigger NAMES (Phase 2/3
   statement-table guards) self-deploy to live databases at the next
   startup: `init_db` runs `_create_triggers` with
   `CREATE TRIGGER IF NOT EXISTS` (`main.py:23`, `db.py:38-41`) and the
   names are new. Only two things genuinely need versioned migrations:
   a trigger BODY change (v1 -> v2, IF NOT EXISTS short-circuits it) and
   the new COLUMN + unique index + backfill. The previous "Migration 2:
   statement triggers" is deleted with this rationale.
2. **Backfill-vs-trigger conflict discovered and resolved:** Phase 2's
   `statement_no_update` trigger would abort migration 2's backfill
   UPDATEs. Migration 2 drops the two statement guards, backfills, and
   recreates them (bodies byte-identical to db.py's loop).
3. **Import-cycle hazard resolved:** `db.py` imports `migrations` at
   module level (safe — migrations imports only sqlalchemy/logging at
   module level), while `migrations._migration_2` imports
   `reconciliation.statement_content_hash` INSIDE the function
   (module-level would cycle: migrations -> reconciliation -> models ->
   db -> migrations, with `db.Base` undefined at that point).
4. Complete implementation code for every task.
5. **Gate cycle-2 fix:** `test_migration_1_blocks_the_updates_v1_permitted`
   previously seeded a `Journal(firm_id="f")` without inserting the Firm
   row — `Journal.firm_id` is a real FK (`models.py:73`) and
   `make_engine` enforces `PRAGMA foreign_keys=ON` (`db.py:20`), so the
   seed itself raised IntegrityError. The test now inserts the firm first
   (the same pattern `tests/test_db.py:58` uses).

---

## Task 1 — Versioned migration runner (CHOICE-11: `PRAGMA user_version`)

- [ ] **Step 1: Write the failing tests** — new file
  `tests/test_migrations.py`:

```python
"""Versioned migrations: trigger v2 extends the guarded field set to the
hash canonical's; statement.content_hash backfills; old hashes survive."""
import pytest
from sqlalchemy import insert, text, update
from sqlalchemy.exc import IntegrityError

from tenant_ledger import models
from tenant_ledger.db import init_db, make_engine, make_sessionmaker
from tenant_ledger.journals import verify_chain
from tenant_ledger.migrations import MIGRATIONS, apply_migrations
from tenant_ledger.service import provision_firm

_V1_TRIGGER = (
    "CREATE TRIGGER journal_content_immutable BEFORE UPDATE ON journal "
    "WHEN NEW.entry_hash != OLD.entry_hash OR NEW.prev_hash != "
    "OLD.prev_hash OR NEW.expected_legs != OLD.expected_legs OR "
    "NEW.dedupe_hash != OLD.dedupe_hash OR NEW.type != OLD.type OR "
    "NEW.currency != OLD.currency OR NEW.occurred_on != OLD.occurred_on "
    "OR NEW.client_ref != OLD.client_ref OR NEW.reversal_of IS NOT "
    "OLD.reversal_of OR NEW.hold_id IS NOT OLD.hold_id OR NEW.fx_pair "
    "IS NOT OLD.fx_pair OR NEW.fx_rate IS NOT OLD.fx_rate BEGIN SELECT "
    "RAISE(ABORT, 'journal content is append-only'); END")


@pytest.fixture()
def env(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/ledger.db")
    init_db(engine)
    return engine, make_sessionmaker(engine)


def _downgrade_to_v1(engine):
    """Simulate a live database created by pre-migration code."""
    with engine.begin() as conn:
        conn.execute(text("DROP TRIGGER journal_content_immutable"))
        conn.execute(text(_V1_TRIGGER))
        conn.execute(text("PRAGMA user_version = 0"))


def test_migration_1_blocks_the_updates_v1_permitted(env):
    engine, factory = env
    _downgrade_to_v1(engine)
    with factory() as db:
        # Journal.firm_id is a real FK (models.py:73) and make_engine
        # sets PRAGMA foreign_keys=ON (db.py:20) — the firm row must
        # exist before the journal insert.
        db.execute(insert(models.Firm).values(id="f", name="F"))
        db.flush()
        db.add(models.Journal(
            firm_id="f", type="deposit", client_ref="C-001",
            currency="USD", occurred_on="2026-01-01", source="api",
            memo="original", dedupe_hash="h1", expected_legs=2,
            prev_hash="0" * 64, entry_hash="e1", created_by="t"))
        db.commit()
    # the v1 gap: a memo-only UPDATE commits (masked today by
    # test_db.py:129-134 co-updating entry_hash)
    with factory() as db:
        db.execute(update(models.Journal).values(memo="tampered"))
        db.commit()
    with factory() as db:
        assert db.execute(text(
            "SELECT memo FROM journal WHERE id = 1")).scalar() \
            == "tampered"
    # the live-DB upgrade: user_version reset to 0, apply_migrations
    # drops v1 and installs v2
    apply_migrations(engine)
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(update(models.Journal).values(memo="again"))
            db.commit()
    with engine.begin() as conn:
        version = conn.execute(text("PRAGMA user_version")).scalar()
    assert version == len(MIGRATIONS)


def test_migrations_preserve_old_hashes(env):
    engine, factory = env
    firm_id = provision_firm(factory, "Acme Advisory")["firm_id"]
    from tenant_ledger.journals import (create_journal,
                                        create_movement_legs)
    with factory() as db:
        legs = create_movement_legs(db, firm_id, "deposit", "C-001",
                                    "USD", 10000)
        create_journal(db, firm_id=firm_id, actor="t", jtype="deposit",
                       client_ref="C-001", currency="USD",
                       occurred_on="2026-01-01", source="api", legs=legs,
                       dedupe_hash="real-1")
        db.commit()
    _downgrade_to_v1(engine)
    apply_migrations(engine)
    with factory() as db:
        report = verify_chain(db, firm_id)
    assert report["intact"] is True, report
    assert report["journals"] == 1


def test_migration_2_backfills_statement_content_hash(env):
    engine, factory = env
    with factory() as db:
        db.execute(text("INSERT INTO firm (id, name) VALUES ('f', 'F')"))
        db.execute(text(
            "INSERT INTO statement (firm_id, source_label, imported_at, "
            "imported_by, line_count) VALUES ('f', 'custodian', "
            "'2026-01-01T00:00:00+00:00', 't', 1)"))
        db.execute(text(
            "INSERT INTO statement_line (statement_id, firm_id, "
            "client_ref, type, amount, currency, occurred_on, "
            "external_id) VALUES (1, 'f', 'C-001', 'deposit', 10000, "
            "'USD', '2026-01-15', 'x-1')"))
        db.commit()
    with engine.begin() as conn:
        conn.execute(text("PRAGMA user_version = 1"))
    apply_migrations(engine)
    with factory() as db:
        stored = db.execute(text(
            "SELECT content_hash FROM statement WHERE id = 1")).scalar()
    from tenant_ledger.reconciliation import statement_content_hash
    expected = statement_content_hash("custodian", [{
        "client_ref": "C-001", "type": "deposit", "amount": 10000,
        "currency": "USD", "occurred_on": "2026-01-15",
        "external_id": "x-1"}])
    assert stored == expected
    # idempotent: re-running the migration set is a no-op
    apply_migrations(engine)
    apply_migrations(engine)
    with factory() as db:
        again = db.execute(text(
            "SELECT content_hash FROM statement WHERE id = 1")).scalar()
    assert again == expected
```

Line-1 journal ids are 1 because the fixture DB starts empty (per-test
`tmp_path`).

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_migrations.py -v`
Expected: collection ERROR — `ModuleNotFoundError: No module named
'tenant_ledger.migrations'` (the module does not exist). That is the RED
for all three tests.

- [ ] **Step 3: Implement** — three edits:

(a) NEW FILE `tenant_ledger/migrations.py`:

```python
"""Versioned schema migrations.

init_db's create_all + CREATE TRIGGER IF NOT EXISTS only provisions a
FRESH database: trigger-body changes and column additions never reach a
live database (IF NOT EXISTS short-circuits on the existing trigger;
create_all never ALTERs). This module is the sanctioned evolution path:
migrations are an ordered list keyed by PRAGMA user_version;
apply_migrations() runs every migration above the database's current
version, each inside its own transaction, bumping the version after
success. Migrations MUST be idempotent — a crash between forward and the
version bump re-runs the migration on next startup.

What needs a migration vs what does not: NEW trigger names self-deploy to
live databases at the next init_db (IF NOT EXISTS); trigger BODY changes
and new COLUMNS + indexes + backfills need this runner.

Rollback is never automatic: each migration documents its reverse below;
restoring is a manual, reviewed operation.
"""
import logging

from sqlalchemy import text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)


JOURNAL_CONTENT_IMMUTABLE_V2 = """
CREATE TRIGGER IF NOT EXISTS journal_content_immutable
BEFORE UPDATE ON journal
WHEN NEW.entry_hash != OLD.entry_hash
  OR NEW.prev_hash != OLD.prev_hash
  OR NEW.expected_legs != OLD.expected_legs
  OR NEW.dedupe_hash != OLD.dedupe_hash
  OR NEW.type != OLD.type
  OR NEW.currency != OLD.currency
  OR NEW.occurred_on != OLD.occurred_on
  OR NEW.client_ref != OLD.client_ref
  OR NEW.reversal_of IS NOT OLD.reversal_of
  OR NEW.hold_id IS NOT OLD.hold_id
  OR NEW.fx_pair IS NOT OLD.fx_pair
  OR NEW.fx_rate IS NOT OLD.fx_rate
  OR NEW.memo IS NOT OLD.memo
  OR NEW.external_id IS NOT OLD.external_id
  OR NEW.idempotency_key IS NOT OLD.idempotency_key
  OR NEW.source != OLD.source
BEGIN SELECT RAISE(ABORT, 'journal content is append-only');
END
"""

# Bodies byte-identical to db.py's statement-table loop — migration 2
# lifts them for the backfill and restores them afterward.
STATEMENT_NO_UPDATE = (
    "CREATE TRIGGER IF NOT EXISTS statement_no_update BEFORE UPDATE ON "
    "statement BEGIN SELECT RAISE(ABORT, "
    "'statement is append-only'); END")
STATEMENT_NO_DELETE = (
    "CREATE TRIGGER IF NOT EXISTS statement_no_delete BEFORE DELETE ON "
    "statement BEGIN SELECT RAISE(ABORT, "
    "'statement is append-only'); END")


def _migration_1(conn) -> None:
    """v1 -> v2: extend journal_content_immutable to cover memo,
    external_id, idempotency_key, source — the fields the hash canonical
    already covers (idempotency_key excepted: it is not hashed, so the
    trigger is its only protection). Hash-preserving: no entry_hash
    changes; old records verify unchanged after migration."""
    conn.execute(text("DROP TRIGGER IF EXISTS journal_content_immutable"))
    conn.execute(text(JOURNAL_CONTENT_IMMUTABLE_V2.strip()))


def _backfill_statement_content_hash(conn) -> None:
    rows = conn.execute(text(
        "SELECT s.id, s.firm_id, s.source_label, "
        "l.client_ref, l.type, l.amount, l.currency, l.occurred_on, "
        "l.external_id FROM statement s "
        "LEFT JOIN statement_line l ON l.statement_id = s.id "
        "ORDER BY s.id, l.id")).all()
    statements: dict[int, dict] = {}
    for (sid, firm_id, source_label, client_ref, jtype, amount, currency,
            occurred_on, external_id) in rows:
        entry = statements.setdefault(
            sid, {"firm_id": firm_id, "source_label": source_label,
                  "lines": []})
        if client_ref is not None:
            entry["lines"].append({
                "client_ref": client_ref, "type": jtype, "amount": amount,
                "currency": currency, "occurred_on": occurred_on,
                "external_id": external_id})
    for sid, entry in statements.items():
        # deferred import: module-level would cycle
        # migrations -> reconciliation -> models -> db -> migrations
        from .reconciliation import statement_content_hash
        digest = statement_content_hash(entry["source_label"],
                                        entry["lines"])
        conn.execute(text(
            "UPDATE statement SET content_hash = :h WHERE id = :id"),
            {"h": digest, "id": sid})


def _migration_2(conn) -> None:
    """Add statement.content_hash + unique index and backfill from the
    stored lines (same canonical form as import). The statement guards
    are lifted for the backfill and restored afterward — the backfill
    UPDATEs would otherwise abort on Phase 2's triggers."""
    conn.execute(text("DROP TRIGGER IF EXISTS statement_no_update"))
    conn.execute(text("DROP TRIGGER IF EXISTS statement_no_delete"))
    columns = [row[1] for row in conn.execute(
        text("PRAGMA table_info(statement)")).all()]
    if "content_hash" not in columns:
        conn.execute(text(
            "ALTER TABLE statement ADD COLUMN content_hash TEXT"))
    _backfill_statement_content_hash(conn)
    conn.execute(text(STATEMENT_NO_UPDATE))
    conn.execute(text(STATEMENT_NO_DELETE))
    conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_statement_content "
        "ON statement(firm_id, content_hash)"))


_REVERSE_1 = (
    "DROP TRIGGER IF EXISTS journal_content_immutable;\n"
    "CREATE TRIGGER journal_content_immutable BEFORE UPDATE ON journal "
    "WHEN NEW.entry_hash != OLD.entry_hash OR NEW.prev_hash != "
    "OLD.prev_hash OR NEW.expected_legs != OLD.expected_legs OR "
    "NEW.dedupe_hash != OLD.dedupe_hash OR NEW.type != OLD.type OR "
    "NEW.currency != OLD.currency OR NEW.occurred_on != OLD.occurred_on "
    "OR NEW.client_ref != OLD.client_ref OR NEW.reversal_of IS NOT "
    "OLD.reversal_of OR NEW.hold_id IS NOT OLD.hold_id OR NEW.fx_pair "
    "IS NOT OLD.fx_pair OR NEW.fx_rate IS NOT OLD.fx_rate BEGIN SELECT "
    "RAISE(ABORT, 'journal content is append-only'); END")

_REVERSE_2 = (
    "DROP INDEX IF EXISTS uq_statement_content;\n"
    "-- the content_hash column itself is retained: SQLite DROP COLUMN "
    "needs >= 3.35 and the sanctioned reverse for live data is the "
    "documented backup-transform-restore path; decrement "
    "PRAGMA user_version manually after review")

MIGRATIONS: list[dict] = [
    {"version": 1, "name": "journal_content_immutable_v2",
     "forward": _migration_1, "reverse": _REVERSE_1},
    {"version": 2, "name": "statement_content_hash",
     "forward": _migration_2, "reverse": _REVERSE_2},
]


def apply_migrations(engine: Engine) -> None:
    """Apply every migration above PRAGMA user_version, each inside its
    own transaction, bumping the version after success. Idempotent
    migrations make a crash between forward and version-bump safe."""
    with engine.begin() as conn:
        current = int(conn.execute(
            text("PRAGMA user_version")).scalar())
    for migration in MIGRATIONS:
        version = migration["version"]
        if version <= current:
            continue
        with engine.begin() as conn:
            migration["forward"](conn)
            conn.execute(text(f"PRAGMA user_version = {version}"))
        logger.info("migration applied: %s (user_version=%d)",
                    migration["name"], version)
```

(b) `tenant_ledger/db.py` — add the import (after the
`from sqlalchemy.orm import ...` line) and wire init_db:

```python
from .migrations import (JOURNAL_CONTENT_IMMUTABLE_V2,
                         apply_migrations)
```

```python
def init_db(engine) -> None:
    from . import models  # noqa: F401 — import registers the mapped tables
    Base.metadata.create_all(engine)
    _create_triggers(engine)
    apply_migrations(engine)
```

and replace the `journal_content_immutable` body (lines 72-91) with the
shared constant (fresh databases are born with v2; live databases get it
from migration 1, which drops the v1 the IF NOT EXISTS would have kept):

```python
        # Journal content is append-only: the sealed fields (hash, legs,
        # amounts, references — and the canonical-covered memo, source,
        # external_id, idempotency_key) can never change. Status and
        # posted_at are lifecycle fields that transition
        # pending -> posted/cancelled.
        conn.exec_driver_sql(JOURNAL_CONTENT_IMMUTABLE_V2.strip())
```

(c) No change to `_create_triggers`' statement-loop: migration 2's
constants produce byte-identical bodies by construction (both read
`'statement is append-only'`; a future refactor should move the bodies
into one shared module — noted, not done now).

- [ ] **Step 4: Run to verify GREEN**

Run: `bash docs/tl-test.sh tests/test_migrations.py -v`
Expected: 3 passed — v1 permits the memo-only update and v2 aborts it;
`verify_chain` intact after the downgrade/upgrade dance (old hashes
preserved); backfill matches `statement_content_hash` and re-runs are
no-ops.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Verified:
  `test_db.py::test_append_only_triggers_block_content_changes_and_deletes`
  still passes (its tamper attempt co-updates `entry_hash`, which both v1
  and v2 block; its status-change case is allowed by both — status and
  posted_at are absent from the WHEN clause); Phase 1's post/cancel
  status updates are allowed by v2; the startup migration pass on every
  test fixture is idempotent (trigger drop+recreate, guarded ALTER,
  backfill over zero statements).

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/migrations.py tenant_ledger/db.py tests/test_migrations.py
git commit -m "fix: versioned migrations deploy trigger v2 and statement content_hash to live databases"
```

---

## Task 2 — Backup/restore runbook + verification

- [ ] **Step 1: Write the failing test** — new file
  `tests/test_backup_restore.py`:

```python
"""Backup/restore: the online backup API snapshot plus chain-head
sidecar must restore into a fresh engine with verification intact and
statement hashes matching. Never a bare cp of a live WAL database."""
import importlib.util
import json
import shutil
from pathlib import Path

from sqlalchemy import select

from factories import make_row
from tenant_ledger import models
from tenant_ledger.db import init_db, make_engine, make_sessionmaker
from tenant_ledger.journals import verify_chain


def _load_tool():
    spec = importlib.util.spec_from_file_location(
        "backup_tool", Path(__file__).parents[1] / "ops" / "scripts"
        / "backup_tool.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backup_and_restore_preserves_chain_and_artifacts(ledger,
                                                          tmp_path,
                                                          monkeypatch):
    ledger.client.post("/v1/imports", json={"rows": [
        make_row("C-001", amount=100.0, external_id="bk-1")]})
    statement = ledger.client.post(
        "/v1/clients/C-001/statements/generate",
        json={"from_date": "2026-01-01", "to_date": "2026-12-31"}).json()

    dest = tmp_path / "backup.db"
    monkeypatch.setenv("DB_PATH", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("DEST", str(dest))
    _load_tool().main()

    sidecar = json.loads(Path(str(dest) + ".head.json").read_text())

    # restore = deploy the snapshot file; verify on a copy so the backup
    # artifact itself stays pristine
    restored = tmp_path / "restored.db"
    shutil.copyfile(dest, restored)
    engine = make_engine(f"sqlite:///{restored}")
    init_db(engine)
    factory = make_sessionmaker(engine)
    with factory() as db:
        report = verify_chain(db, ledger.firm_id)
        assert report["intact"] is True, report
        assert report["chain_head"] == sidecar["chain_head"]
        assert report["journals"] == sidecar["journals"]
        stmt = db.execute(select(models.ClientStatement).where(
            models.ClientStatement.firm_id == ledger.firm_id)
        ).scalar_one()
        assert stmt.statement_hash == statement["statement_hash"]
```

NOTE: the fixture's engine writes to `tmp_path/ledger.db` (the `ledger`
fixture builds the app with `sqlite:///{tmp_path}/ledger.db`,
conftest.py:12), so `DB_PATH` pointing at the same file is exact.

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_backup_restore.py -v`
Expected: FAIL — `_load_tool()` raises `FileNotFoundError`:
`ops/scripts/backup_tool.py` does not exist.

- [ ] **Step 3: Implement** — three new files:

(a) NEW FILE `ops/scripts/backup_tool.py`:

```python
"""Backup tool: snapshot the live SQLite ledger via the online backup
API (bit-wise identical snapshot, safe while the ledger is writing) and
write a chain-head sidecar. Runs INSIDE a container with the ledger data
mounted. Exit non-zero on any failure.

NEVER 'cp' a live WAL database: the -wal/-shm files are part of the
database's persistent state (sqlite.org/wal.html); the backup API reads
a consistent snapshot without needing them."""
import json
import os
import sqlite3
import sys


def main() -> None:
    db_path = os.environ["DB_PATH"]
    dest = os.environ["DEST"]

    source = sqlite3.connect(db_path)
    target = sqlite3.connect(dest)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()

    probe = sqlite3.connect(db_path)
    try:
        row = probe.execute(
            "SELECT entry_hash, (SELECT COUNT(*) FROM journal) "
            "FROM journal ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        probe.close()
    head, journals = row if row is not None else ("0" * 64, 0)

    with open(dest + ".head.json", "w") as handle:
        json.dump({"backup_at": dest, "chain_head": head,
                   "journals": journals}, handle, sort_keys=True)
        handle.write("\n")
    print(f"backup complete: {dest} (journals={journals}, head={head})")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # ops tool: report, then fail loudly
        print(f"backup FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
```

(b) NEW FILE `ops/scripts/backup.sh` (runbook glue; the volume name and
db path are deployment parameters — engine host: svr1):

```bash
#!/bin/bash
# Backup the live ledger database using SQLite's online backup API and
# record the chain head at capture time. Runs on the engine host against
# the ledger data volume. Usage: backup.sh [backup_dir]
#   LEDGER_VOLUME   (default: tenant-ledger-v2_ledger-data)
#   LEDGER_DB_PATH  (default: /data/tenant_ledger.db)
set -euo pipefail

BACKUP_DIR="${1:-/srv/backups/tenant-ledger}"
VOLUME="${LEDGER_VOLUME:-tenant-ledger-v2_ledger-data}"
DB_PATH="${LEDGER_DB_PATH:-/data/tenant_ledger.db}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

mkdir -p "$BACKUP_DIR"
docker --context svr1 run --rm \
  -v "$VOLUME:/data" \
  -v "$BACKUP_DIR:/backup" \
  -v "$SCRIPT_DIR/backup_tool.py:/backup_tool.py:ro" \
  -e DB_PATH="$DB_PATH" -e DEST="/backup/ledger-$STAMP.db" \
  tenant-ledger-dev python /backup_tool.py

echo "backup:   $BACKUP_DIR/ledger-$STAMP.db"
echo "sidecar:  $BACKUP_DIR/ledger-$STAMP.db.head.json"
```

(c) NEW FILE `ops/BACKUP.md`:

```markdown
# Backup / Restore runbook

- Backups use SQLite's online backup API (bit-wise identical snapshot,
  safe against a concurrently writing ledger) via
  `ops/scripts/backup.sh` -> `ops/scripts/backup_tool.py` (container-only
  execution; engine host svr1).
- Each backup writes a sidecar `<file>.head.json` recording the chain
  head and journal count at capture time.
- NEVER `cp` a live WAL database: the `-wal`/`-shm` files are part of the
  persistent state and must travel with the DB file (sqlite.org/wal.html).
- Restore drill (test-automated in tests/test_backup_restore.py): copy
  the snapshot to a fresh location, open it with make_engine/init_db, and
  assert `verify_chain` intact, chain head == sidecar, statement hashes
  == stored artifacts.
- WAL caveat: a long-running reader can starve checkpoints and grow the
  WAL; monitor checkpoint activity under sustained read load.
- Schema evolution: create_all never ALTERs live tables — changes ride
  `tenant_ledger/migrations.py` (PRAGMA user_version); the
  backup-transform-restore path is the sanctioned manual reverse.
```

- [ ] **Step 4: Run to verify GREEN**

Run: `bash docs/tl-test.sh tests/test_backup_restore.py -v`
Expected: PASS — snapshot taken against the fixture's live app engine
(WAL open, backup API reads a consistent snapshot), sidecar matches the
restored verification report, the stored statement hash matches.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green.

- [ ] **Step 6: Commit**

```bash
git add ops/scripts/backup_tool.py ops/scripts/backup.sh ops/BACKUP.md tests/test_backup_restore.py
git commit -m "feat: backup/restore runbook with integrity verification on restore"
```

Honest coverage note: the docker wrapper in `backup.sh` is runbook glue —
it cannot run inside the pytest container, so it is verified by review
only; `backup_tool.py` (the money logic) is test-covered.

---

## Task 3 — Stale-owner simulator lock fix

- [ ] **Step 1: Write the failing test** — new file
  `tests/test_simulator_lock.py`:

```python
import importlib.util
from pathlib import Path

import pytest


def _load():
    spec = importlib.util.spec_from_file_location(
        "simulator_app", Path(__file__).parents[1]
        / "ops" / "simulator" / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stale_run_lock_auto_releases_and_acquires():
    module = _load()
    module._run_lock.acquire()
    module._run_started_at = 0.0
    # before the fix this raises NameError: 'logger' is undefined
    assert module._acquire_run_lock() is True
    assert module._run_lock.locked()
    module._run_lock.release()
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_simulator_lock.py -v`
Expected: FAIL with `NameError: name 'logger' is not defined` —
`ops/simulator/app.py:42` is the module's only `logger` reference and no
`import logging` exists; the `except RuntimeError` at `app.py:43-45`
does not catch `NameError`.

- [ ] **Step 3: Implement** — `ops/simulator/app.py`, change the import
  block (lines 10-18) and add the logger:

```python
import datetime as dt
import json
import logging
import os
import threading
import time

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

logger = logging.getLogger("simulator")
```

(`import logging` after `import json`; the `logger = ...` line right
after the import block, before the module's first constant.)

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_simulator_lock.py -v` -> PASS (module reloaded per test, so the mutated lock state never leaks across tests).

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green.

- [ ] **Step 6: Commit**

```bash
git add ops/simulator/app.py tests/test_simulator_lock.py
git commit -m "fix: simulator stale-lock auto-release no longer crashes on undefined logger"
```

NOTE: this fixes the crash, not the stale-owner design. The lock still
force-releases from a different thread without checking the owner's
liveness (`app.py:37-49`); a generation-counter single-flight remains a
recorded follow-up (GAP-REGISTER D9 note — flag, don't fix mid-task).

---

**Phase 4 acceptance:** `bash docs/tl-test.sh` -> green with 5 new tests
(3 migration, 1 backup/restore, 1 simulator; expected suite total
90 + 5 = 95). Old-hash preservation is asserted directly
(`test_migrations_preserve_old_hashes`) and the memo-gap fix is asserted
against the simulated v1 database.

**Phase 4 rollback:** per-task micro-commit revert. Migration reverse SQL
is documented per migration in `tenant_ledger/migrations.py`
(`_REVERSE_1`, `_REVERSE_2`) and is MANUAL — the runner never
auto-decrements `user_version`. Backup and simulator tasks are additive
files / two-line fixes. No hash-formula change anywhere: migration 1
guards fields the canonical already covers (plus unhashed
`idempotency_key`); migration 2 adds a nullable column.
