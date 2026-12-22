# Phase 1 — Integrity, Lifecycle, Read Consistency

> **Status: PROPOSED — NOT APPROVED.** Requires CHOICE-01/02/05 sign-off and
> the pre-implementation gate before any code change. Complete code below is
> the proposed implementation; RED expectations are derived from cited
> source lines and must be confirmed by the executor at RED time.

**Files:**
- Modify: `tenant_ledger/journals.py` (verify walk `:209-274`; reverse guard `:174-206`; new `post_journal`/`cancel_journal`)
- Modify: `tenant_ledger/routers/journals.py` (`:36-75`)
- Modify: `tenant_ledger/queries.py` (`:45-59`, `:62-73`, `:76-89`, `:131-137`, `:150-187`)
- Modify: `tenant_ledger/schemas.py` (`VerificationReport :183-189`)
- Test: create `tests/test_lifecycle.py`, `tests/test_read_parity.py`; extend `tests/test_fx.py`, `tests/test_api.py`
- Docs: `docs/DESIGN.md`, `docs/ARCHITECTURE.md`, `docs/GAP-ANALYSIS.md` (Task 6)

**Ground truth verified in source (commit c13ce67):**
- `verify_chain` walks `status IN ('posted','pending')` (`journals.py:216-220`)
  but every journal seals into the chain at creation regardless of status
  (`create_journal` reads then-head, `journals.py:104-109`, `:142`). A
  cancelled mid-chain journal makes the walk skip a link its successor points
  through -> false `prev_hash_mismatch`.
- `verify_chain`'s trial balance is posted-only (`journals.py:253-265`) but
  `queries.trial_balance` (`queries.py:62-73`), `account_balances`
  (`queries.py:45-59`), `list_accounts` (`queries.py:76-89`), `summary`
  (`queries.py:150-187`), and `list_clients`' balance subquery
  (`queries.py:131-137`) have NO journal status filter, while
  `client_balance` is posted-only by default (`queries.py:36-37`).
- `POST /v1/journals/{id}/post` and `/cancel` write NO audit event
  (`routers/journals.py:36-75`) while every other mutation does.
- `reverse_journal` has NO status guard (`journals.py:174-198`): reversing a
  pending or cancelled original books a POSTED reversal (`create_journal`
  default `status="posted"`, `journals.py:138`) of legs that never took
  effect -> negative balances for money never deposited.

## Task 1: `verify_chain` walks all chained journals

- [ ] **Step 1: Write the failing tests** — append to new file `tests/test_lifecycle.py`:

```python
"""Lifecycle contracts: the chain walk covers every chained journal
(cancelled included, since successors link through them), post/cancel are
audited, and only posted journals can be reversed."""
from factories import make_row


def _pending(ledger, ref="C-001", **extra):
    row = make_row(ref, **extra)
    body = {**row, "status": "pending"}
    resp = ledger.client.post("/v1/journals", json=body)
    assert resp.status_code == 200
    return resp.json()


def test_cancelled_journal_mid_chain_keeps_verification_intact(ledger):
    # posted A, pending B, cancel B, posted C: C's prev_hash is B's
    # entry_hash, so the walk must include cancelled B or it falsely
    # flags C. Only the immediate surviving successor is affected — a
    # cancelled mid-chain journal must not falsify verification.
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", amount=100.0, external_id="a"))
    pending = _pending(ledger, "C-001", type="withdrawal", amount=40.0,
                       external_id="b")
    ledger.client.post(f"/v1/journals/{pending['id']}/cancel", json={})
    ledger.client.post("/v1/journals", json=make_row(
        "C-002", amount=10.0, external_id="c"))
    report = ledger.client.get("/v1/verification").json()
    assert report["intact"] is True, report
    assert report["journals"] == 3
    assert report["journals_by_status"] == {"posted": 2, "pending": 0,
                                            "cancelled": 1}


def test_cancelled_tail_journal_does_not_flag(ledger):
    # A cancelled TAIL has no successor, so nothing links through it:
    # verification is intact even before this fix. This pin encodes the
    # precise semantics so the fix cannot overclaim.
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", amount=100.0, external_id="a"))
    pending = _pending(ledger, "C-001", type="withdrawal", amount=40.0,
                       external_id="b")
    ledger.client.post(f"/v1/journals/{pending['id']}/cancel", json={})
    report = ledger.client.get("/v1/verification").json()
    assert report["intact"] is True, report
    assert report["journals"] == 2
    assert report["journals_by_status"]["cancelled"] == 1
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_lifecycle.py -v`
Expected: `test_cancelled_journal_mid_chain_keeps_verification_intact` FAILS —
`assert report["intact"] is True` is False (failures contain
`prev_hash_mismatch` for the journal after the cancelled one) and
`journals_by_status` raises `KeyError`.
`test_cancelled_tail_journal_does_not_flag` FAILS only on the missing
`journals_by_status` key (intact is already True — the honest nuance).

