# Gap Register - Fresh Behavioral Audit (tenant-ledger)

Date: 2026-11-28
Working tree cited: commit `4e4475f` (all `file:line` references are against
this state; they will drift).
Status: static code audit. It records defects and gaps verified against the
source in this repo. It makes **no claim of regulatory compliance, adequacy,
or production readiness**.

Supersession: this register supersedes the gap narrative that lived in
[docs/GAP-ANALYSIS.md](GAP-ANALYSIS.md) (2026-11-27 version). That file has
been rewritten in the same change into a refreshed comparison/entrypoint that
links here. Industry sourcing with provenance labels lives in the companion
research dossier `docs/research/2026-11-28-real-world-ledger-practices.md`
(written independently; this register does not depend on it). Specs and
implementation plans follow separately.

## Method and baseline

- Findings are static only: every citation below was verified by reading the
  current source in this repo. No runtime probe transcripts were supplied or
  executed for this audit.
- Fresh suite baseline (parent session, `bash docs/tl-test.sh`, svr1
  container): **65 passed, 1 StarletteDeprecationWarning, 8.55s**. This
  proves the suite runs green; it does **not** prove absence of the defects
  below — nearly all of them sit in behaviors the current tests do not
  exercise. The deprecation warning is environmental (Starlette), not a
  registered defect.
- "Defect" means: behavior contradicts a contract stated in this repo
  (README/DESIGN guarantees, promises in the old GAP-ANALYSIS, commit
  messages) or undermines a core invariant. "Partial" means: promised
  capability exists but is incomplete or diverges from the promised shape.
  "Optional" means: legitimate design choice or challenge boundary — listed
  for explicitness, not flagged as broken.

## Matrix

| ID | Tier | Priority | Summary | Primary citations |
|---|---|---|---|---|
| D1 | Defect | P0 | Cancelled journals break chain-head semantics: verifier skips them, head does not | `journals.py:104-109`, `journals.py:216-220` |
| D2 | Defect | P0 | Status-blind balances on live endpoints (pending + cancelled counted) | `queries.py:45-59`, `queries.py:62-73`, `queries.py:130-137` vs `queries.py:22-42` |
| D3 | Defect | P0 | Reversal accepts pending/cancelled originals and books posted compensating legs | `journals.py:174-198` |
| D4 | Defect | P1 | Reconciliation population and match guards: all-firm candidates, cross-client exact match, ambiguous first-match | `reconciliation.py:106-119`, `153-174` |
| D5 | Defect | P1 | Variance is signed external-minus-internal but direction-blind and currency-mixed | `reconciliation.py:208-211` |
| D6 | Defect | P1 | Identical statement regeneration hits unique hash → unhandled IntegrityError 500 | `statements.py:109-127`, `models.py:244-245`, `routers/client_statements.py:22-27` |
| D7 | Defect | P1 | Journal post/cancel transitions are unaudited | `routers/journals.py:36-75` |
| D8 | Defect | P1 | Immutability enforcement holes: 4 hash-relevant fields unguarded; artifact tables unprotected | `db.py:75-106` vs `journals.py:112-122`, `models.py:199-200`, `222-225` |
| D9 | Defect | P2 | Simulator run lock: stale-owner release without ownership; `logger` undefined on that path | `ops/simulator/app.py:32-49`, `42`, `255-256` |
| P1 | Partial | — | Pending lifecycle: transitions exist; promised posted/pending/available balance triple does not | old `GAP-ANALYSIS.md:79`, commit `8ca57b0`, `queries.py:102-114` |
| P2 | Partial | — | Reconciliation population undefined for internal transfers (receiver leg) | `transfers.py:64-71`, `reconciliation.py:127-132` |
| P3 | Partial | — | Statement running balance ordered by insertion id, not date | `statements.py:58-70` |
| O1 | Optional | — | No schema migrations or trigger refresh path | `db.py:38-41`, `44-106` |
| O2 | Optional | — | No backup/restore implementation in this repo | `ops/` tree (no backup artifacts) |
| O3 | Optional | — | Bitemporal queries, FX quote expiry, version locks: deferred design, not requirements | old `GAP-ANALYSIS.md:103-114` |

## Defects

### D1 — Cancelled journals break chain-head semantics (P0)

**Behavior.** `chain_head()` returns the last journal by id with **no status
filter** (`journals.py:104-109`). `verify_chain()` walks only journals with
`status IN ('posted','pending')` (`journals.py:216-220`). Cancelling does not
append a journal row; the cancel endpoint only flips `status` and commits
(`routers/journals.py:58-75`).

