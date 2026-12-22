# Phase 2 — Statements: Chronology, Determinism, Replay, Honest Seal

> **Status: PROPOSED — NOT APPROVED.** Requires CHOICE-03/04 sign-off and
> the pre-implementation gate before any code change. Code below is the
> proposed implementation; RED expectations are derived from cited source
> lines and must be confirmed by the executor at RED time.

**Dependencies:** Phase 1 (posted-only parity underpins opening/closing
balances; test fixtures reuse lifecycle endpoints). Phase 1 must be landed
and green before this phase starts.

**Verified defects (commit c13ce67):**
- Journals ordered by `id` not `(occurred_on, id)` (`statements.py:70`) —
  backdated imports are legal (`validation.py:157-158` rejects only future
  dates) and are the core import use case, so running balances can jump
  non-chronologically inside a sealed financial document.
- Balance rows lack explicit currency ordering (`queries.py:40` — de facto
  sorted by SQLite GROUP BY, not contractual, so the statement content hash
  is not formally deterministic).
- Docstring overclaims "provably consistent with the ledger"
  (`statements.py:1-5, 24-27`) — the chain-head seal is tamper-evidence and
  a recorded head pointer, not a proof of membership, completeness, or
  chain validity.
- Identical regeneration hits `UNIQUE(statement_hash)` at the router commit
  (`client_statements.py:25`; `models.py:244-245`); `errors.py` handles
  only `ApiError` and `RequestValidationError` (`errors.py:40-55`), so the
  `IntegrityError` surfaces as an unhandled 500.
- Statement tables have no append-only triggers (`db.py:92-106` covers only
  journal/posting/audit_log).

**Corrections vs the previous revision (this file, gate finding 5):**
- Every task now carries complete implementation code, not contracts.
- No behavioral claim changed; test expectations were re-derived line by
  line against the current source.

---

## Task 1 — Chronological ordering (RED first)

- [ ] **Step 1: Write the failing test** — append to `tests/test_gap_impl.py`:

```python
def test_statement_orders_journals_chronologically(ledger):
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", amount=100.0, occurred_on="2026-01-15",
        external_id="jan15"))
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", amount=50.0, occurred_on="2026-01-10",
        external_id="jan10"))
    stmt = ledger.client.post("/v1/clients/C-001/statements/generate",
                              json={"from_date": "2026-01-01",
                                    "to_date": "2026-01-31"}).json()
    assert [j["occurred_on"] for j in stmt["journals"]] == [
        "2026-01-10", "2026-01-15"]
    assert [j["running_balance"] for j in stmt["journals"]] == [
        5000, 15000]
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_gap_impl.py -v`
Expected: the new test FAILS — today the journals query orders by
`models.Journal.id` alone (`statements.py:70`), so the statement lists
`["2026-01-15", "2026-01-10"]` with running balances `[10000, 15000]`; both
assertions fail on the first list.

- [ ] **Step 3: Implement** — in `tenant_ledger/statements.py`, replace the
  journals query (lines 57-70) with:

```python
    # journals in the period that touch the client's accounts —
    # chronological by business date, id as the stable tiebreak, so the
    # running balance follows the order a reader reconciles against
    journals = db.execute(
        select(models.Journal).join(
            models.Posting,
            models.Posting.journal_id == models.Journal.id).join(
            models.Account,
            models.Posting.account_id == models.Account.id)
        .where(models.Account.firm_id == firm_id,
               models.Account.kind == "client",
               models.Account.ref == client_ref,
               models.Journal.occurred_on >= from_date,
               models.Journal.occurred_on <= to_date,
               models.Journal.status == "posted")
        .order_by(models.Journal.occurred_on, models.Journal.id)
        .scalars().unique().all()
```

Nothing else in the function changes: the running-balance loop
(`statements.py:73-99`) consumes the journals in list order, so it becomes
chronological automatically. The hash covers the ordered `journal_entries`
list (`statements.py:110-116`), so the seal now certifies a chronological
document.