- [ ] **Step 3: Implement** — in `tenant_ledger/journals.py`, replace the
  journal fetch inside `verify_chain` (lines 216-220) and extend the report.
  Full updated function body from line 209:

```python
def verify_chain(db: Session, firm_id: str) -> dict:
    """Walk the firm's hash chain over EVERY chained journal — posted,
    pending, and cancelled alike, since each journal sealed into the chain
    at creation and successors link through it — re-checking linkage,
    content hashes, per-journal balance, and leg counts. The trial balance
    is computed over posted journals only (the economic population)."""
    failures: list[dict] = []
    prev = GENESIS
    head = GENESIS
    count = 0
    # All three keys always present: the API shape is stable even when a
    # status has zero journals (tests assert dict equality).
    status_counts: dict[str, int] = {"posted": 0, "pending": 0,
                                     "cancelled": 0}
    journals = db.execute(
        select(models.Journal).where(
            models.Journal.firm_id == firm_id)
        .order_by(models.Journal.id)).scalars().all()
    for journal in journals:
        count += 1
        status_counts[journal.status] = (
            status_counts.get(journal.status, 0) + 1)
        rows = db.execute(
            select(models.Posting, models.Account.code)
            .join(models.Account,
                  models.Posting.account_id == models.Account.id)
            .where(models.Posting.journal_id == journal.id)
        ).all()
        leg_view = [(code, posting.direction, posting.amount)
                    for posting, code in rows]
        signed = sum(posting.amount if posting.direction == "debit"
                     else -posting.amount for posting, _code in rows)
        reasons = []
        if journal.prev_hash != prev:
            reasons.append("prev_hash_mismatch")
        recomputed = _entry_hash(journal.prev_hash, _canonical(
            journal.firm_id, journal.type, journal.client_ref,
            journal.currency, journal.occurred_on, journal.memo,
            journal.source, journal.reversal_of, journal.hold_id,
            journal.external_id, journal.fx_pair, journal.fx_rate,
            leg_view))
        if recomputed != journal.entry_hash:
            reasons.append("hash_mismatch")
        if signed != 0:
            reasons.append("unbalanced")
        if len(rows) != journal.expected_legs:
            reasons.append("leg_count")
        if reasons:
            failures.append({"journal_id": journal.id, "reasons": reasons})
        prev = journal.entry_hash
        head = journal.entry_hash

    trial_rows = db.execute(
        select(models.Account.currency,
               func.sum(case((models.Posting.direction == "debit",
                              models.Posting.amount),
                             else_=-models.Posting.amount)))
        .select_from(models.Posting)
        .join(models.Account,
              models.Posting.account_id == models.Account.id)
        .join(models.Journal,
              models.Posting.journal_id == models.Journal.id)
        .where(models.Account.firm_id == firm_id,
               models.Journal.status == "posted")
        .group_by(models.Account.currency)).all()
    trial_balances = {currency: int(total or 0) for currency, total
                      in trial_rows}
    trial_total = sum(trial_balances.values())
    return {"intact": not failures and all(v == 0 for v
                                            in trial_balances.values()),
            "journals": count, "chain_head": head,
            "journals_by_status": status_counts,
            "trial_balance_minor": int(trial_total),
            "trial_balances": trial_balances,
            "failures": failures[:20]}
```