**Precise failure modes** (do not overstate: a cancel does not by itself
produce a reported break in every case):

- *Cancelled interior* (successors exist): the verifier skips the cancelled
  row, so the next walked journal's `prev_hash` (which points at the
  cancelled row's `entry_hash`, since it was linked against the all-status
  head at creation) no longer matches. The **immediate** surviving
  successor is flagged `prev_hash_mismatch` (`journals.py:234-235`); once
  that journal is walked, `prev` re-syncs to its `entry_hash`, so later
  successors pass. One failure is enough: `intact` is false — permanently,
  because chain rows are immutable and there is no repair path.
- *Cancelled tail alone*: no successors follow, the verifier walks up to the
  previous journal and reports `intact: true` with `chain_head` equal to that
  journal's hash — a **stale head** that is not the database's latest journal
  row. Nothing in the report distinguishes this state from a genuinely
  healthy chain.
- *Cancelled tail, then any later append*: `chain_head()` hands the cancelled
  row's hash to the new journal's `prev_hash` (`journals.py:142`, `154`), the
  cancelled row becomes interior, and the previously-silent state turns into
  the permanent break above on the next verification.

**Contract violated.** README guarantee: "`GET /v1/verification` walks the
chain, re-verifies every journal, and asserts the trial balance"
(`README.md:15`); DESIGN invariant 4 ("chained per firm in id order",
`docs/DESIGN.md:35-41`). A verification endpoint that reports a stale head
and cannot stay `intact` across a routine cancel does not meet it.

**Missing regression tests.** No test cancels a journal and then runs
`verify_chain` or inspects `chain_head` — `test_cancelling_a_pending_journal`
(`tests/test_gap_impl.py:229-240`) checks balance only. Needed: (a) tail
cancel → intact with stale head documented; (b) interior cancel → successor
mismatch flagged; (c) tail cancel then append → break surfaces.

**Fix direction (one line; specs follow separately).** Decide and implement
one head contract: verifier accounts for cancelled rows (linkage-only walk)
or head is defined over posted/pending and reported consistently — either
way, add the three tests above first.

### D2 — Status-blind balances on live endpoints (P0)

**Behavior.** `client_balance()` is the only status-aware aggregate:
posted-only by default, posted+pending with `include_pending=true`
(`queries.py:22-42`, filter at `36-37`; parameter at
`routers/clients.py:46-58`). Every other aggregate joins postings with no
journal-status filter at all:

- `account_balances()` — no journal join, all statuses (`queries.py:45-59`).
- `trial_balance()` — all statuses (`queries.py:62-73`); note the verifier's
  internal trial balance is posted-only (`journals.py:253-265`), so the two
  trial balances disagree whenever a pending or cancelled journal exists.
- `list_clients()` per-client balance and journal count — all statuses
  (`queries.py:130-140`), served by `GET /v1/clients`
  (`routers/clients.py:19-25`).

**Precision on exposure.** `account_balances()` and `trial_balance()` have no
router callers today (test-only imports, `tests/test_journals.py:12-13`) —
latent divergence. The live surface is `GET /v1/clients`, whose balances
count **cancelled and pending** journals while `GET /v1/clients/{ref}/balance`
defaults to posted-only.

**Failure scenario.** Client has a posted 100.00 deposit. Advisor creates a
pending 100.00 journal, then cancels it. `GET /v1/clients` reports the
cancelled journal's postings in `balance_cents` (and in `available_cents`,
which subtracts holds only — `queries.py:144`); `GET /v1/clients/{ref}/balance`
reports the correct posted balance. Two endpoints of the same firm disagree
about the same client with no flag.

