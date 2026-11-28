# Phase 3 — Reconciliation: Scope, Signed Per-Currency Variance, Match Discipline

> **Status: PROPOSED — NOT APPROVED.** Requires CHOICE-07/08/09/10
> sign-off and the pre-implementation gate before any code change. Code
> below is the proposed implementation; RED expectations are derived from
> cited source lines and must be confirmed by the executor at RED time.

**Dependencies:** Phase 2 landed and green. Phase 4 Migration 2 handles the
live-DB rollout of `statement.content_hash` (Task 5's column).

**Line anchors note:** line numbers below refer to
`tenant_ledger/reconciliation.py` at commit `4e4475f`; they shift as tasks
land — anchor edits by the quoted code, not the numbers.

**Verified defects (commit 4e4475f):**
- Single mixed-currency `variance_minor` (`reconciliation.py:208-211`,
  `models.py:217`) — sums across currencies and ignores movement
  direction within each side.
- Greedy first-candidate matching (`reconciliation.py:156-162, 169-174`) —
  the exact stage lacks a client/type guard; both stages take the first
  candidate when several survive.
- `.first()`-posting amount (`reconciliation.py:137-143`) — undefined
  role; works today only because both legs of every current journal carry
  equal amounts.
- Implicit population: all posted firm journals within the statement
  lines' min/max dates (`reconciliation.py:107-119`) — internal
  client-to-client transfers (no external cash movement) surface as
  unmatched-internal noise.
- No import identity: every `POST /v1/statements` creates a new row
  (`reconciliation.py:26-86`). HONEST framing: re-import creates separate
  statement records — never duplicate lines inside one statement — and
  reconciliation is per-statement, so within-run variance does NOT
  automatically double. The gap is retry-safety, not double-counting.
- No evidence immutability triggers on `reconciliation_run` /
  `statement_line`.

**Corrections vs the previous revision (this file, gate finding 5):**
1. Task 2's first test previously asserted `{"USD": -5000, "EUR": 6000}`
   from a seed whose internal journals ALSO went unmatched (a USD deposit
   100 and an EUR deposit 100 with no matching lines): the honest residual
   for that seed is `{"USD": -15000, "EUR": -4000}`. The seed now adds the
   matched pair of lines so the internal journals are consumed and the
   asserted residuals are reachable. Assertions unchanged.
2. Task 3's test previously used a line with an unknown `client_ref`
   against two same-`external_id` journals (breaks under Task 4's
   client-leg filter), then a same-client pair differing only by
   `occurred_on` (breaks against the period: the statement's period
   defaults to the line dates, so the journal dated outside them never
   enters the candidate pool). Final fix: same-client, same-date, same
   external_id — differentiated only by `idempotency_key` (the `ik:`
   dedupe basis ignores every other field, `validation.py:89-90`), so
   both journals book, both sit inside the period, and both are exact
   candidates. Assertion intent unchanged.
3. Every task now carries complete implementation code.

---

## Task 1 — Explicit population and period (CHOICE-07)

- [ ] **Step 1: Write the failing tests** — new file
  `tests/test_recon_contracts.py`:

```python
"""Reconciliation contracts: explicit scope (custody population excludes
internal transfers), per-currency direction-aware variance with an honest
clean predicate, ambiguity never resolved greedily, client-leg amounts,
and import retry identity."""
import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from factories import make_row
from tenant_ledger import models


def _seed_two_clients_with_transfer(ledger):
    ledger.client.post("/v1/imports", json={"rows": [
        make_row("A-1", amount=100.0, external_id="dep-a"),
        make_row("B-1", amount=50.0, external_id="dep-b")]})
    ledger.client.post("/v1/transfers", json={
        "from_ref": "A-1", "to_ref": "B-1", "amount": 20.0,
        "currency": "USD", "occurred_on": "2026-01-15"})
    resp = ledger.client.post("/v1/statements", json={
        "source_label": "custody", "lines": [
            {"client_ref": "A-1", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "dep-a"},
            {"client_ref": "B-1", "type": "deposit", "amount": 50.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "dep-b"}]})
    assert resp.status_code == 200
    return resp.json()


def test_reconciliation_scope_excludes_internal_transfers_by_default(ledger):
    statement = _seed_two_clients_with_transfer(ledger)
    run = ledger.client.post(
        f"/v1/statements/{statement['id']}/reconcile", json={}).json()
    # default (custody) population: both deposits match, and the internal
    # A->B transfer is out of scope — neither matched nor counted
    assert run["matched_count"] == 2
    assert run["unmatched_internal_count"] == 0
    assert run["results"]["scope"]["include_types"] == [
        "deposit", "withdrawal", "fee"]
    assert run["results"]["scope"]["period_from"] == "2026-01-15"
    assert run["results"]["scope"]["period_to"] == "2026-01-15"


def test_reconciliation_transfer_scope_opt_in_counts_transfer(ledger):
    statement = _seed_two_clients_with_transfer(ledger)
    run = ledger.client.post(
        f"/v1/statements/{statement['id']}/reconcile",
        json={"include_types": ["deposit", "withdrawal", "fee",
                                "transfer"]}).json()
    # client-subledger population: the transfer journal is in scope and,
    # with no transfer line on the statement, surfaces as a break
    assert run["unmatched_internal_count"] == 1
    assert run["results"]["scope"]["include_types"] == [
        "deposit", "withdrawal", "fee", "transfer"]
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_recon_contracts.py -v`
Expected: both FAIL — `run["results"]["scope"]` raises `KeyError` (the
results JSON is `{"lines": ..., "unmatched_internal": ...}` only,
`reconciliation.py:220-222`); additionally the first test fails on
`unmatched_internal_count` (today the transfer journal IS counted: 1, not
0 — the population is all firm journals in range,
`reconciliation.py:113-119`).

- [ ] **Step 3: Implement** — three edits:

(a) `tenant_ledger/schemas.py`, add next to the reconciliation schemas
(after `StatementOut`, line 243):

```python
class ReconcileRequest(BaseModel):
    period_from: str | None = None
    period_to: str | None = None
    include_types: list[str] | None = None
```

(b) `tenant_ledger/routers/reconciliation.py` — change the import line
and the reconcile endpoint (lines 6-9, 37-45):

```python
from ..schemas import (ReconciliationRunOut, ReconcileRequest,
                       StatementImportRequest, StatementOut)
```

```python
@router.post("/statements/{statement_id}/reconcile",
             response_model=ReconciliationRunOut)
def reconcile_endpoint(statement_id: int,
                       payload: ReconcileRequest | None = None,
                       tenant: TenantContext = Depends(require_advisor),
                       db: Session = Depends(get_db)) -> ReconciliationRunOut:
    run = reconcile(
        db, tenant.firm_id, tenant.label, statement_id,
        period_from=payload.period_from if payload else None,
        period_to=payload.period_to if payload else None,
        include_types=payload.include_types if payload else None)
    db.commit()
    return ReconciliationRunOut(**get_run(db, tenant.firm_id, run.id))
```

The optional-body contract keeps existing callers working: `json={}`
deserializes to an all-defaults `ReconcileRequest` (and no body at all
leaves `payload` as `None`).

(c) `tenant_ledger/reconciliation.py` — add
`from .validation import parse_occurred_on` to the module imports (after
`from .errors import bad_request, not_found`), change the `reconcile`
signature (line 89) to:

```python
def reconcile(db: Session, firm_id: str, actor: str,
              statement_id: int, *, period_from: str | None = None,
              period_to: str | None = None,
              include_types: list[str] | None = None
              ) -> models.ReconciliationRun:
```

and replace the lines/period/journals region (lines 101-119) with:

```python
    lines = db.execute(
        select(models.StatementLine).where(
            models.StatementLine.statement_id == statement_id)
        .order_by(models.StatementLine.id)).scalars().all()

    # explicit population scope. include_types defaults to the custody
    # population (deposit/withdrawal/fee): internal client-to-client
    # transfers move no custodian cash, so they are out of scope unless
    # opted in — the opt-in is the client-subledger population where
    # receiver-side transfer lines are expected. fx_sell/fx_buy are
    # never reconcilable: they are firm-position moves, not custodian
    # client money.
    allowed_types = ("deposit", "withdrawal", "fee", "transfer")
    if include_types is not None:
        bad = [t for t in include_types if t not in allowed_types]
        if bad:
            raise bad_request("include_types must be a subset of: "
                              + ", ".join(allowed_types))
        effective_types = list(include_types)
    else:
        effective_types = ["deposit", "withdrawal", "fee"]
    if (period_from is None) != (period_to is None):
        raise bad_request(
            "period_from and period_to must be given together")
    for bound in (period_from, period_to):
        if bound is not None and parse_occurred_on(bound) is None:
            raise bad_request("period bounds must be YYYY-MM-DD dates")
    if (period_from is not None and period_to is not None
            and period_from > period_to):
        raise bad_request("period_from must be <= period_to")

    # period: explicit bounds, or the statement lines' min/max dates
    # (the previous implicit behavior, now documented and echoed)
    if lines:
        line_min = min(line.occurred_on for line in lines)
        line_max = max(line.occurred_on for line in lines)
    else:
        line_min = line_max = "1970-01-01"
    period_lo = period_from if period_from is not None else line_min
    period_hi = period_to if period_to is not None else line_max

    journals = db.execute(
        select(models.Journal).where(
            models.Journal.firm_id == firm_id,
            models.Journal.status == "posted",
            models.Journal.type.in_(effective_types),
            models.Journal.occurred_on >= period_lo,
            models.Journal.occurred_on <= period_hi)
        .order_by(models.Journal.id)).scalars().all()

    scope_record = {
        "period_from": period_lo, "period_to": period_hi,
        "include_types": effective_types,
        "source_population": ("posted journals of the firm in the period "
                              "restricted to include_types")}
```

and in the run construction (lines 220-222) change the results payload to:

```python
        results=json.dumps({
            "scope": scope_record,
            "lines": results,
            "unmatched_internal": unmatched_internal}, sort_keys=True))
```

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_recon_contracts.py -v` -> 2 passed.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Verified
  against every existing recon test in `test_gap_impl.py`: none of their
  workloads contain transfer or fx journals, so the type filter and
  scope echo are behavior-preserving for them
  (`test_statement_import_and_exact_match`,
  `test_reconciliation_detects_unmatched_external`,
  `test_reconciliation_detects_unmatched_internal`,
  `test_reconciliation_fuzzy_match_without_external_id`,
  `test_reconciliation_is_firm_scoped`).

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/reconciliation.py tenant_ledger/routers/reconciliation.py tenant_ledger/schemas.py tests/test_recon_contracts.py
git commit -m "fix: reconciliation takes an explicit population scope — custody default excludes internal transfers"
```

---

## Task 2 — Per-currency, direction-aware variance + clean predicate (CHOICE-08)

- [ ] **Step 1: Write the failing tests** — append to
  `tests/test_recon_contracts.py`:

```python
def test_variance_is_per_currency_and_direction_aware(ledger):
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", amount=100.0, external_id="e1"))
    ledger.client.post("/v1/journals", json=make_row(
        "C-002", amount=100.0, currency="EUR", external_id="e2"))
    resp = ledger.client.post("/v1/statements", json={
        "source_label": "two-ccy", "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "e1"},
            {"client_ref": "C-002", "type": "deposit", "amount": 100.0,
             "currency": "EUR", "occurred_on": "2026-01-15",
             "external_id": "e2"},
            {"client_ref": "C-001", "type": "withdrawal", "amount": 50.0,
             "currency": "USD", "occurred_on": "2026-01-15"},
            {"client_ref": "C-002", "type": "deposit", "amount": 60.0,
             "currency": "EUR", "occurred_on": "2026-01-15"}]})
    statement = resp.json()
    run = ledger.client.post(
        f"/v1/statements/{statement['id']}/reconcile", json={}).json()
    # the first two lines match the internal deposits; the breaks are the
    # unmatched USD withdrawal (-5000) and EUR deposit (+6000)
    assert run["variance_by_currency"] == {"USD": -5000, "EUR": 6000}
    assert run["clean"] is False
    assert run["matched_count"] == 2
    assert run["unmatched_external_count"] == 2
    assert run["unmatched_internal_count"] == 0


def test_opposite_direction_breaks_do_not_cancel(ledger):
    # internal: posted withdrawal 50.00 with no statement line
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", type="withdrawal", amount=50.0, external_id="w-9"))
    # external: deposit line 50.00 with no internal journal
    resp = ledger.client.post("/v1/statements", json={
        "source_label": "one-ccy", "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 50.0,
             "currency": "USD", "occurred_on": "2026-01-15"}]})
    statement = resp.json()
    run = ledger.client.post(
        f"/v1/statements/{statement['id']}/reconcile", json={}).json()
    # +5000 external deposit minus (-5000) internal withdrawal: the old
    # unsigned scalar reported 5000 - 5000 = 0 (falsely "no break")
    assert run["variance_by_currency"] == {"USD": 10000}
    assert run["unmatched_external_count"] == 1
    assert run["unmatched_internal_count"] == 1
    assert run["clean"] is False
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_recon_contracts.py -v`
Expected: both FAIL — `variance_by_currency` and `clean` are absent from
the response (`_run_dict` exposes only the column fields,
`reconciliation.py:263-270`; `ReconciliationRunOut` has no such fields,
`schemas.py:245-254`).

- [ ] **Step 3: Implement** — three edits:

(a) `tenant_ledger/reconciliation.py` — replace the variance + run + audit
region (lines 208-239) with:

```python
    # per-currency, direction-aware residual (client perspective):
    # deposit +1, withdrawal -1, fee -1, transfer 0 at custody scope.
    # Zero residual does NOT mean clean — equal-and-opposite one-sided
    # breaks net to zero — so the clean predicate additionally requires
    # zero unmatched/ambiguous counts.
    def _signed(item_type: str, amount: int) -> int:
        return amount * {"deposit": 1, "withdrawal": -1,
                         "fee": -1, "transfer": 0}[item_type]

    variance_by_currency: dict[str, int] = {}
    for entry in results:
        if entry["status"] == "unmatched_external":
            currency = entry["currency"]
            variance_by_currency[currency] = (
                variance_by_currency.get(currency, 0)
                + _signed(entry["type"], entry["amount"]))
        # "ambiguous" entries (Task 3) are neither matched nor breaks yet
    for entry in unmatched_internal:
        currency = entry["currency"]
        variance_by_currency[currency] = (
            variance_by_currency.get(currency, 0)
            - _signed(entry["type"], entry["amount"]))

    # legacy scalar, kept for contract compatibility: the previous
    # direction-blind, currency-mixed number. Deprecated in DESIGN.md.
    variance = sum(entry["amount"] for entry in results
                   if entry["status"] == "unmatched_external")
    variance -= sum(entry["amount"] or 0 for entry in unmatched_internal)

    unmatched_external_count = sum(1 for entry in results
                                   if entry["status"] ==
                                   "unmatched_external")
    ambiguous_count = sum(1 for entry in results
                          if entry["status"] == "ambiguous")
    clean = (ambiguous_count == 0
             and unmatched_external_count == 0
             and len(unmatched_internal) == 0
             and all(v == 0 for v in variance_by_currency.values()))

    run = models.ReconciliationRun(
        firm_id=firm_id, statement_id=statement_id, ran_by=actor,
        matched_count=matched_count,
        unmatched_internal_count=len(unmatched_internal),
        unmatched_external_count=unmatched_external_count,
        variance_minor=variance,
        results=json.dumps({
            "scope": scope_record,
            "lines": results,
            "unmatched_internal": unmatched_internal,
            "variance_by_currency": variance_by_currency,
            "ambiguous_count": ambiguous_count,
            "clean": clean}, sort_keys=True))

    db.add(run)
    _audit(db, firm_id, actor, "reconciliation.run", "reconciliation_run",
           run.id, {
               "statement_id": statement_id,
               "matched": matched_count,
               "unmatched_internal": len(unmatched_internal),
               "unmatched_external": unmatched_external_count,
               "variance_minor": variance,
               "variance_by_currency": variance_by_currency,
               "clean": clean})
    logger.info("reconciliation firm=%s statement=%d matched=%d "
                "unmatched_internal=%d unmatched_external=%d "
                "ambiguous=%d variance_by_currency=%s clean=%s",
                firm_id, statement_id, matched_count,
                len(unmatched_internal), unmatched_external_count,
                ambiguous_count, variance_by_currency, clean)
    return run
```

(b) `tenant_ledger/reconciliation.py` — replace `_run_dict`
(lines 263-270):

```python
def _run_dict(run: models.ReconciliationRun) -> dict:
    results = json.loads(run.results)
    return {"id": run.id, "statement_id": run.statement_id,
            "ran_at": run.ran_at, "ran_by": run.ran_by,
            "matched_count": run.matched_count,
            "unmatched_internal_count": run.unmatched_internal_count,
            "unmatched_external_count": run.unmatched_external_count,
            "variance_minor": run.variance_minor,
            "variance_by_currency": results.get("variance_by_currency",
                                                {}),
            "ambiguous_count": results.get("ambiguous_count", 0),
            "clean": results.get("clean", False),
            "results": results}
```

(c) `tenant_ledger/schemas.py` — replace `ReconciliationRunOut`
(lines 245-254):

```python
class ReconciliationRunOut(BaseModel):
    id: int
    statement_id: int
    ran_at: str
    ran_by: str
    matched_count: int
    unmatched_internal_count: int
    unmatched_external_count: int
    variance_minor: int
    variance_by_currency: dict[str, int] = {}
    ambiguous_count: int = 0
    clean: bool = False
    results: dict
```

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_recon_contracts.py -v` -> 4 passed.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Existing
  recon tests assert only `matched_count` / `unmatched_*_count` /
  `variance_minor` / `results["lines"]` — all preserved (the legacy
  variance formula is byte-identical; the `lines` key is unchanged;
  `match_method` values unchanged for unambiguous single candidates).

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/reconciliation.py tenant_ledger/schemas.py tests/test_recon_contracts.py
git commit -m "fix: reconciliation variance is per-currency, direction-aware, with an honest clean predicate"
```

---

## Task 3 — No greedy ambiguous match

- [ ] **Step 1: Write the failing test** — append to
  `tests/test_recon_contracts.py`:

```python
def test_ambiguous_exact_match_is_not_resolved_greedily(ledger):
    # two same-client deposits share external_id, amount, and currency;
    # distinct idempotency keys make them separately bookable (the ik:
    # dedupe basis ignores every other field, validation.py:89-90) and
    # IDENTICAL occurred_on keeps both inside the statement's line-date
    # period. A line citing that external_id has two indistinguishable
    # candidates: it must be flagged, never paired.
    ledger.client.post("/v1/imports", json={"rows": [
        make_row("C-001", amount=100.0, occurred_on="2026-01-15",
                 external_id="dup", idempotency_key="ik-1"),
        make_row("C-001", amount=100.0, occurred_on="2026-01-15",
                 external_id="dup", idempotency_key="ik-2")]})
    resp = ledger.client.post("/v1/statements", json={
        "source_label": "ambiguous", "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "dup"}]})
    statement = resp.json()
    run = ledger.client.post(
        f"/v1/statements/{statement['id']}/reconcile", json={}).json()
    entry = run["results"]["lines"][0]
    assert entry["status"] == "ambiguous"
    assert entry["journal_id"] is None
    assert len(entry["candidate_journal_ids"]) == 2
    assert run["matched_count"] == 0
    assert run["unmatched_internal_count"] == 2
    assert run["ambiguous_count"] == 1
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_recon_contracts.py -v`
Expected: FAIL — today the exact stage takes the FIRST candidate
(`reconciliation.py:156-162`): `entry["status"] == "matched"`,
`matched_count == 1`, `unmatched_internal_count == 1`.

- [ ] **Step 3: Implement** — `tenant_ledger/reconciliation.py`, replace
  the matching loop (lines 145-194; after Task 1/2 the loop still reads
  `journal_amounts`):

```python
    matched_journal_ids = set()
    results = []
    matched_count = 0

    for line in lines:
        match = None
        method = None
        ambiguous = False
        candidate_ids: list[int] = []

        # 1. exact match on external_id + amount + currency. More than
        # one surviving candidate is AMBIGUOUS — never resolved greedily:
        # the line is flagged for human resolution, no journal is
        # consumed, and the natural-key stage is skipped for that line.
        if line.external_id:
            exact = [journal for journal in by_external.get(
                line.external_id, [])
                if journal.id not in matched_journal_ids
                and journal_amounts.get(journal.id) == line.amount
                and journal.currency == line.currency]
            if len(exact) == 1:
                match = exact[0]
                method = "external_id"
            elif len(exact) > 1:
                ambiguous = True
                candidate_ids = [journal.id for journal in exact]

        # 2. natural key (client_ref + type + currency + occurred_on) +
        #    amount — only when the exact stage reached no verdict.
        if match is None and not ambiguous:
            key = (line.client_ref, line.type, line.currency,
                   line.occurred_on)
            natural = [journal for journal in by_natural.get(key, [])
                       if journal.id not in matched_journal_ids
                       and journal_amounts.get(journal.id) == line.amount]
            if len(natural) == 1:
                match = natural[0]
                method = "natural_key"
            elif len(natural) > 1:
                ambiguous = True
                candidate_ids = [journal.id for journal in natural]

        if ambiguous:
            results.append({
                "line_id": line.id, "external_id": line.external_id,
                "client_ref": line.client_ref, "type": line.type,
                "amount": line.amount, "currency": line.currency,
                "occurred_on": line.occurred_on,
                "status": "ambiguous", "journal_id": None,
                "match_method": None,
                "candidate_journal_ids": candidate_ids})
        elif match is not None:
            matched_journal_ids.add(match.id)
            line.matched_journal_id = match.id
            matched_count += 1
            results.append({
                "line_id": line.id, "external_id": line.external_id,
                "client_ref": line.client_ref, "type": line.type,
                "amount": line.amount, "currency": line.currency,
                "occurred_on": line.occurred_on,
                "status": "matched", "journal_id": match.id,
                "match_method": method})
        else:
            results.append({
                "line_id": line.id, "external_id": line.external_id,
                "client_ref": line.client_ref, "type": line.type,
                "amount": line.amount, "currency": line.currency,
                "occurred_on": line.occurred_on,
                "status": "unmatched_external", "journal_id": None,
                "match_method": None})
```

The exact stage keeps its no-client-guard semantics deliberately: the
custodian's `external_id` vouches the pairing, and the ambiguity flag is
what resolves the collision risk (two survivors are never silently
paired). Task 4's client-leg amount filter then removes candidates whose
client side does not line up with the line.

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_recon_contracts.py -v` -> 5 passed.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Existing
  tests have no multi-candidate scenarios, so single-candidate matching
  is behavior-preserving.

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/reconciliation.py tests/test_recon_contracts.py
git commit -m "fix: ambiguous matches are flagged, never resolved greedily"
```

---

## Task 4 — Client-leg amount resolution (+ transfer legs)

- [ ] **Step 1: Write the failing tests** — append to
  `tests/test_recon_contracts.py`:

```python
def test_match_amount_resolves_the_client_leg_not_the_first_posting(ledger):
    occurred = "2026-01-15"
    ledger.client.post("/v1/imports", json={"rows": [
        make_row("C-001", amount=100.0, occurred_on=occurred,
                 external_id="seed-dep"),
        make_row("C-001", type="fee", amount=5.0, occurred_on=occurred,
                 external_id="seed-fee")]})
    factory = ledger.client.app.state.session_factory
    # a balanced 3-leg fee journal with UNEQUAL legs: client debit 10000,
    # custody credit 4000, income credit 6000. Custody is inserted FIRST
    # so .first() (the old resolution) returns 4000, not the client's
    # 10000. NOTE: this row carries dummy hashes — it is chain-forged by
    # design; this test never calls /v1/verification.
    with factory() as db:
        db.add(models.Journal(
            firm_id=ledger.firm_id, type="fee", client_ref="C-001",
            currency="USD", occurred_on=occurred, source="api",
            status="posted", dedupe_hash="hand-fee-1", expected_legs=3,
            prev_hash="0" * 64, entry_hash="hand-fee-1", created_by="t"))
        db.flush()
        journal_id = db.execute(select(models.Journal.id).where(
            models.Journal.dedupe_hash == "hand-fee-1")).scalar_one()
        legs = (("custody:default", "credit", 4000),
                ("income:fees", "credit", 6000),
                ("client:C-001", "debit", 10000))
        for code, direction, amount in legs:
            account_id = db.execute(select(models.Account.id).where(
                models.Account.firm_id == ledger.firm_id,
                models.Account.code == code)).scalar_one()
            db.add(models.Posting(journal_id=journal_id,
                                  account_id=account_id,
                                  direction=direction, amount=amount))
        db.commit()
    resp = ledger.client.post("/v1/statements", json={
        "source_label": "legs", "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": occurred,
             "external_id": "seed-dep"},
            {"client_ref": "C-001", "type": "fee", "amount": 100.0,
             "currency": "USD", "occurred_on": occurred},
            {"client_ref": "C-001", "type": "fee", "amount": 40.0,
             "currency": "USD", "occurred_on": occurred}]})
    statement = resp.json()
    run = ledger.client.post(
        f"/v1/statements/{statement['id']}/reconcile", json={}).json()
    # deposit matches exactly; the fee-100 line matches the hand journal
    # on the CLIENT leg (the old .first() resolution returned 4000);
    # the fee-40 line never matches a 10000 client leg
    assert run["matched_count"] == 2
    fee_line = [entry for entry in run["results"]["lines"]
                if entry["type"] == "fee"
                and entry["amount"] == 10000][0]
    assert fee_line["status"] == "matched"
    assert fee_line["journal_id"] == journal_id
    assert fee_line["match_method"] == "natural_key"
    forty = [entry for entry in run["results"]["lines"]
             if entry["amount"] == 4000][0]
    assert forty["status"] == "unmatched_external"
    # the seeded 5.00 fee journal stays unmatched (no line for it)
    assert run["unmatched_internal_count"] == 1


def test_transfer_receiver_line_matches_via_client_leg(ledger):
    statement = _seed_two_clients_with_transfer(ledger)
    resp = ledger.client.post("/v1/statements", json={
        "source_label": "subledger", "lines": [
            {"client_ref": "B-1", "type": "transfer", "amount": 20.0,
             "currency": "USD", "occurred_on": "2026-01-15"}]})
    subledger_statement = resp.json()
    # client-subledger population: the receiver's transfer line finds the
    # journal via the RECEIVER's leg — transfers never carry external_id
    # (TransferRequest has no external_id field, schemas.py:109-117), so
    # this is natural-key-only by construction
    run = ledger.client.post(
        f"/v1/statements/{subledger_statement['id']}/reconcile",
        json={"include_types": ["transfer"]}).json()
    assert run["matched_count"] == 1
    assert run["unmatched_internal_count"] == 0
    assert run["results"]["lines"][0]["match_method"] == "natural_key"
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_recon_contracts.py -v`
Expected: both FAIL — the first on `matched_count == 2` (the fee-100 line
cannot match: `journal_amounts` is the first posting, custody 4000,
`reconciliation.py:137-143`); the second on `matched_count == 1` (the
natural-key index is keyed by `journal.client_ref` — the sender A-1 only,
`reconciliation.py:127-132` — so B-1's line finds no candidate).

- [ ] **Step 3: Implement** — `tenant_ledger/reconciliation.py`, replace
  the indexes/amounts region (lines 121-143) with:

```python
    # client-leg amounts per journal: the amount on each client account
    # the journal touches — the amount "as the client sees it", the
    # role-matched amount (transfers have one entry per side).
    leg_rows = db.execute(
        select(models.Posting.journal_id, models.Account.ref,
               models.Posting.amount)
        .join(models.Account,
              models.Posting.account_id == models.Account.id)
        .where(models.Account.kind == "client",
               models.Posting.journal_id.in_(
                   [journal.id for journal in journals]))).all()
    client_legs: dict[int, dict[str, int]] = {}
    for journal_id, ref, amount in leg_rows:
        client_legs.setdefault(journal_id, {})[ref] = amount
    # report amount per journal: the journal's own client's leg (the
    # sender's for transfers — both legs are equal by construction)
    journal_amounts = {
        journal.id: client_legs.get(journal.id, {}).get(journal.client_ref)
        for journal in journals}

    # index journals by external_id for exact matching
    by_external = {}
    for journal in journals:
        if journal.external_id:
            by_external.setdefault(journal.external_id, []).append(journal)

    # natural key: (client_ref, type, currency, occurred_on). Non-transfer
    # journals are indexed under their client_ref; transfer journals are
    # indexed under BOTH client legs — in the client-subledger population
    # the receiver's line must find the journal too.
    by_natural = {}
    for journal in journals:
        keys = {(journal.client_ref, journal.type, journal.currency,
                 journal.occurred_on)}
        if journal.type == "transfer":
            keys.update((ref, journal.type, journal.currency,
                         journal.occurred_on)
                        for ref in client_legs.get(journal.id, {}))
        for key in keys:
            by_natural.setdefault(key, []).append(journal)
```

and inside the Task 3 matching loop, change the two amount filters from
`journal_amounts.get(journal.id) == line.amount` to
`client_legs.get(journal.id, {}).get(line.client_ref) == line.amount`
(the complete loop with the updated filters):

```python
    for line in lines:
        match = None
        method = None
        ambiguous = False
        candidate_ids: list[int] = []

        if line.external_id:
            exact = [journal for journal in by_external.get(
                line.external_id, [])
                if journal.id not in matched_journal_ids
                and client_legs.get(journal.id, {}).get(
                    line.client_ref) == line.amount
                and journal.currency == line.currency]
            if len(exact) == 1:
                match = exact[0]
                method = "external_id"
            elif len(exact) > 1:
                ambiguous = True
                candidate_ids = [journal.id for journal in exact]

        if match is None and not ambiguous:
            key = (line.client_ref, line.type, line.currency,
                   line.occurred_on)
            natural = [journal for journal in by_natural.get(key, [])
                       if journal.id not in matched_journal_ids
                       and client_legs.get(journal.id, {}).get(
                           line.client_ref) == line.amount]
            if len(natural) == 1:
                match = natural[0]
                method = "natural_key"
            elif len(natural) > 1:
                ambiguous = True
                candidate_ids = [journal.id for journal in natural]
```

(the `if ambiguous / elif match / else` result blocks from Task 3 are
unchanged). A journal with no leg for the line's client returns `None`
from the filter and can never match that line.

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_recon_contracts.py -v` -> 7 passed.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Equal-leg
  journals make the client-leg resolution numerically identical to the
  old first-posting value, so every existing recon test
  (`test_statement_import_and_exact_match`,
  `test_reconciliation_fuzzy_match_without_external_id`, etc.) is
  behavior-preserving.

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/reconciliation.py tests/test_recon_contracts.py
git commit -m "fix: match amounts resolve from the client-side leg, not the first posting; transfer lines match per leg"
```

---

## Task 5 — Import identity retry contract (CHOICE-09)

- [ ] **Step 1: Write the failing tests** — append to
  `tests/test_recon_contracts.py`:

```python
def test_statement_reimport_is_a_retry(ledger):
    payload = {
        "source_label": "Prime Custodian Nov",
        "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "cust-001"}]}
    first = ledger.client.post("/v1/statements", json=payload)
    assert first.status_code == 200
    second = ledger.client.post("/v1/statements", json=payload)
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert len(ledger.client.get("/v1/statements").json()) == 1
    events = ledger.client.get("/v1/audit").json()["events"]
    imports = [e for e in events if e["action"] == "statement.import"]
    assert len(imports) == 1


def test_statement_with_different_content_is_new(ledger):
    base = {"source_label": "Prime Custodian Nov",
            "lines": [{"client_ref": "C-001", "type": "deposit",
                       "amount": 100.0, "currency": "USD",
                       "occurred_on": "2026-01-15",
                       "external_id": "cust-001"}]}
    first = ledger.client.post("/v1/statements", json=base)
    changed = {"source_label": "Prime Custodian Nov",
               "lines": [{"client_ref": "C-001", "type": "deposit",
                          "amount": 90.0, "currency": "USD",
                          "occurred_on": "2026-01-15",
                          "external_id": "cust-001"}]}
    second = ledger.client.post("/v1/statements", json=changed)
    assert second.json()["id"] != first.json()["id"]
    assert len(ledger.client.get("/v1/statements").json()) == 2
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_recon_contracts.py -v`
Expected: both FAIL — every import inserts a new Statement row
(`reconciliation.py:72-75`): the retry produces id 2 (assertions on id
equality and list length 1 fail) and two audit events.

- [ ] **Step 3: Implement** — three edits:

(a) `tenant_ledger/models.py` — extend `Statement` (lines 155-171):
column after `line_count` (line 170):

```python
    content_hash: Mapped[str | None] = mapped_column(
        Text, comment="sha256 of source_label + canonical lines; retry identity")
```

and `__table_args__` (lines 160-162):

```python
    __table_args__ = (
        UniqueConstraint("firm_id", "content_hash",
                         name="uq_statement_content"),
        Index("ix_statement_firm_id", "firm_id", "id"),
    )
```

(`UniqueConstraint` is already imported, `models.py:3-4`. SQLite UNIQUE
allows multiple NULLs, so pre-backfill live rows do not collide.)

(b) `tenant_ledger/reconciliation.py` — add `import hashlib` to the
module imports (after `import json`), add the shared helper after the
logger line:

```python
def statement_content_hash(source_label: str,
                           validated_lines: list[dict]) -> str:
    """Content identity of an imported statement: sha256 over the
    canonical JSON of source_label + the normalized lines, sorted. Shared
    by import (retry detection) and the Phase 4 migration backfill so the
    two computations can never drift apart."""
    content = json.dumps({
        "source_label": source_label,
        "lines": sorted(validated_lines, key=lambda line: (
            line["client_ref"], line["type"], line["currency"],
            line["amount"], line["occurred_on"],
            line["external_id"] or ""))},
        sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()
```

and in `import_statement`, replace the insert region (lines 72-86) with:

```python
    # content identity: a retried identical import RETURNS the stored
    # statement (same id, no new rows, exactly one audit event). Honest
    # framing: re-import was never duplicate lines within a statement,
    # and reconcile is per-statement, so within-run variance never
    # doubled — this is retry-safety, not a double-count fix. Identity is
    # over NORMALIZED content: two payloads with the same economics
    # (e.g. amount 100 vs "100.0") are the same statement.
    content_hash = statement_content_hash(source_label, validated)
    existing = db.execute(
        select(models.Statement).where(
            models.Statement.firm_id == firm_id,
            models.Statement.content_hash == content_hash)
    ).scalar_one_or_none()
    if existing is not None:
        logger.info("statement import replayed firm=%s id=%d",
                    firm_id, existing.id)
        return existing

    statement = models.Statement(firm_id=firm_id, source_label=source_label,
                                 imported_by=actor,
                                 line_count=len(validated),
                                 content_hash=content_hash)
    db.add(statement)
    db.flush()
    for v in validated:
        db.add(models.StatementLine(
            statement_id=statement.id, firm_id=firm_id,
            external_id=v["external_id"], client_ref=v["client_ref"],
            type=v["type"], amount=v["amount"], currency=v["currency"],
            occurred_on=v["occurred_on"]))
    _audit(db, firm_id, actor, "statement.import", "statement", statement.id,
           {"source_label": source_label, "line_count": len(validated)})
    logger.info("statement imported firm=%s id=%d lines=%d source=%s",
                firm_id, statement.id, len(validated), source_label)
    return statement
```

(c) `tenant_ledger/routers/reconciliation.py` — the
`import_statement_endpoint` (lines 14-27) already returns fields that
exist on the replayed row; no change needed.

Live-DB rollout of the column: Phase 4 Migration 2 (ALTER + backfill +
unique index). Fresh test DBs get it from `create_all`.

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_recon_contracts.py -v` -> 9 passed.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. Existing
  tests import distinct content per statement; cross-firm identical
  imports (`test_reconciliation_is_firm_scoped`) collide on neither
  UNIQUE arm (different firm_id AND different hash row).

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/models.py tenant_ledger/reconciliation.py tests/test_recon_contracts.py
git commit -m "fix: identical custodian statement re-import is a retry, not a new statement"
```

---

## Task 6 — Evidence immutability vs mutable projection (CHOICE-10)

- [ ] **Step 1: Write the failing test** — append to
  `tests/test_recon_contracts.py`:

```python
def test_reconciliation_evidence_is_append_only(ledger):
    ledger.client.post("/v1/imports", json={"rows": [
        make_row("C-001", amount=100.0, external_id="cust-001")]})
    resp = ledger.client.post("/v1/statements", json={
        "source_label": "s", "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "cust-001"}]})
    statement = resp.json()
    run = ledger.client.post(
        f"/v1/statements/{statement['id']}/reconcile", json={}).json()
    assert run["matched_count"] == 1
    factory = ledger.client.app.state.session_factory
    line_id = run["results"]["lines"][0]["line_id"]
    run_id = run["id"]
    # the projection column stays mutable — reconcile re-points it per
    # run (reconciliation.py:178); resetting it must keep working
    with factory() as db:
        db.execute(update(models.StatementLine).where(
            models.StatementLine.id == line_id).values(
            matched_journal_id=None))
        db.commit()
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(update(models.StatementLine).where(
                models.StatementLine.id == line_id).values(amount=1))
            db.commit()
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(update(models.ReconciliationRun).where(
                models.ReconciliationRun.id == run_id).values(
                variance_minor=0))
            db.commit()
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(delete(models.StatementLine).where(
                models.StatementLine.id == line_id))
            db.commit()
```

- [ ] **Step 2: Run to verify RED**

Run: `bash docs/tl-test.sh tests/test_recon_contracts.py -v`
Expected: FAIL — no triggers guard `reconciliation_run` or
`statement_line` (`db.py:92-106`), so the amount UPDATE, the run UPDATE,
and the DELETE all commit silently.

- [ ] **Step 3: Implement** — `tenant_ledger/db.py`
  `_create_triggers`, append after the Phase 2 statement-table loop:

```python
        # Reconciliation runs are immutable evidence. Statement lines are
        # imported content plus ONE mutable projection column:
        # matched_journal_id (re-pointed by each reconcile run). The
        # trigger blocks every other column change and all deletes.
        conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS reconciliation_run_no_update "
            "BEFORE UPDATE ON reconciliation_run "
            "BEGIN SELECT RAISE(ABORT, "
            "'reconciliation_run is append-only'); END")
        conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS reconciliation_run_no_delete "
            "BEFORE DELETE ON reconciliation_run "
            "BEGIN SELECT RAISE(ABORT, "
            "'reconciliation_run is append-only'); END")
        conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS statement_line_content_immutable "
            "BEFORE UPDATE ON statement_line "
            "WHEN NEW.statement_id != OLD.statement_id "
            "  OR NEW.firm_id != OLD.firm_id "
            "  OR NEW.client_ref != OLD.client_ref "
            "  OR NEW.type != OLD.type "
            "  OR NEW.amount != OLD.amount "
            "  OR NEW.currency != OLD.currency "
            "  OR NEW.occurred_on != OLD.occurred_on "
            "  OR NEW.external_id IS NOT OLD.external_id "
            "BEGIN SELECT RAISE(ABORT, "
            "'statement_line content is append-only'); END")
        conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS statement_line_no_delete "
            "BEFORE DELETE ON statement_line "
            "BEGIN SELECT RAISE(ABORT, "
            "'statement_line is append-only'); END")
```

`matched_journal_id` is deliberately absent from the WHEN clause
(null-safe `IS NOT` comparisons follow the existing journal trigger's
pattern, `db.py:86-88`). Alternatives (move the projection out of
`statement_line`, or drop the column in a later version) remain marked
and unchosen.

- [ ] **Step 4: Run to verify GREEN** — `bash docs/tl-test.sh tests/test_recon_contracts.py -v` -> 10 passed.

- [ ] **Step 5: Full suite** — `bash docs/tl-test.sh` -> green. The only
  `statement_line` writer is `reconcile`'s `matched_journal_id` mutation
  (`reconciliation.py:178`) — allowed by the scoped guard.

- [ ] **Step 6: Commit**

```bash
git add tenant_ledger/db.py tests/test_recon_contracts.py
git commit -m "fix: reconciliation evidence is append-only; only the match projection column is mutable"
```

---

## Task 7 — Phase 3 documentation

- [ ] **Step 1: `docs/DESIGN.md`** — extend the reconciliation section
  (or add one after Statements) with:

```markdown
## Reconciliation contracts

Matching is EXACT (zero tolerance): statement/journal dates must line up
exactly; tolerance and per-source point-in-time are future extensions.
Two stages: exact on `external_id` + amount + currency (the custodian's
reference vouches the pairing — no client guard), then natural key
`(client_ref, type, currency, occurred_on)` + amount, resolved from the
CLIENT-SIDE leg of the journal (transfers: one leg per side). More than
one surviving candidate is AMBIGUOUS — flagged with candidate ids, never
resolved greedily.

Population is explicit: `include_types` defaults to the custody
population (deposit/withdrawal/fee — internal transfers move no custodian
cash); `include_types=["transfer"]` opts into the client-subledger
population where receiver-side lines are expected. Period defaults to the
statement lines' min/max dates and can be given explicitly. Out-of-scope
journals are neither matched nor counted.

Variance is per-currency and direction-aware (deposit +, withdrawal/fee
-, transfer 0 at custody scope). `clean` requires zero residual AND zero
unmatched/ambiguous counts — zero residual alone never means clean. The
legacy `variance_minor` scalar (direction-blind, currency-mixed) is kept
for compatibility and deprecated.

Import identity: a retried identical statement import returns the stored
statement (identity over NORMALIZED content). Re-import was never
duplicate lines within a statement; reconcile is per-statement.
```

- [ ] **Step 2: Run full suite** — `bash docs/tl-test.sh` -> green (docs only).
- [ ] **Step 3: Commit** — `git add docs/DESIGN.md && git commit -m "docs: reconciliation scope, matching, variance, and import-retry contracts"`

---

**Intentional-delta register (existing tests that change behavior):** none
silently. All existing recon tests keep their expectations because (a) the
legacy `variance_minor` formula is byte-identical, (b) single-candidate
matching is behavior-preserving, (c) no existing workload contains
transfers, ambiguous candidates, or asymmetric journals. If RED-time
verification finds an existing test that encodes greedy/unsigned behavior,
the delta must be stated and justified in that task's commit message —
never silently weakened.

**Phase 3 acceptance:** `bash docs/tl-test.sh` -> green with 10 new tests
(9 RED-first, 0 pins; expected suite total 80 + 10 = 90).

**Phase 3 rollback:** per-task micro-commit revert. Schema additions are
one additive nullable column + UNIQUE constraint (reverse: drop index +
column requires Phase 4's documented backup-transform-restore path) and
triggers (reverse: DROP TRIGGER per name). `variance_minor` formula
untouched throughout.