The hash formula, per-journal checks, and trial query are byte-identical to
before — only the walk population and report shape change. In
`tenant_ledger/schemas.py`, extend `VerificationReport` (line 183-189) with
one additive field:

```python
class VerificationReport(BaseModel):
    intact: bool
    journals: int
    journals_by_status: dict[str, int] = {}
    chain_head: str
    trial_balance_minor: int
    trial_balances: dict[str, int]
    failures: list[dict]
```

- [ ] **Step 4: Run to verify GREEN**

Run: `bash docs/tl-test.sh tests/test_lifecycle.py -v`
Expected: 2 passed.

- [ ] **Step 5: Full-suite regression (old-hash preservation check)**

Run: `bash docs/tl-test.sh`
Expected: all green — `test_journals.py` chain tests and
`test_verification_detects_tampered_posting` still pass because the hash
formula is untouched; `test_api.py:23` (`journals == 1`) and
`test_journals.py:87` (`journals == 2`) still hold because those workloads
have no cancelled journals.

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/journals.py tenant_ledger/schemas.py tests/test_lifecycle.py
git commit -m "fix: verification walks cancelled journals so mid-chain cancels no longer false-flag successors"
```

## Task 2: Reject reversing pending/cancelled originals

- [ ] **Step 1: Write the failing tests** — append to `tests/test_lifecycle.py`:

```python
def test_reversing_a_pending_journal_is_rejected(ledger):
    pending = _pending(ledger, "C-001", amount=100.0, external_id="p-1")
    resp = ledger.client.post(f"/v1/journals/{pending['id']}/reverse",
                              json={})
    assert resp.status_code == 400
    assert "posted" in resp.json()["error"]["message"]
    journals = ledger.client.get("/v1/clients/C-001/journals").json()[
        "journals"]
    assert [j["type"] for j in journals] == ["deposit"]
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"] == []


def test_reversing_a_cancelled_journal_is_rejected(ledger):
    pending = _pending(ledger, "C-001", amount=100.0, external_id="p-2")
    ledger.client.post(f"/v1/journals/{pending['id']}/cancel", json={})
    resp = ledger.client.post(f"/v1/journals/{pending['id']}/reverse",
                              json={})
    assert resp.status_code == 400
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"] == []
    report = ledger.client.get("/v1/verification").json()
    assert report["intact"] is True
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_lifecycle.py -v`
Expected: both FAIL — the reverse call returns 200 (no guard at
`journals.py:174-198`) and books a posted reversal, so `status_code == 400`
fails and the balance is `-10000` instead of `[]`.

- [ ] **Step 3: Implement** — in `tenant_ledger/journals.py`,
  `reverse_journal`, insert after the reversal-of-reversal check (after
  line 183):

```python
    if original.status != "posted":
        raise bad_request(
            f"cannot reverse a journal in {original.status} status; "
            "only posted journals can be reversed")