- [ ] **Step 4: Run to verify GREEN**

Run: `bash docs/tl-test.sh tests/test_gap_impl.py -v`
Expected: all pass. Existing `test_statement_generation` and
`test_statement_opening_balance_from_prior_period` still pass: their
workloads have id order == chronological order, so their asserted running
balances (`[10000, 9500]`, `[9500]`) are unchanged.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green (one new
  test; no existing expectation encodes id-order-for-backdated data).

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/statements.py tests/test_gap_impl.py
git commit -m "fix: statement entries ordered by occurred_on then id — running balances follow business chronology"
```

---

## Task 2 — Stable currency ordering (regression pin + contractual fix)

- [ ] **Step 1: Write the pin test** — append to `tests/test_api.py`:

```python
def test_balance_rows_are_ordered_by_currency(ledger):
    ledger.client.post("/v1/imports", json={"rows": [
        make_row("C-001", amount=100.0, currency="USD"),
        make_row("C-001", amount=100.0, currency="EUR")]})
    balances = ledger.client.get("/v1/clients/C-001/balance").json()[
        "balances"]
    assert [b["currency"] for b in balances] == ["EUR", "USD"]
```

- [ ] **Step 2: Run to confirm the pin holds today**

Run: `bash docs/tl-test.sh tests/test_api.py -v`
Expected: PASS — SQLite currently emits GROUP BY results in key order, so
the pin is green. **TDD exemption, explicit:** this is a regression pin for
existing de-facto behavior; the fix makes it contractual. If it is RED
today, the engine's implicit order differs from the assumption — stop and
report; do not force-green.

- [ ] **Step 3: Implement** — in `tenant_ledger/queries.py`, replace the
  final rows line of `client_balance` (lines 38-42) with:

```python
    if as_of is not None:
        query = query.where(models.Journal.occurred_on <= as_of)
    rows = db.execute(
        query.group_by(models.Account.currency)
        .order_by(models.Account.currency)).all()
    return [{"currency": currency, "balance_cents": int(total or 0)}
            for currency, total in rows]
```

The statement's `opening`/`closing` lists come from `client_balance`
(`statements.py:51-55`) and feed the hashed content
(`statements.py:110-116`): `json.dumps(..., sort_keys=True)` sorts keys
inside each object but NOT the list order, so the explicit ORDER BY is
what makes the hash formally deterministic.

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_api.py tests/test_gap_impl.py -v` -> pass.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Honest note
  (also lands in DESIGN.md via Task 3): a FUTURE generated hash can differ
  from a pre-fix one only if the engine's implicit order had differed;
  stored artifacts keep their stored hash and are never recomputed — old
  records are untouched.

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/queries.py tests/test_api.py
git commit -m "fix: balance rows explicitly ordered by currency — statement hashes formally deterministic"
```

---

## Task 3 — Honest seal claim (CHOICE-04: docs-only now)

- [ ] **Step 1: Replace the module docstring** of
  `tenant_ledger/statements.py` (lines 1-5) with:

```python
"""Client statement generation: for a client and period, produce the
opening balance, every posted journal with running balance, and the closing
balance — sealed with a content hash that embeds the ledger's chain head
string current at generation.

The seal is tamper-evidence for the stored artifact: any later edit of the
stored row breaks recomputation. It is NOT a proof of journal membership
(what the statement includes), of ledger completeness (what the ledger
contains), or of chain validity — those require `GET /v1/verification`
against the live ledger.
"""
```

- [ ] **Step 2: Replace the `generate_statement` docstring**
  (`statements.py:24-27`) with:

```python
    """Generate a period statement: opening balance (before from_date),
    every posted journal in the period with running balance, closing
    balance (through to_date). The statement hash seals the content and
    records the chain head string at generation time — tamper-evidence,
    not a membership/completeness/validity proof."""
```

- [ ] **Step 3: Add the DESIGN.md section** — insert after the Holds
  section of `docs/DESIGN.md`:

```markdown
## Statements: snapshot, seal, replay