**Contract violated.** The README trial-balance guarantee ("zero after any
workload, provable at any time", `README.md:16`) is NOT violated in result:
every journal is individually balanced (`posting_validate`, `db.py:60-70`),
so any whole-journal population — status-filtered or not — sums to zero.
The defect is population divergence: `trial_balance()` and the verifier's
internal trial (`journals.py:253-265`) measure different populations, so
the two computations can silently drift apart with no test noticing (a
latent consistency hole, not a visible non-zero today). The OBSERVABLE
status-blind defect is the directory/balance pair: `GET /v1/clients`
balances contradict `GET /v1/clients/{ref}/balance` and the pending
semantics promised in the old GAP-ANALYSIS
(`docs/GAP-ANALYSIS.md:59-61` of the 2026-11-27 version).

**Missing regression tests.** Directory-vs-balance equality after pending
create and after cancel; `trial_balance()` vs `verify_chain.trial_balances`
equivalence.

**Fix direction.** Route the shared aggregates through the same status
filter as `client_balance()` (or add explicit status parameters and document
the default per endpoint); add the two equivalence tests.

### D3 — Reversal accepts pending and cancelled originals (P0)

**Behavior.** `reverse_journal()` guards only the type: a `reversal` journal
cannot itself be reversed (`journals.py:182-183`). The original's **status is
never checked** (`journals.py:174-181`). The reversal swaps the original's
legs and inserts with the default status `posted` (`journals.py:138`,
`192-198`), dedupe key `rv:{firm}:{id}` (`journals.py:196-197`).

**Failure scenario (pending original).** Create a pending deposit (no
balance effect). Reverse it → a posted reversal immediately moves balances
for a movement that never posted. Posting the original is not blocked
afterwards (`routers/journals.py:36-55` has no "already reversed" guard), so
the window between reversal and posting shows phantom movement; if the
original is never posted, the ledger permanently carries a posted reversal
against a pending non-movement. Cancelled original: same mechanics — a
posted compensating journal is booked against a journal that never affected
balances.

**Contract violated.** The documented model — "reversal: the original
journal's legs, direction-swapped" (`README.md:51`, `docs/DESIGN.md:25`) —
implies compensating a posted movement. The team clearly anticipated
status-edge cases for reversals (hold-linked caveat, `README.md:89-90`);
journal status received no such caveat.

**Missing regression tests.** `reverse(pending)` and `reverse(cancelled)`
currently succeed — nothing asserts they should not
(`tests/test_journals.py:136-141` covers only reversal-of-reversal). Also
missing: post(original-with-existing-reversal) guard behavior, whichever
contract is chosen.

**Fix direction.** Restrict reversal to posted originals (and decide whether
posting an original that already has a reversal is blocked); add the
rejection tests first.

### D4 — Reconciliation population and match guards (P1)

**Behavior.** `reconcile()` derives the period from the statement lines'
min/max `occurred_on` (`reconciliation.py:106-111`) and fetches **all posted
journals of the firm** in that range — no client or type filter
(`reconciliation.py:113-119`). Statement lines can only be
deposit/withdrawal/fee/transfer (`reconciliation.py:47-50`), while the
candidate pool includes every firm journal type: `fx_sell`, `fx_buy`,
`reversal`, other clients' movements. Match guards:

- Exact match (`reconciliation.py:153-162`): `external_id` + amount +
  currency. **No `client_ref` or `type` guard.** `external_id` is optional
  free text up to 64 chars (`validation.py:160-161`) with no uniqueness
  constraint on journals (`models.py:79`), so two journals for different
  clients can share an external id; the first candidate in id order absorbs
  the match.
- Fuzzy match (`reconciliation.py:164-174`): natural key
  `(client_ref, type, currency, occurred_on)` (`reconciliation.py:127-132`),
  then the first un-matched candidate with a matching amount wins
  (`169-174`) — silent first-match when two journals share key and amount.
- `journal_amounts` takes an unordered `.first()` posting per journal
  (`reconciliation.py:134-143`); benign today only because every journal
  type currently has equal-magnitude leg pairs — an accident of the leg
  templates, not a guarantee.

**Failure scenario.** Import client X's week statement. The firm-wide pool
for that week includes client Y's deposits and two fx journals. Result: X's
run reports Y's journals as `unmatched_internal` and the fx journals as
noise (`196-206`); conversely, if a journal of Y's shares X's line's
`external_id`, amount, and currency, it matches X's line and masks X's
actually-missing journal as `matched`.

**Contract violated.** The module's own strategy docstring ("match internal
journals against imported custodian statement lines", `reconciliation.py:1-11`)
is only meaningful once the population is defined; it is not. See P2 for the
transfer-specific population question.

**Missing regression tests.** Cross-client `external_id` collision;
duplicate natural-key journals (first-match behavior made explicit);
fx/reversal journals excluded from (or classified in) the population;
per-client population scoping.

**Fix direction.** Define the population (per-client vs custody statement —
a design decision, see P2), add client/type guards to exact match, and make
duplicate-candidate handling explicit (flag ambiguous rather than
first-match).

### D5 — Variance: signed, but direction-blind and currency-mixed (P1)

**Behavior.** `variance = sum(unmatched external amounts) − sum(unmatched
internal amounts)` as one integer (`reconciliation.py:208-211`). The
subtraction is real (it is **not** an unsigned sum), but both sides are
unsigned magnitudes: statement line amounts are validated positive
(`reconciliation.py:54-57`) and posting amounts are `amount > 0`
(`models.py:102`), with no deposit/withdrawal direction distinction; and all
currencies are pooled into the single `variance_minor`.

**Failure scenario.** A missing 100 USD deposit (internal) and a missing 100
EUR withdrawal (external) in the same run produce `variance_minor = 0`
despite two real breaks in two currencies in opposite directions. Direction-
and currency-aware variance would localize both; a zero here reads as
"clean" in the run record and its audit event (`reconciliation.py:225-232`).

**Missing regression tests.** Per-currency variance; direction-aware
variance; a two-break-cancels case asserted as non-zero under the corrected
semantics.

**Fix direction.** Split variance by currency and by movement direction
(statement line `type` vs journal `type`), keep `variance_minor` only as a
compatibility aggregate if needed.

### D6 — Identical statement regeneration → unhandled IntegrityError (P1)

**Behavior.** The statement hash is `sha256` over the full content including
the chain head at generation time (`statements.py:109-116`) and is stored in
a `unique=True` column (`models.py:244-245`). `generate_statement()` has no
dedupe or conflict path (`statements.py:118-127`); the router commits with no
IntegrityError handler (`routers/client_statements.py:22-27`), and the app
installs handlers only for `ApiError` and `RequestValidationError`
(`errors.py:40-55`).

**Failure scenario.** Generate a statement for (client, period); write no
journals; generate the same period again → identical content → identical
hash → `IntegrityError` on the unique constraint at commit → default 500.
The duplicate is hash-dependent, not period-dependent: any intervening
journal write (anywhere in the firm) changes the chain head
(`statements.py:102-107`), so a regenerated period then produces a second
document for the same period with a different hash — two documents, one
period, no cross-reference between them.

**Contract violated.** Statements are promoted as immutable sealed documents
(`statements.py:1-5`, `models.py:222-225`; old `GAP-ANALYSIS.md` GAP 3). A
sealed-artifact contract needs defined behavior for regeneration; today it
is either a 500 or an untracked near-duplicate.

**Missing regression tests.** Double generation with no intervening writes →
assert 409-style conflict or idempotent return (contract decision required);
regeneration after an unrelated write → assert the two documents are linked
or versioned (contract decision required).

**Fix direction.** Catch the constraint violation and return a defined
conflict (or return the existing document); decide the multi-document-per-
period story. Specs follow separately.

### D7 — post/cancel transitions are unaudited (P1)

**Behavior.** `post_journal_endpoint` and `cancel_journal_endpoint` mutate
`journal.status` (and `posted_at`) and commit with no `record()` call
(`routers/journals.py:36-55`, `58-75`). Every other mutation path audits:
journal create (`service.py:79-81`), reverse (`journals.py:203-205`),
transfer (`routers/transfers.py:81-84`), fx (`routers/fx.py:98-103`), holds
create/capture/cancel (`routers/holds.py:51-77`), row import
(`service.py:125-129`), statement import (`reconciliation.py:82-83`),
reconciliation run (`reconciliation.py:225-232`), statement generate
(`statements.py:128-132`). The audit writer exists precisely to be called in
the mutation's transaction (`audit.py:11-16`).

**Contract violated.** README: "append-only audit trail written in the same
transaction as every mutation" (`README.md:18`). Journal post/cancel are
mutations.

**Test evidence.** `test_every_mutation_is_audited`
(`tests/test_audit.py:4-18`) asserts the action sequence
`hold.capture, hold.create, transfer, journal.reverse, journal.create,
import` — lifecycle transitions are absent from the test as well as the code.

**Missing regression tests.** Extend the audit test with a pending journal
posted and another cancelled; assert `journal.post` / `journal.cancel`
events in order.

**Fix direction.** Two `record()` calls in the same transactions; extend the
audit test first (it will fail RED today).

### D8 — Immutability enforcement holes (P1)

**Fields.** The `journal_content_immutable` trigger guards: `entry_hash`,
`prev_hash`, `expected_legs`, `dedupe_hash`, `type`, `currency`,
`occurred_on`, `client_ref`, `reversal_of`, `hold_id`, `fx_pair`, `fx_rate`
(`db.py:75-91`). But `memo`, `source`, `external_id`, and `idempotency_key`
are all hash-relevant — they are inputs to `_canonical()`
(`journals.py:112-122`) — and are **not guarded**: a plain `UPDATE` succeeds
silently. The tamper surfaces only as `hash_mismatch` if someone runs
verification (`journals.py:242-243`); the database does not block it, unlike
the guarded fields. (The trigger's NULL-safe `IS NOT` comparisons for the
nullable fields are correct as written — `db.py:86-89`.)

**Artifacts.** No-update/no-delete triggers exist only for `journal`,
`posting`, `audit_log` (`db.py:92-106`). The `statement`,
`statement_line`, `reconciliation_run`, and `client_statement` tables have
no protection, while their model docstrings claim immutability: "An
immutable record of one reconciliation run" (`models.py:198-200`) and
"sealed with a content hash" (`models.py:222-225`). That discipline lives
only in application code, which never mutates them today.

**Failure scenario.** A direct-DB actor (or a future code path with a
session) runs `UPDATE journal SET external_id = ... WHERE id = N` — no abort,
chain integrity silently degraded until the next verification walk. Or
`UPDATE statement_line SET matched_journal_id = ...` / `DELETE FROM
reconciliation_run` — no abort, and the "immutable run" record is editable.

**Contract violated.** README: "UPDATE/DELETE are physically blocked by
triggers" (`README.md:15`) — true only for three tables and only for the
guarded subset of journal fields; DESIGN invariant 3 similarly
(`docs/DESIGN.md:33-34`).

**Missing regression tests.** Trigger-level mutation attempts for
`memo`/`source`/`external_id`/`idempotency_key` (assert abort); update/delete
attempts against the four artifact tables (assert abort). The existing
append-only test (`tests/test_db.py:119`) covers only the currently-guarded
fields and tables.

**Fix direction.** Extend the trigger's field list and add the artifact-table
triggers; add the negative tests first.

### D9 — Simulator run lock: stale-owner release without ownership (P2)

**Behavior.** `_acquire_run_lock()` force-releases the run lock when
`locked()` and older than 30s (`ops/simulator/app.py:37-45`) — with no
ownership token, so it can release a lock held by a live-but-stuck generator.
The original holder's `finally: _run_lock.release()`
(`ops/simulator/app.py:255-256`) runs unconditionally, so when the stuck
generator later unwinds it releases the lock now owned by the successor,
freeing the gate mid-run for a third caller. Additionally, the stale-release
path calls `logger.warning(...)` (`ops/simulator/app.py:42`) but `logger` is
never defined in the file (it is the only occurrence) → the first stale
release raises `NameError` and `/api/run` returns 500 instead of starting the
flow.

**Context.** Commit `10cbbe6` claims "stale SSE generators can no longer
deadlock the simulator"; the mechanism works for the deadlock case but
introduces the release-ownership and NameError defects above. Ops surface
only — no ledger correctness impact.

**Missing regression tests.** The simulator has no tests at all. Extract the
lock helper and unit-test stale takeover and owner-release ordering with an
injected clock; define `logger`.

**Fix direction.** Ownership token (generation counter) checked before both
releases; define the logger. Specs follow separately.

## Partials

### P1 — Pending lifecycle: transitions exist, promised balance triple does not

Implemented: `status` on journals with `pending` accepted at creation
(`service.py:59-61`), `POST /v1/journals/{id}/post`
(`routers/journals.py:36-55`), `POST /v1/journals/{id}/cancel`
(`routers/journals.py:58-75`), posted-default / opt-in-pending balances
(`queries.py:22-42`, `routers/clients.py:46-58`).

Promised: "Balance endpoint returns three numbers: posted, pending,
available" (2026-11-27 `docs/GAP-ANALYSIS.md:79`) and "(3 balance types)" in
the landing commit message (`8ca57b0`).

Delivered shape: a hold-only `balance/held/available` triple
(`queries.py:102-114`) where `available = balance − active_holds`
(`queries.py:112-113`, held at `92-99`); with `include_pending=true` the
balance itself becomes posted+pending (both directions symmetric) and
available follows it.

Divergence to settle (design decision, no compliance claim): the old
GAP-ANALYSIS line 61 stated Modern Treasury's available as
"posted + incoming pending − outgoing pending" — that formula is wrong; per
the sourced research dossier, MT's available **excludes pending incoming**
(posted minus outgoing pending). The ledger's `include_pending` view counts pending
incoming. Which convention the ledger should adopt is open; the distinction must be
explicit in the spec, not absorbed silently.

### P2 — Reconciliation population undefined for internal transfers

A transfer is one journal with `client_ref = from_ref`; the receiver appears
only as the credit leg (`routers/transfers.py:64-71`, leg builder
`journals.py:49-55`), and transfers set no `external_id`. An internal
client-to-client transfer produces no external custody movement. Statement
lines carry a single `client_ref` (`models.py:187`), and the natural-key
index is keyed on the journal's `client_ref` (`reconciliation.py:127-132`),
so:

- In a *per-client statement* population, the receiver's transfer line can
  never match (no journal carries the receiver as `client_ref`).
- In a *custody statement* population, internal transfers should not appear
  at all.

The code defines neither population and does not require both legs matched —
correctly so: requiring both universally would be wrong for the custody
population. The register's position: the population is an **undefined
contract**, not a missing universal rule, and must be pinned down in the
reconciliation spec (D4's fix).

### P3 — Statement running balance ordered by insertion id, not date

In-period journals are ordered by `Journal.id` (`statements.py:58-70`),
while `occurred_on` may be any non-future date (`validation.py:151-158`).
Opening and closing balances are date-correct (as-of queries via
`client_balance`, `statements.py:51-55`), but with backdated entries inside
the period the per-line `running_balance` sequence is non-chronological —
opening and closing still reconcile; the line-by-line narrative does not
follow date order.

## Optional (recorded, not flagged)

- **O1 — No migrations / trigger refresh.** Schema setup is `create_all` +
  `CREATE TRIGGER IF NOT EXISTS` (`db.py:38-41`, `44-106`); the repo contains
  no migration tooling (no alembic config, no migrations directory).
  Existing databases get new tables but no ALTERs, and trigger text never
  refreshes once created. Fresh deployments are fine; upgrades are undefined.
- **O2 — Backups not implemented in repo.** Nothing under `ops/` implements
  backup or restore; README's ops section covers monitoring only
  (`README.md:92-98`). This records absence in-repo only — it is not
  evidence about arrangements outside the repo.
- **O3 — Deferred design, not requirements.** Bitemporal queries (old
  GAP 4, 2026-11-27 `docs/GAP-ANALYSIS.md:103-114`), FX quote expiry, and
  version/optimistic locks are not universal ledger requirements and stay
  optional. Related challenge boundary: negative client balances are
  **allowed** by the original challenge — holds guard reservations only
  (`holds.py:32-39`) and `create_movement` performs no balance check
  (`service.py:51-82`). Recorded so reviewers do not flag overdrawn
  withdrawals as a defect.

## Recommended phased order

Specs and implementation plans follow separately; this is sequencing only.
Within each phase, write the listed failing regression tests first.

1. **Phase 1 — core-guarantee correctness (D1, D2, D7).** D7 is the
   smallest (two audit calls + RED test); D2 is a filter alignment + two
   equivalence tests; D1 requires a head-contract decision, then the three
   cancel/verification tests.
2. **Phase 2 — write-path guards (D3, D6, P3).** Reversal status guard with
   contract decision; statement regeneration conflict semantics; statement
   date ordering (mechanical).
3. **Phase 3 — reconciliation semantics (D4, D5, P2).** Population
   definition first (per-client vs custody; transfer treatment), then match
   guards, ambiguous-candidate handling, direction/currency-aware variance.
   The old GAP 1 "custody:pending clearing account" item
   (2026-11-27 `docs/GAP-ANALYSIS.md:47`; only `custody:default` exists,
   `config.py:21`) belongs in this phase's design, not before it.
4. **Phase 4 — durability and ops (D8, D9, O1, O2).** Trigger field
   coverage + artifact-table triggers; migration/refresh path decision;
   simulator lock ownership; backup story.
5. **Optional lane (O3).** Bitemporal, quote expiry, version locks — only if
   the challenge scope expands.

Old-GAP continuity: GAP 1 (reconciliation) → Phase 3; GAP 2 (pending
lifecycle) → Phase 1 (transitions/audit) + P1 decision; GAP 3 (statements) →
Phase 2; GAP 4 (bitemporal) → optional lane. The refreshed mapping lives in
[docs/GAP-ANALYSIS.md](GAP-ANALYSIS.md).