```

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_lifecycle.py -v` -> all pass.
- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green.
- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/journals.py tests/test_lifecycle.py
git commit -m "fix: reverse_journal rejects pending/cancelled originals — reversals only undo posted effects"
```

## Task 3: post/cancel atomic audit (CHOICE-01)

- [ ] **Step 1: Write the failing test** — append to `tests/test_lifecycle.py`:

```python
def test_post_and_cancel_write_audit_events(ledger):
    first = _pending(ledger, "C-001", amount=100.0, external_id="p-3")
    second = _pending(ledger, "C-001", type="fee", amount=5.0,
                      external_id="p-4")
    resp = ledger.client.post(f"/v1/journals/{first['id']}/post", json={})
    assert resp.status_code == 200 and resp.json()["status"] == "posted"
    resp = ledger.client.post(
        f"/v1/journals/{second['id']}/cancel", json={})
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"
    events = ledger.client.get("/v1/audit").json()["events"]
    actions = [e["action"] for e in events]
    assert actions == ["journal.cancel", "journal.post",
                       "journal.create", "journal.create"]
    assert events[0]["actor"] == "acme-advisory/advisor"
    assert events[1]["detail"]["journal_type"] == "deposit"
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_lifecycle.py -v`
Expected: FAIL — `actions` is `["journal.create", "journal.create"]`; the
post/cancel endpoints (`routers/journals.py:36-75`) record nothing.

- [ ] **Step 3: Implement** — in `tenant_ledger/journals.py`, add after
  `reverse_journal` (module already imports `dt`, `select`, `models`,
  `record`, `bad_request`, `not_found`):

```python
def _get_firm_journal(db: Session, firm_id: str,
                      journal_id: int) -> models.Journal:
    journal = db.execute(
        select(models.Journal).where(models.Journal.id == journal_id,
                                     models.Journal.firm_id == firm_id)
    ).scalar_one_or_none()
    if journal is None:
        raise not_found("journal not found")
    return journal


def post_journal(db: Session, firm_id: str, actor: str,
                 journal_id: int) -> models.Journal:
    """Seal a pending journal: transitions to posted (immutable, affects
    balance). The transition and its audit event share one transaction."""
    journal = _get_firm_journal(db, firm_id, journal_id)
    if journal.status != "pending":
        raise bad_request(f"journal is {journal.status}, not pending")
    journal.status = "posted"
    journal.posted_at = dt.datetime.now(dt.timezone.utc).isoformat(
        timespec="seconds")
    record(db, firm_id, actor, "journal.post", "journal", journal.id, {
        "client_ref": journal.client_ref, "journal_type": journal.type})
    return journal


def cancel_journal(db: Session, firm_id: str, actor: str,
                   journal_id: int) -> models.Journal:
    """Cancel a pending journal: preserved for audit, never affects posted
    balance. The transition and its audit event share one transaction."""
    journal = _get_firm_journal(db, firm_id, journal_id)
    if journal.status != "pending":
        raise bad_request(f"journal is {journal.status}, not pending")
    journal.status = "cancelled"
    record(db, firm_id, actor, "journal.cancel", "journal", journal.id, {
        "client_ref": journal.client_ref, "journal_type": journal.type})
    return journal
```

In `tenant_ledger/routers/journals.py`, replace the two endpoint bodies
(lines 36-75) — imports change to
`from ..journals import (cancel_journal, post_journal, reverse_journal)`
and the `dt` import is removed:

```python
@router.post("/journals/{journal_id}/post", response_model=JournalOut)
def post_journal_endpoint(journal_id: int,
                          tenant: TenantContext = Depends(require_advisor),
                          db: Session = Depends(get_db)) -> JournalOut:
    """Seal a pending journal: transitions to posted (immutable, affects
    balance). Only pending journals can be posted."""
    journal = post_journal(db, tenant.firm_id, tenant.label, journal_id)
    db.commit()
    return journal_with_legs(db, journal)


@router.post("/journals/{journal_id}/cancel", response_model=JournalOut)
def cancel_journal_endpoint(journal_id: int,
                            tenant: TenantContext = Depends(require_advisor),
                            db: Session = Depends(get_db)) -> JournalOut:
    """Cancel a pending journal: transitions to cancelled. The journal and
    its legs are preserved for audit but never affect posted balance."""
    journal = cancel_journal(db, tenant.firm_id, tenant.label, journal_id)
    db.commit()
    return journal_with_legs(db, journal)
```

Commit stays in the router (the `ARCHITECTURE.md:291` transaction recipe).

- [ ] **Step 4: GREEN** — `bash docs/tl-test.sh tests/test_lifecycle.py -v` -> pass.
- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green.
- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/journals.py tenant_ledger/routers/journals.py tests/test_lifecycle.py
git commit -m "fix: journal post/cancel transitions are audited in the same transaction"
```

## Task 4: Posted-only aggregate parity across read models