A client statement is a snapshot of the ledger as of generation: opening
balance (day before from_date), every posted journal in the period with a
per-currency running balance in (occurred_on, id) order, closing balance.
Backdated journals change FUTURE regenerations, never a stored artifact.

The statement hash seals the artifact's content and records the ledger's
chain head string at generation. The seal is tamper-evidence for the stored
document — it is NOT a proof of journal membership, ledger completeness,
or chain validity; those require `GET /v1/verification`.

Balance rows are ordered by currency (explicit ORDER BY), so the hash is
formally deterministic. Regenerating the identical period over an
unchanged ledger replays the stored artifact (same id and hash, no second
audit event); any ledger change produces a new artifact.

Duplicate and retry contracts: dedupe keys (`UNIQUE(firm_id,
dedupe_hash)`) never expire — a re-sent file is caught years later; the
dedupe space grows monotonically. Identical unsigned movements (same
client, type, amount, currency, date, no external_id/idempotency_key)
dedupe by design; `external_id` and `idempotency_key` differentiate them.
Reusing an idempotency_key with a different payload is a 409 duplicate
(the `ik:` basis ignores payload — documented, not Stripe-style mismatch).
```

- [ ] **Step 4: Run full suite** — `bash docs/tl-test.sh` -> green
  (docs and docstrings only).

- [ ] **Step 5: Commit**

```bash
git add tenant_ledger/statements.py docs/DESIGN.md
git commit -m "docs: honest statement seal semantics — tamper-evidence, not membership or completeness proof"
```

Deferred (Phase 4, migration-dependent, CHOICE-04): additive
`chain_intact_at_generation` boolean populated by running `verify_chain`
at generation — needs a column, hence the migration mechanism first.

---

## Task 4 — Same-content replay (CHOICE-03: return existing, RED first)

- [ ] **Step 1: Write the failing test** — append to
  `tests/test_gap_impl.py`:

```python
def test_regenerating_the_same_period_replays_the_artifact(ledger):
    ledger.client.post("/v1/journals", json=make_row("C-001", amount=100.0))
    body = {"from_date": "2026-01-01", "to_date": "2026-12-31"}
    first = ledger.client.post(
        "/v1/clients/C-001/statements/generate", json=body).json()
    second = ledger.client.post(
        "/v1/clients/C-001/statements/generate", json=body).json()
    assert second["id"] == first["id"]
    assert second["statement_hash"] == first["statement_hash"]
    assert len(ledger.client.get(
        "/v1/clients/C-001/statements").json()) == 1
    events = [e["action"] for e in
              ledger.client.get("/v1/audit").json()["events"]]
    assert events.count("statement.generate") == 1
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_gap_impl.py -v`
Expected: the new test FAILS — the second call returns 500: the identical
content produces the identical `statement_hash`, `db.add(statement)` at
`statements.py:127` collides with `UNIQUE(statement_hash)`
(`models.py:244-245`) at the router's `db.commit()`
(`client_statements.py:25`), and no handler catches `IntegrityError`
(`errors.py:40-55`).

- [ ] **Step 3: Implement** — in `tenant_ledger/statements.py`, insert
  between the hash computation (line 116, `statement_hash = ...`) and the
  `statement = models.ClientStatement(` construction (line 118):

```python
    # same sealed content replays the stored artifact: one statement, one
    # audit event — regeneration over an unchanged ledger is a read, not
    # a write. Content includes the chain head, so any intervening
    # journal produces a different hash and a NEW artifact.
    existing = db.execute(
        select(models.ClientStatement).where(
            models.ClientStatement.firm_id == firm_id,
            models.ClientStatement.statement_hash == statement_hash)
    ).scalar_one_or_none()
    if existing is not None:
        logger.info("statement replayed firm=%s client=%s id=%d hash=%s",
                    firm_id, client_ref, existing.id,
                    statement_hash[:16])
        return existing
```

`select`, `models`, and `logger` are already imported
(`statements.py:10-18`). The router's subsequent
`get_statement(db, firm_id, statement.id)` returns the stored row
unchanged; the router's `db.commit()` commits nothing on replay.

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_gap_impl.py -v` -> all pass.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Existing
  statement tests each generate once, so no existing expectation changes.

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/statements.py tests/test_gap_impl.py
git commit -m "fix: identical statement regeneration replays the sealed artifact instead of 500"
```

---

## Task 5 — Artifact immutability triggers (fresh DBs; live-DB rollout via Phase 4)

- [ ] **Step 1: Write the failing test** — append to `tests/test_db.py`:

```python
def test_statement_tables_are_append_only(factory):
    with factory() as db:
        db.execute(insert(models.Firm).values(id="f", name="F"))
        db.flush()
        db.add(models.Statement(firm_id="f", source_label="custodian",
                                imported_by="t", line_count=1))
        db.add(models.ClientStatement(
            firm_id="f", client_ref="C-001", from_date="2026-01-01",
            to_date="2026-01-31", opening_balance="[]",
            closing_balance="[]", journals_json="[]",
            chain_head_at_generation="0" * 64, statement_hash="a" * 64,
            generated_by="t"))
        db.commit()
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(update(models.Statement).values(
                source_label="tampered"))
            db.commit()
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(delete(models.Statement))
            db.commit()
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(update(models.ClientStatement).values(
                generated_by="tampered"))
            db.commit()
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(delete(models.ClientStatement))
            db.commit()
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_db.py -v`
Expected: the new test FAILS — no triggers guard `statement` or
`client_statement` (`db.py:92-106` covers journal/posting/audit_log only),
so every UPDATE/DELETE commits silently and `pytest.raises` sees no
exception.

- [ ] **Step 3: Implement** — in `tenant_ledger/db.py`
  `_create_triggers`, append after the `audit_log_no_update` block
  (lines 103-106):

```python
        # Imported statements and generated client statements are sealed
        # artifacts: content is append-only at the database level. (The
        # mutable match projection on statement_line is guarded separately
        # in Phase 3 — reconcile legitimately re-points matched_journal_id,
        # so statement_line is deliberately NOT in this loop.)
        for table in ("statement", "client_statement"):
            for op in ("UPDATE", "DELETE"):
                conn.exec_driver_sql(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} "
                    f"BEFORE {op} ON {table} "
                    f"BEGIN SELECT RAISE(ABORT, "
                    f"'{table} is append-only'); END")