- [ ] **Step 1: Write the failing test** — new file `tests/test_read_parity.py`:

```python
"""Read-model population parity: every money aggregate counts posted
journals only, matching client_balance and the verification trial."""
from factories import make_row


def _seed_mixed_statuses(ledger):
    """posted deposit 100; pending withdrawal 40; cancelled fee 5."""
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", amount=100.0, external_id="posted-1"))
    pending = ledger.client.post("/v1/journals", json={
        **make_row("C-001", type="withdrawal", amount=40.0,
                   external_id="pending-1"), "status": "pending"}).json()
    cancelled = ledger.client.post("/v1/journals", json={
        **make_row("C-001", type="fee", amount=5.0,
                   external_id="cancelled-1"), "status": "pending"}).json()
    ledger.client.post(f"/v1/journals/{cancelled['id']}/cancel", json={})
    return pending["id"]


def test_aggregates_count_posted_journals_only(ledger):
    _seed_mixed_statuses(ledger)
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"] == [{"currency": "USD",
                                    "balance_cents": 10000,
                                    "held_cents": 0,
                                    "available_cents": 10000}]
    accounts = {a["code"]: a["balance_cents"]
                for a in ledger.client.get("/v1/accounts").json()}
    assert accounts["custody:default"] == 10000
    assert accounts["client:C-001"] == 10000
    # income:fees's only posting came from the cancelled fee journal; list_accounts
    # INNER-JOINs posting, so once aggregates filter posted-only the account has
    # no rows at all — it vanishes from the listing rather than reading 0.
    assert "income:fees" not in accounts
    clients = ledger.client.get("/v1/clients").json()["clients"]
    row = [c for c in clients if c["ref"] == "C-001"][0]
    assert row["balance_cents"] == 10000
    assert row["available_cents"] == 10000
    rows = ledger.client.get("/v1/clients/C-001/summary", params={
        "from": "2026-01-01", "to": "2026-12-31"}).json()["rows"]
    assert rows == [{"month": "2026-01", "currency": "USD",
                     "inflow_cents": 10000, "outflow_cents": 0,
                     "fee_cents": 0, "net_cents": 10000}]
    report = ledger.client.get("/v1/verification").json()
    assert report["intact"] is True
    assert report["trial_balances"] == {"USD": 0}
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_read_parity.py -v`
Expected: FAIL — `accounts` shows `custody:default == 6000` (10000 - 4000
pending withdrawal), `client:C-001 == 5500`, `income:fees == 500` (cancelled
fee); summary shows `outflow_cents 4000, fee_cents 500, net_cents 5500`; the
client row shows `balance_cents 5500` — all because those queries have no
status filter (`queries.py:45-59`, `:76-89`, `:131-137`, `:150-187`).

- [ ] **Step 3: Implement** — `tenant_ledger/queries.py`, five edits
  (hash-free read path only):

(a) `account_balances` (replace lines 45-59):

```python
def account_balances(db: Session, firm_id: str) -> dict[str, list[dict]]:
    """Balances by account code — the chart of accounts view. Posted
    journals only: pending and cancelled never count."""
    rows = db.execute(
        select(models.Account.code, models.Account.currency,
               func.sum(_balance_expr()))
        .join(models.Posting,
              models.Posting.account_id == models.Account.id)
        .join(models.Journal,
              models.Posting.journal_id == models.Journal.id)
        .where(models.Account.firm_id == firm_id,
               models.Journal.status == "posted")
        .group_by(models.Account.code, models.Account.currency)
    ).all()
    result: dict[str, list[dict]] = {}
    for code, currency, total in rows:
        result.setdefault(code, []).append(
            {"currency": currency, "balance_cents": int(total or 0)})
    return result
```

(b) `trial_balance` (replace lines 62-73) — consistency-by-construction
with `verify_chain`'s posted-only trial:

```python
def trial_balance(db: Session, firm_id: str) -> int:
    """Sum of debit-positive postings across every account over posted
    journals: zero by invariant (total debits equal total credits). Same
    population as verify_chain's trial balance."""
    total = db.execute(
        select(func.sum(
            case((models.Posting.direction == "debit",
                  models.Posting.amount),
                 else_=-models.Posting.amount)))
        .join(models.Account,
              models.Posting.account_id == models.Account.id)
        .join(models.Journal,
              models.Posting.journal_id == models.Journal.id)
        .where(models.Account.firm_id == firm_id,
               models.Journal.status == "posted")).scalar()
    return int(total or 0)
```

Honest note (also into DESIGN.md): for balanced journals this change is NOT
observable through the return value — both populations sum to zero; the
change aligns the measured population with `verify_chain` so future
divergence cannot hide. The observable parity is asserted through
`account_balances`/`summary`/`list_clients` above.

(c) `list_accounts` (lines 76-89): add the same Journal join and
`models.Journal.status == "posted"` to the where clause.

(d) `list_clients` balance subquery (lines 131-137):

```python
        balance = db.execute(
            select(func.sum(_balance_expr()))
            .select_from(models.Account)
            .join(models.Posting,
                  models.Posting.account_id == models.Account.id)
            .join(models.Journal,
                  models.Posting.journal_id == models.Journal.id)
            .where(models.Posting.account_id == account.id,
                   models.Journal.status == "posted")
        ).scalar() or 0
```

`journal_count` (lines 138-140) intentionally UNCHANGED — it counts journals
touching the account regardless of status (a listing count, not a money
aggregate; CHOICE-05, documented in Task 6).

(e) `summary` (lines 150-187): add `models.Journal.status == "posted"` to
the where clause (the Journal join already exists at line 174).

`journal_page` (lines 190-223) UNCHANGED — listings show all statuses with
the status field in the response (CHOICE-05).

- [ ] **Step 4: GREEN** — `bash docs/tl-test.sh tests/test_read_parity.py -v` -> pass.
- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green.
- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/queries.py tests/test_read_parity.py
git commit -m "fix: all money aggregates count posted journals only — read models agree with balance and trial"
```

## Task 5: Regression pins (existing correct behavior — expected GREEN on write)

These pin contracts that are correct today so later phases cannot regress
them. **TDD exemption, explicit:** these are not behavior changes; each is
expected to pass immediately. Any RED here means the assumption is wrong —
stop and report, do not force-green.

- [ ] **Step 1: Append to `tests/test_fx.py`:**

```python
def test_fx_retry_leaves_no_half_pair(ledger):
    # Coverage strengthening, not a fix: the pair is atomic today via the
    # single-transaction commit (routers/fx.py raises before commit on
    # dedupe conflict). This pin proves no orphan half-pair survives a
    # retried FX request.
    _deposit(ledger)
    assert _fx(ledger).status_code == 200
    resp = _fx(ledger)
    assert resp.status_code == 409
    journals = ledger.client.get("/v1/clients/C-001/journals").json()[
        "journals"]
    fx = [j for j in journals if j["type"].startswith("fx_")]
    assert len(fx) == 2
    assert len({j["fx_pair"] for j in fx}) == 1


def test_fx_half_minor_boundary_rounds_up(ledger):
    _deposit(ledger, amount=0.01)
    resp = _fx(ledger, sell_amount=0.01, rate=0.5)
    assert resp.status_code == 200
    assert resp.json()["buy_amount_minor"] == 1


def test_fx_sub_minor_conversion_is_rejected(ledger):
    _deposit(ledger, amount=0.01)
    resp = _fx(ledger, sell_amount=0.01, rate=0.4)
    assert resp.status_code == 400
    assert resp.json()["error"]["reasons"][0]["code"] == "E_BAD_AMOUNT"