```

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_db.py -v` -> all pass.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Verified
  against every existing writer: `reconcile` mutates only
  `statement_line.matched_journal_id` (`reconciliation.py:178`) — not a
  guarded table in this task; `import_statement` and
  `generate_statement` only INSERT; no route updates or deletes
  statements (`routers/client_statements.py` has POST/GET only).

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/db.py tests/test_db.py
git commit -m "fix: statement and client_statement tables are append-only at the DB layer"
```

Live-DB rollout: `CREATE TRIGGER IF NOT EXISTS` deploys NEW trigger names
to existing databases at the next `init_db` (startup runs it,
`main.py:23`) — no migration needed for this task. Only trigger BODY
changes and column additions need Phase 4's versioned migrations
(see phase-4 Task 1's correction note).

---

**Phase 2 acceptance:** `bash docs/tl-test.sh` -> green with 4 new tests
(2 RED-first: chronological order, replay; 1 RED-first triggers; 1 pin).
Expected suite total after Phase 1: 76 + 4 = 80 passed.

**Phase 2 rollback:** each task is one micro-commit; `git revert <sha>`
per task. No hash-formula or schema change: Task 1/2 change query ORDER
(future artifacts only — stored hashes never recomputed), Task 3 is docs,
Task 4 adds a read path, Task 5 adds triggers (reverse: `DROP TRIGGER
statement_no_update; DROP TRIGGER statement_no_delete; DROP TRIGGER
client_statement_no_update; DROP TRIGGER client_statement_no_delete;`).