```

- [ ] **Step 2: Append to `tests/test_api.py`:**

```python
def test_identical_movements_with_distinct_external_ids_both_book(ledger):
    # R7 pin: identical unsigned movements are distinct when external_id
    # differs — dedupe-by-design does not collapse legitimate repeats.
    _import(ledger, [make_row("C-001", amount=100.0, external_id="a"),
                     make_row("C-001", amount=100.0, external_id="b")])
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"][0]["balance_cents"] == 20000
```

- [ ] **Step 3: Run** — `bash docs/tl-test.sh tests/test_fx.py tests/test_api.py -v` -> all pass (4 new + existing).

NOTE: helper signatures verified against `tests/test_fx.py`:
`_deposit(ledger, ref="C-001", amount=100.0, currency="USD")` posts via
`/v1/imports`; `_fx(ledger, **extra)` posts to `/v1/fx-journals` with body
`{client_ref, sell_currency, sell_amount, buy_currency, rate, occurred_on}`
— `_fx(ledger, sell_amount=0.01, rate=0.5)` and
`_deposit(ledger, amount=0.01)` are valid calls as written. The
zero-round rejection is `E_BAD_AMOUNT` with message "converted amount
rounds to zero" (`routers/fx.py:74-77`), error shape
`resp.json()["error"]["reasons"][0]["code"]`.

- [ ] **Step 4: Commit**

```bash
git add tests/test_fx.py tests/test_api.py
git commit -m "test: pin FX pair atomicity, rounding boundaries, and external_id-distinct dedupe"
```

## Task 6: Phase 1 documentation (re-sharpen existing docs)

- [ ] **Step 1: `docs/DESIGN.md`** — insert a "Read-model populations"
  subsection after the Holds section:

```markdown
## Read-model populations

| Read model | Journal statuses counted | Anchor |
|---|---|---|
| `client_balance` (default) | posted | `queries.py:client_balance` |
| `client_balance?include_pending=true` | posted + pending | same |
| `available_cents` | posted balance - active holds | `queries.py:client_view` |
| `account_balances`, `/v1/accounts`, client directory balances, monthly summary, `trial_balance` | posted | Phase 1 parity fix |
| Verification trial balance | posted | `journals.py:verify_chain` |
| Verification chain walk | ALL (posted + pending + cancelled) — every chained journal, because successors link through them | Phase 1 walk fix |
| `journal_page`, client `journal_count` | all statuses (history listings, status field in response) | `queries.py:journal_page` |

Pending journals are immutable drafts: they post or cancel; corrections to a
*posted* journal go through reversal. Only posted journals can be reversed
(`reverse_journal` rejects pending/cancelled originals). No overdraft
constraint is enforced — a withdrawal may book against an empty balance;
availability is a hold concern, not a ledger constraint.
```

- [ ] **Step 2: `docs/ARCHITECTURE.md`** — in the invariants list, append to
  invariant 5: "The verification walk covers every chained journal (posted,
  pending, cancelled); the trial balance covers posted journals only." In
  the C4 component diagram audit line, note post/cancel audit lives in
  `journals.py`.
- [ ] **Step 3: `docs/GAP-ANALYSIS.md`** — prepend a status block:

```markdown
> **Status (2026-11-28):** GAPs 1-3 are implemented (commit 855213c); the
> reconciliation endpoint is `POST /v1/statements/{id}/reconcile` (this
> doc's `/v1/reconciliation-runs` naming is retired). Residual hardening
> of those features is specified in
> `docs/plans/2026-11-28-ledger-audit-fixes/`. GAP 4 (bitemporal) remains
> open and unapproved. Comparative research:
> `docs/research/2026-11-28-real-world-ledger-practices.md`.
```

- [ ] **Step 4: Run full suite** — `bash docs/tl-test.sh` -> green (docs-only change).
- [ ] **Step 5: Commit** — `git add docs/ && git commit -m "docs: read-model populations, verification walk semantics, gap-analysis status header"`

**Phase 1 acceptance:** `bash docs/tl-test.sh` -> 65 baseline + 11 new tests
= 76 passed, 0 failed. Every phase-1 behavior has a RED-first test except
the four labeled regression pins.

**Phase 1 rollback:** each task is one micro-commit; `git revert <sha>` per
task. No schema, hash-formula, or stored-data change anywhere in Phase 1
(verified: walk-population only, read-path filters only, additive audit rows).
