# Real-World Ledger Practices vs Tenant Ledger - Research Dossier

Date: 2026-11-28
Working tree cited: commit `4e4475f` (all `file:line` references below are
against this state; they will drift).
Status: research dossier. It documents source-backed industry patterns and
compares them with the ledger's contracts. It makes **no claim of compliance,
regulatory adequacy, or production readiness**, and it is not a code
review — behavioral verdicts belong to the separate code audit.

Provenance labels used throughout:

- **[SRC]** — a pattern verified against a fetched, official source
  (URL + access date in section 2). Statements about how vendors behave
  come only from these fetched documents.
- **[REPO]** - a contract that exists in this repository, cited by
  `file:line`. What the ledger *does* is separate from what it *should* do.
- **[OURS]** - a ledger design choice with no verified external analogue in
  this dossier's sources; presented as our contract, not industry
  consensus.
- **[REQ]** — a testable requirement derived from the comparison. All
  requirements are collected in section 8.

---

## 1. Scope and method

This dossier answers: *what do real money-movement ledgers actually do for
the concerns the tenant-ledger challenge raises, and where do the ledger's
contracts match, differ, or leave the contract unspecified?*

Verified primary sources (all fetched 2026-11-28, full text read):

1. Modern Treasury — Ledger Balances object reference
   (`docs.moderntreasury.com/platform/reference/ledger-balances-object`)
2. Modern Treasury — Transaction Status and Balances guide
   (`docs.moderntreasury.com/ledgers/docs/transaction-status-and-balances`)
3. Modern Treasury — Design a Ledger for Concurrency guide
   (`docs.moderntreasury.com/ledgers/docs/handle-concurrency`)
4. Modern Treasury — Verify Prior Ledger States guide
   (`docs.moderntreasury.com/ledgers/docs/verify-prior-ledger-states`)
5. Square engineering blog — "Books, an immutable double-entry accounting
   database service" (2019-10-16, developer.squareup.com/blog)
6. Stripe engineering blog — "Ledger: Stripe's system for tracking and
   validating money movement" (2024-02-16, stripe.dev/blog)
7. Stripe API docs — Idempotent requests
   (`docs.stripe.com/api/idempotent_requests`)
8. Stripe docs — Supported currencies
   (`docs.stripe.com/currencies`)
9. Formance docs v3.2 — Reconciliation Control Templates
   (`docs.formance.com/v3.2/modules/reconciliation/controls`)
10. SQLite official docs — Write-Ahead Logging (`sqlite.org/wal.html`)
    and Backup API (`sqlite.org/backup.html`)

The frozen original challenge (v1 repo `docs/tenant-ledger-challenge.html`,
doc id THEVKETEHWTC-632711232-3612) was read from the local working tree
on 2026-11-28 and is summarized in section 4. It defines the Class A
baseline - the problem space the ledger must serve - independent of any vendor.

Out of scope: regulatory research (explicitly excluded by the request),
PSP/rail integration design beyond naming it as Class C, and any
performance benchmarking.

## 2. Terminology

- **Tenant** means the advisory **firm** — a tenant of the shared ledger
  platform (Acme Advisory in the challenge is one such firm). It
  never means a rental/lease tenant. Every ledger table and query is scoped
  by `firm_id`.
- **Client** means the firm's end customer, identified only by an opaque
  reference string (`client:<ref>` accounts); names are never stored.
- **Journal / transaction / entry** - the ledger says *journal* (balanced set of
  legs); Modern Treasury says *Ledger Transaction* + *Ledger Entries*;
  Square says *journal entry* + *book entries*; Stripe says *event*
  moving balances between *accounts*. The concepts map; names differ.

## 3. Source inventory

| # | Source | Type | Access date | Key claims used |
|---|---|---|---|---|
| 1 | MT Ledger Balances object | product API reference | 2026-11-28 | Definitions and formulas of `pending_balance`, `posted_balance`, `available_balance`; `available` credits = posted credits only (pending inflows excluded), debits include pending debits; `currency_exponent` on every balance |
| 2 | MT Transaction Status and Balances | product guide | 2026-11-28 | Statuses `pending` (mutable) / `posted` / `archived` (immutable); posted undone only via a second reversing transaction; metadata always editable |
| 3 | MT Handle Concurrency | product guide | 2026-11-28 | Synchronous vs asynchronous entries; synchronous guaranteed by balance/`lock_version` conditions; hot-account doctrine (async-only, applied within 60s) |
| 4 | MT Verify Prior Ledger States | product guide | 2026-11-28 | Versions from 0 capture every pending-state mutation incl. entry history; old entries discarded with `discarded_at`; `lock_version` increments even for backdated entries; `balances[effective_at]` = sum of currently recorded entries with `effective_at <= X` |
| 5 | Square Books | engineering blog | 2026-11-28 | Books/journal entries/book entries; immutability, corrections as new entries; multitenancy via "shelf" with tenant-namespaced secondary indices `(shelf_id, owner, book_id)`; relaxed debit/credit-normal sign convention (debits positive, credits negative) |
| 6 | Stripe Ledger | engineering blog | 2026-11-28 | Immutable log; balances reconstructed from events; clearing ("find clearing accounts with nonzero balance"), timeliness, completeness DQ metrics; revert-and-reprocess data repair with two-phase review |
| 7 | Stripe Idempotent requests | product API reference | 2026-11-28 | Client-generated keys (V4 UUID suggested, <= 255 chars); first response saved and replayed incl. 500s; parameter mismatch with same key errors; keys prunable after >= 24h; POST only |
| 8 | Stripe Supported currencies | product reference | 2026-11-28 | Amounts in minor units; zero-decimal currency list; special cases (ISK two-decimal representation, HUF/TWD payout multiples of 100, UGX rounding credited to customer balance) |
| 9 | Formance Control Templates | product reference (v3.2) | 2026-11-28 | Four control templates (`ledger_vs_pool_drift`, `ledger_invariant`, `account_threshold`, `source_parity`); signed terms; per-asset outcomes; explicit populations via queries; tolerance semantics; per-source point-in-time; pre-enable checklist incl. sign verification against a known-good balance |
| 10 | SQLite WAL + Backup API | official engine docs | 2026-11-28 | Readers don't block writers, one writer at a time; WAL/-shm are part of persistent state and must not be separated from the DB file; checkpoint starvation under continuous readers; online backup = bit-wise identical snapshot; `VACUUM INTO` alternative |

Limitations of this inventory are in section 9.

## 4. The frozen challenge baseline (Class A reference)

The frozen challenge (`tenant-ledger-v1-archive` v1 repo,
`docs/tenant-ledger-challenge.html`, read 2026-11-28) fixes the problem
space. Its load-bearing requirements:

- One of several advisory firms shares the platform; each firm records
  deposits, withdrawals, fees, transfers for hundreds of its own clients;
  clients are opaque references only; **one firm must never see another
  firm's data**.
- Bulk rows arrive from custodians/spreadsheets, re-sent after failure,
  with bad rows (negative amounts, unknown currencies, future dates,
  missing fields); the current process is all-or-nothing and must not
  stay that way (partial acceptance).
- The same transaction is sometimes recorded twice, unnoticed.
- Advisors must answer "what was this client's balance last quarter-end?"
- Compliance asks "who changed what, and when?"
- Wrong entries must be corrected, but history cannot be rewritten or
  deleted.
- Analysts need monthly summaries (inflows, outflows, fees, net change).
- Support staff must look up a client without seeing more than they need.
- Evaluation weights: correctness where money and bad data cause trouble
  (25), tenant isolation and concurrency safety (20), judgment (20),
  tests (15), design/data model/audit/history handling (15).

Everything in Class A traces to these lines. Everything in Classes B and
C goes beyond the challenge text and is justified (or not) by the
[OURS]/[SRC] comparison in section 5.

## 5. Topic dossiers

### 5.1 Balanced atomic journals

**[SRC] Square Books** built its consistency guarantee directly on
double-entry: "all transactions (which we call 'journal entries') must
balance to 0, so each cent lost is matched with a cent gained"; books
change balance only by participating in a transaction, and the schema is
three tables (books, journal_entries, book_entries). A book may appear
multiple times in the same journal entry. **[SRC] Stripe Ledger** grounds
its correctness claim in the same primitive: "double-entry bookkeeping, a
standard method for guaranteeing that all money in a system is fully
accounted for by balancing credits and debits... a mathematical proof of
correctness". **[SRC] Modern Treasury** models the same shape as
transactions containing entries, with balances defined as sums over entry
directions (source 1).

**[REPO]** The ledger's journals are balanced sets of 2+ legs with positive amounts
and direction-only sign (`posting.amount > 0` check, `tenant_ledger/models.py:102`;
`expected_legs >= 2`, `tenant_ledger/models.py:62`), enforced by a database trigger
that aborts when the final leg lands unbalanced or the leg count exceeds
expectations (`tenant_ledger/db.py:50-71`). Journals are built fully in memory and
inserted born-sealed into a per-firm hash chain (`tenant_ledger/journals.py:1-8`,
`tenant_ledger/journals.py:129-171`). Legs are append-only at the database level
(`posting_no_update`, `tenant_ledger/db.py:99-102`; DELETE blocked, `tenant_ledger/db.py:92-98`).
The per-firm trial balance is re-provable on demand (`verify_chain`,
`tenant_ledger/journals.py:253-265`), and the randomized workload test asserts the
accounting identity `custody = clients + income + equity` per currency
(`docs/ARCHITECTURE.md:277-279`).

**[OURS]** The ledger additionally forbids the same account appearing twice in
one journal (`UniqueConstraint("journal_id", "account_id")`,
`tenant_ledger/models.py:105`) — Square explicitly allows a book to appear multiple
times in one entry. For the ledger's movement templates the constraint is
harmless (each account appears once per journal; cross-currency work is
split into linked journal pairs, section 5.8), but it is a real contract
restriction worth stating: **[REQ R1]** — document that a journal never
touches one account twice, and add a test asserting the trigger rejects
any attempt to insert a second posting for the same (journal, account).

**[REPO caveat, already documented]** the hash chain deters tampering but
not an attacker with full database access who can recompute the chain;
external anchoring of the head hash is noted as the next step
(`docs/DESIGN.md:39-41`). This matches the honest posture of the sources:
**[SRC]** Stripe's blog claims explainability and auditability, not
defense against a fully compromised store.

### 5.2 Tenant namespacing

**[SRC] Square Books** models a tenant as a "shelf" and, because tenant
data must never clobber other tenants, namespaces **all secondary indices
that can be influenced by user data** by the shelf: the books-by-owner
index is the tuple `(shelf_id, owner, book_id)`. The principle: tenant
identity belongs inside every lookup path and every uniqueness boundary,
not just inside row visibility filters.

**[REPO]** Every table carries `firm_id` (e.g. `tenant_ledger/models.py:73`,
`tenant_ledger/models.py:128`, `tenant_ledger/models.py:184`), and the uniqueness boundaries that
could collide across tenants are firm-scoped: account codes are unique
per `(firm_id, code, currency)` (`tenant_ledger/models.py:35-36`), dedupe hashes per
`(firm_id, dedupe_hash)` (`tenant_ledger/models.py:53-54`), and the statement-line
external-id index is `(firm_id, external_id)` (`tenant_ledger/models.py:179`). The API
enforces a 404-isolation policy for cross-tenant reads (auth component,
`docs/ARCHITECTURE.md:93`), and the ops stack runs synthetic traffic in
its own tenants to continuously re-prove isolation
(`ops/README.md:77-81`). Reconciliation fetches candidate journals with
an explicit `firm_id` match (`tenant_ledger/reconciliation.py:93-97`, `113-119`).

This is the Square pattern expressed in a single-database schema.
**[REQ R2]** — test cross-tenant collisions directly: the same client
ref, the same external_id, and the same dedupe basis used by two firms
must both succeed, never 409-across or leak; and a support/advisor key
from firm A requesting firm B's client/statement/reconciliation-run
paths must get 404. **[REQ R3]** — test that reconciliation of a
statement only ever matches journals of the statement's own firm (import
a second firm with identical movements; run must be unchanged).

### 5.3 Duplicates and idempotency: two different contracts

**[SRC] Stripe** separates *request retries* from *movement identity*: a
client-generated `Idempotency-Key` (V4 UUID suggested, up to 255
characters, "avoid using sensitive data") makes a POST retry-safe; the
server saves the status code and body of the first request under that key
and replays them — **including 500 responses** — and errors when the same
key arrives with different parameters, to prevent accidental misuse. Keys
are prunable after ~24 hours, after which reuse generates a new request.
This is a replay contract: same key + same payload = cached response;
same key + different payload = explicit error.

**[REPO]** The ledger implements *movement identity*, not response replay. The
dedupe basis is the sha256 of either `ik:{firm_id}:{idempotency_key}`
when a caller-supplied `idempotency_key` is present, or the natural
identity `{firm_id}|{client_ref}|{jtype}|{amount}|{currency}|
{occurred_on}|{external_id}` when not (`tenant_ledger/validation.py:86-94`); the
`UNIQUE(firm_id, dedupe_hash)` constraint is the arbiter
(`tenant_ledger/models.py:53-54`), a duplicate surfaces as 409 with the existing
journal id for single writes (`tenant_ledger/service.py:71-78`) or as a per-row
`duplicate` result inside imports (`tenant_ledger/service.py:110-118`), with a
batch-internal `seen` set short-circuiting same-file duplicates
(`tenant_ledger/service.py:97-100`). This directly serves the challenge's duplicate
problem: "the same transaction is sometimes recorded twice" (frozen
challenge) — natural-identity dedupe catches the re-sent-file case even
when the sender supplies no key.

The two contracts differ in observable ways, and each difference is a
contract decision to make explicit rather than an error:

- **[SRC]** Stripe replays the saved response; **[REPO]** the ledger returns 409 +
  existing id. Callers must handle 409-as-success. **[REQ R4]** — assert
  a retried identical journal POST returns 409 with a `journal_id` that
  equals the first call's journal id, and that an import re-send accepts
  0 and marks all rows duplicate with the original journal ids.
- **[SRC]** Stripe errors on same-key/different-payload; **[REPO]** the ledger's
  `ik:` basis ignores payload entirely, so the same key with a different
  amount is also "just a duplicate". **[REQ R5]** — decide and test the
  contract for idempotency-key reuse with a different payload (current
  behavior: 409 duplicate via `tenant_ledger/validation.py:89-90`; document whether
  that is intended, or add a payload comparison like Stripe's).
- **[SRC]** Stripe prunes keys after ~24h and documents what happens on
  reuse after pruning; **[REPO]** keys are permanent constraints - no TTL.
  That is acceptable at the ledger's scale and is *not* a defect; the requirement
  is only to state it. **[REQ R6]** — document that dedupe keys never
  expire (so a re-sent file is caught years later), and note the cost:
  the dedupe space grows monotonically.
- **[OURS]** natural-identity dedupe collapses two *legitimately
  distinct* identical movements (same client, type, amount, currency,
  date, no external_id/`idempotency_key`) into one journal. The
  differentiators exist (`external_id` and `idempotency_key` are both in
  the basis, `tenant_ledger/validation.py:92-93`). **[REQ R7]** — test that two
  same-day same-amount deposits with distinct `external_id`s both book,
  and that the README/DESIGN states "identical unsigned movements
  dedupe by design".

### 5.4 Posted immutability and lifecycle history

**[SRC] Modern Treasury** makes the status lifecycle explicit: a Ledger
Transaction starts `pending` and is **mutable** (PATCH), transitions to
`posted` (immutable) or `archived` (cancelled); a completed transaction
"cannot be retroactively altered"; undoing a posted transaction requires
a second, reversing transaction; metadata stays editable forever
(source 2). Because pending-state mutations are legitimate, immutability
is preserved by **versions**: every modification of a pending transaction
generates a new version (numbered from 0) that captures the top-level
attributes *and* the historical entry values; superseded entries are
discarded rows with `discarded_at`, retrievable with `show_deleted=true`
(source 4). **[SRC] Square** reaches the same audit property from the
other direction: no update statements exist at all, so "if you make a
mistake what you want to do instead of updating is to write a new entry
that corrects the previous one... there will always be a trace of what
happened". **[SRC] Stripe** repairs data with revert-and-reprocess
migrations run through a two-phase review with out-of-band impact
reports — an operations discipline around an immutable log (source 6).

**[REPO]** The ledger's lifecycle is `pending | posted | cancelled` (check
constraint, `tenant_ledger/models.py:63-65`); create accepts `status=pending`
(`tenant_ledger/service.py:59-61`), `POST /v1/journals/{id}/post` seals a pending
journal (sets `posted_at`, `tenant_ledger/routers/journals.py:36-55`), and cancel is
pending-only (`tenant_ledger/routers/journals.py:58-75`). Sealed content is protected
twice: the hash canonical (`tenant_ledger/journals.py:112-126`) and the
`journal_content_immutable` UPDATE trigger (`tenant_ledger/db.py:75-91`). Posted
journals are undone by reversal journals only, one per original
(`rv:`-based dedupe, `tenant_ledger/journals.py:196-197`; reversal-of-reversal
rejected, `tenant_ledger/journals.py:182-183`) — matching Modern Treasury's rule that
posted money is undone by a second transaction, and Square's
corrections-are-new-entries rule.

Three contract-level observations from reading (behavioral verdicts
deferred to the code audit):

- **The two immutability definitions disagree on the protected field
  set.** The hash canonical covers `memo`, `source`, `external_id`
  (`tenant_ledger/journals.py:112-122`) but the UPDATE trigger does not block changing
  them (`tenant_ledger/db.py:78-89` omits memo/source/external_id). A covered field
  that the trigger permits changing would break its own journal's hash
  at verification instead of being rejected at write time. **[REQ R8]** —
  the hash-covered field set and the trigger-blocked field set must be
  identical (including memo/source/external_id), proven by a test that
  attempts to UPDATE each covered field and expects a trigger abort.
- **"The chain" and "the verification walk" have different
  populations.** Every journal is chained to the then-current head at
  creation, including pending and later-cancelled ones
  (`tenant_ledger/journals.py:142`), but `verify_chain` walks only
  `status IN ('posted','pending')` (`tenant_ledger/journals.py:216-220`). A cancelled
  journal in the middle of a chain makes the next journal's stored
  `prev_hash` point to a journal the walk skips — the walk reports
  `prev_hash_mismatch` for an intact chain. **[REQ R9]** — decide the
  chain definition (walk *all* chained journals and report cancelled
  links separately, or exclude cancelled from linkage at creation) and
  test the exact scenario: post A, create pending B, cancel B, post C,
  verify — verification must report intact.
- **Lifecycle transitions are not audited.** Every other mutation
  records an audit event in the same transaction (create, import,
  reverse, transfer, fx, hold.create/capture/cancel, statement.import,
  statement.generate, reconciliation.run — see the audit call sites in
  `tenant_ledger/service.py:79`, `tenant_ledger/service.py:125`, `tenant_ledger/journals.py:203`,
  `tenant_ledger/routers/holds.py:51,63,74`, `tenant_ledger/routers/fx.py:98`,
  `tenant_ledger/routers/transfers.py:81`, `tenant_ledger/reconciliation.py:82,225`,
  `tenant_ledger/statements.py:128`), but post and cancel do not
  (`tenant_ledger/routers/journals.py:36-75` contains no audit call). The frozen
  challenge asks "who changed what, and when?" — a status flip is a
  "what" that changed. **[REQ R10]** — post and cancel must write audit
  events with the acting key label, and `GET /v1/audit` must show them.

**[REPO]** Unlike Modern Treasury, the ledger's pending journals are *not*
editable — there is no PATCH path, and content is sealed at creation
regardless of status. The ledger's `pending` is a deferred-posting flag, not a
draft state. That is a simpler contract than MT's and loses nothing the
challenge asks for; it should be stated. **[REQ R11]** — document
"pending journals are immutable drafts that post or cancel; corrections
to a *posted* journal go through reversal", and test that no endpoint
can modify a pending journal's content.

### 5.5 Posted / pending / available semantics

**[SRC] Modern Treasury** defines three balances precisely (source 1):

- `pending_balance` = sum of pending **and** posted entries;
- `posted_balance` = sum of posted entries only;
- `available_balance` = posted entries minus **pending outbound**
  entries — in formula form, available credits = posted credits
  (pending inflows are **excluded**), available debits = pending debits
  (pending outflows are **included**). Direction is resolved by the
  account's normality. The parent balance-object page confirms pending
  inflows do not reduce (or increase) availability.

In-flight money is therefore *ledger data*: a pending entry occupies the
account and reshapes availability by direction.

**[REPO]** The ledger splits the same economic reality across two mechanisms:

- *Pending journals*: ledger rows that exist but do not affect the
  default posted balance (`tenant_ledger/queries.py:22-42`, posted-only by default;
  `include_pending=True` yields MT-style `pending_balance`).
- *Holds*: operational, mutable reservations — `available = balance −
  active holds` (`tenant_ledger/queries.py:102-114`, `92-99`); nothing journals until
  capture (`tenant_ledger/models.py:117-121`).

Consequences worth making explicit:

- The ledger's `available` is **not direction-aware over pending journals**: a
  pending withdrawal journal leaves the full posted balance available;
  only a hold reduces it. MT would reduce availability via the pending
  outbound entry itself. **[REQ R12]** — define one availability
  contract: state in DESIGN.md whether pending outflow journals reduce
  availability (MT-style) or holds are the only reservation mechanism,
  and test the chosen semantics (e.g. pending withdrawal + balance
  query: available unchanged today; if the contract changes, the test
  changes with it).
- Pending **inflows**: the ledger never adds pending movements to the default
  balance, which coincidentally matches MT's rule that pending inflows
  do not affect availability — but for a different reason (population
  exclusion, not direction-awareness). The observable result matches
  today; document that this is a population choice, not a direction
  computation.
- **Population consistency across read models.** Reading the query
  layer: `client_balance` filters by status (`tenant_ledger/queries.py:36-37`);
  `account_balances` and `list_accounts` join postings with **no** journal
  status filter (`tenant_ledger/queries.py:45-59`, `76-89`); `summary` joins journals
  with no status filter (`tenant_ledger/queries.py:150-187`); the verification trial
  balance counts posted only (`tenant_ledger/journals.py:253-265`) while the
  standalone `trial_balance` helper counts all statuses
  (`tenant_ledger/queries.py:62-73`). Because every journal's legs balance to zero at
  creation, any complete-journal population still sums to zero — but the
  *client-facing numbers* (balance vs summary vs chart view) can
  disagree with each other for the same client/moment when pending or
  cancelled journals exist. **[REQ R13]** — every balance/summary
  endpoint must document its population (which journal statuses it
  includes), and a test must assert: with a pending and a cancelled
  journal present, `balance` (posted), `summary`, and `accounts` views
  each return exactly what their documented population implies.
- **Business-date balances**: `as_of` filters `occurred_on <= as_of`
  over the selected population (`tenant_ledger/queries.py:38-39`) — this answers the
  challenge's "balance last quarter-end". **[SRC]** MT's
  `balances[effective_at]` is defined identically in spirit: "the sum of
  all the Ledger Entries that are currently recorded in the system with
  `effective_at` less than or equal to" the timestamp (source 4) — and
  MT explicitly notes backdated entries change historical answers
  (source 4). The ledger shares both properties. **[REQ R14]** - test: post a
  backdated journal (occurred_on inside last quarter) and assert the
  `as_of` answer for quarter-end changes; the frozen statement artifact
  (section 5.7) must not change.

### 5.6 Reconciliation: signed currency and explicit population

**[SRC] Formance** treats reconciliation as the enforcement of declared
relationships over **explicitly selected populations**, per **asset
(currency)**: four control templates (`ledger_vs_pool_drift` — external
cash backs the ledger position; `ledger_invariant` — signed groups of
accounts preserve a net relationship, `absolute(Σ signᵢ × balanceᵢ) <=
tolerance`; `account_threshold`; `source_parity` — two independent
sources agree, missing assets treated as zero so a one-sided balance is
detected). Each template evaluates **one outcome per asset**; membership
comes from explicit queries whose assets are enumerated; unlisted assets
default to strict (zero tolerance) rather than silent ignore; tolerances
are integer units, must be deliberately chosen, and are distinct from
*accepting* an alert (a recorded human decision); every control supports
a per-source point-in-time so sources with different cut-offs can be
aligned; and the pre-enable checklist requires running the queries
independently, confirming no unrelated account matches, **verifying sign
conventions against a known-good balance**, and running a known failing
scenario (source 9).

**[SRC] Stripe** frames the operational core the same way: steady state
means "intermediate (clearing) pipes are empty" — "find the clearing
Accounts with nonzero balance" is the canonical break query; timeliness
and completeness metrics bound the population ("every ID in a producer
database has a matching Ledger event") (source 6).

**[REPO]** The ledger's reconciliation (added since `docs/GAP-ANALYSIS.md` - note
the endpoint drifted from the gap doc's `POST /v1/reconciliation-runs`
to `POST /v1/statements/{id}/reconcile`, `tenant_ledger/routers/reconciliation.py:37`)
imports a custodian statement (<= 1000 lines, per-line validation,
`tenant_ledger/reconciliation.py:26-86`), then matches each line against internal
journals in two stages: exact on `external_id` + amount + currency
(one-to-one), then natural key `(client_ref, type, currency,
occurred_on)` + amount (`tenant_ledger/reconciliation.py:149-174`); everything
unmatched is classified `unmatched_external` / `unmatched_internal`
(`tenant_ledger/reconciliation.py:187-206`); the run is stored with counts, per-line
results, and a variance (`tenant_ledger/reconciliation.py:213-239`).

Contract-level gaps versus the [SRC] patterns — each a specification
hole, not (yet) a behavioral verdict:

- **Variance is one scalar: signed across sides, blind to movement
  direction, summed across currencies.** `variance_minor` = Σ(unmatched
  external amounts) − Σ(unmatched internal amounts)
  (`tenant_ledger/reconciliation.py:208-211`). It is signed by source side (external
  minus internal), but each side's sum is direction-blind — an unmatched
  deposit and an equal unmatched withdrawal on the same side cancel —
  and the whole thing adds JPY and USD minor units into one integer.
  Formance's model is one signed outcome per asset, no cross-asset
  arithmetic (source 9). **[REQ R15]** — compute and report variance per
  currency; test a two-currency statement where the USD break is +5000
  and the JPY break is −5000: per-currency variance shows both, a single
  scalar must never net them to 0.
- **The population is implicit.** The candidate set is "all posted
  journals of the firm within the min..max occurred_on of the
  statement's lines" (`tenant_ledger/reconciliation.py:113-119`) — every client, every
  type. Formance requires the population to be an explicit, reviewed
  selection ("confirm that every intended account is included and no
  unrelated account matches"). With the ledger's implicit population,
  client-to-client transfer journals (no external cash movement) and any
  back-office movement in range surface as unmatched-internal noise.
  **[REQ R16]** — the reconcile request must accept an explicit scope
  (clients and/or journal types, or account set) persisted on the run,
  and a test must show an out-of-scope transfer journal is neither
  matched nor counted as a break.
- **The matched amount is "the first posting of the journal", not a
  defined role.** `journal_amounts` takes `.first()` of the journal's
  postings (`tenant_ledger/reconciliation.py:137-143`). Operationally harmless today:
  every current movement template produces equal-amount legs, so the
  first posting always carries the movement amount. The unspecified part
  is the leg *role*, and the right role depends on the reconciliation
  population — client-statement matching naturally wants the client-side
  leg, custody-side reconciliation (a custodian cash statement against
  `custody:default`) wants the custody-side leg — and a future asymmetric
  multi-leg journal (fee + tax, partial settlement) would match whichever
  posting happens to come back first. **[REQ R17]** — define the match
  amount by the control-account role of the run's population (client leg
  for client statements, custody leg for cash statements), resolve
  postings by that role (as `tenant_ledger/statements.py:77-83` resolves the client
  leg) instead of positional `.first()`, and test both: an unequal-leg
  journal under a client population, and a run whose population is the
  custody account.
- **No per-currency signed residual — and neither the variance nor a
  residual alone can certify "clean".** A per-currency residual of the
  control relationship (Formance: `absolute(ledgerSign × ledger + pool)
  ≤ tolerance`, source 9) answers "does the relationship hold", but it
  is mathematically incapable of enumerating breaks: an unmatched
  external +100 and an unmatched internal +100 in the same currency
  leave the residual at 0 while two real breaks remain, and the ledger's
  direction-blind side sums (bullet above) hide equal-and-opposite
  movement breaks within one side. **[REQ R18]** — report BOTH a
  per-currency signed residual AND explicit unresolved counts
  (unmatched-internal, unmatched-external, and ambiguous multi-candidate
  matches), and define "clean" as residual within tolerance AND all
  unresolved counts zero — never assert from a residual (zero or
  nonzero) that all breaks are captured; test the equal-and-opposite
  pair above: residual 0, counts 2, run not clean.
- **No tolerance, no break aging, no per-source point-in-time.** All
  fine to omit at the ledger's scale - but **[REQ R19]**: document that matching
  is exact (zero tolerance) and statement/journal dates must line up
  exactly, and where tolerance/PIT would plug in (Class C).
- **Positively verified:** the run is stored as an audit artifact with
  counts, actor, and full per-line results (`tenant_ledger/models.py:198-219`),
  echoing Formance's evidence-per-outcome and the challenge's
  answerability requirement. However the "immutable" claim
  (`tenant_ledger/models.py:199`) has no storage enforcement — statement, statement_
  line, reconciliation_run, and client_statement tables are outside the
  append-only trigger set (`tenant_ledger/db.py:92-102` guards only journal, posting,
  audit_log). A blanket no-UPDATE rule on `statement_line` would break
  the existing match projection: reconcile writes
  `line.matched_journal_id = match.id` (`tenant_ledger/reconciliation.py:178`).
  **[REQ R20]** — enforce immutability of *imported content* on
  statement and statement_line (external_id, client_ref, type, amount,
  currency, occurred_on), plus no-UPDATE/no-DELETE on
  reconciliation_run and client_statement, and pick one contract for the
  match projection: (a) keep `matched_journal_id` updatable under a
  content-guard trigger, or (b) move match attribution solely into the
  append-only run results (already stored per run, `tenant_ledger/models.py:218-219`)
  and freeze the line entirely. Either way reruns are preserved — each
  run appends a new artifact and never mutates a prior one; test that an
  imported-content UPDATE aborts, that reconcile still records its
  match, and that two runs against the same statement coexist.

### 5.7 Reproducible statement snapshots

**[SRC] Stripe** states the reproduction property directly: the ledger
"is an immutable log of events... we can always reconstruct past state by
processing all events up to that point... Immutability ensures we can
audit and reproduce any data point at any time" (source 6). **[SRC] MT**
provides the query-shaped equivalent: `balances[effective_at]` returns
the balances computed from entries currently recorded with
`effective_at <= X` (source 4) — a live reconstruction, explicitly
changeable by later backdated entries.

**[REPO]** The ledger does something the sources do not: it freezes a **statement
artifact** — opening balance (day before `from_date`), every posted
journal in the period with per-currency running balance, closing
balance, the firm's chain head at generation, and a sha256 over the
canonical content (`tenant_ledger/statements.py:21-137`), stored as its own row
(`tenant_ledger/models.py:222-248`). This is a different, and useful, choice from
either [SRC] pattern for the "give me the client's statement" use case:
the artifact is the record of what was said at generation time, and
unlike a live `as_of` recomputation it does not move when later
backdated journals arrive. Precision about what this does and does not
give you: the artifact is currently writable at the database level
(inside the guard gap R20 closes); the stored chain head is a pointer
to the chain tip at generation, not a membership or inclusion proof for
the statement's journals; lifecycle status is not part of the hash
canonical (`tenant_ledger/journals.py:112-126`); and hash consistency, when
recomputed, demonstrates internal consistency of the stored content —
not completeness or authenticity. Reproducing the numbers still means
replaying the same posted journals, as in the [SRC] patterns.

Two specification holes:

- **Regeneration determinism vs artifact uniqueness collide.** The hash
  content excludes `generated_at`/`generated_by`
  (`tenant_ledger/statements.py:110-115`) and `statement_hash` is UNIQUE
  (`tenant_ledger/models.py:244-245`); regenerating the identical period over an
  unchanged ledger produces byte-identical content and a UNIQUE
  violation at commit. **[REQ R21]** — define regeneration semantics
  (allow duplicate artifacts by hashing content + generation attempt, or
  return the existing artifact) and test: generate the same period twice
  with no intervening journals; the second call must succeed
  idempotently or 409 — never 500.
- **Snapshot semantics are undocumented.** **[REQ R22]** — state in
  DESIGN.md: "a statement is a snapshot of the ledger as of generation;
  backdated journals change future regenerations, never the stored
  artifact", and test exactly that pair (R14 covers the balance side).

### 5.8 FX exponent and paired-operation correctness

**[SRC] Stripe** documents the money-representation contract explicitly:
API amounts are in the currency's minor unit; a large set of currencies
is zero-decimal (JPY-style); and there are genuine special cases — ISK
is zero-decimal but must be represented two-decimal ("always `00`"),
HUF and TWD are zero-decimal for payouts with amounts divisible by 100,
UGX rounding differences are credited to the customer balance (source 8).
**[SRC] Modern Treasury** carries `currency_exponent` on every balance
and every entry object (sources 1, 4) — exponent is data, not ambient
knowledge.

**[REPO]** The ledger stores integer minor units with per-currency exponents (JPY
exponent 0, `docs/DESIGN.md:45-47`), rejects amounts exceeding the
currency's precision (`E_BAD_PRECISION`, `tenant_ledger/routers/fx.py:46-51`; statement lines
`tenant_ledger/reconciliation.py:57-60`), and books cross-currency exchanges as **two
linked journals** sharing `fx_pair` and `fx_rate`: the sell journal
moves the client's sell-currency liability into `equity:fx:<sell>`, the
buy journal moves `equity:fx:<buy>` into the client's buy-currency
liability; custody is untouched and a negative `equity:fx` balance is
the firm's live exposure (`tenant_ledger/journals.py:58-101`,
`docs/ARCHITECTURE.md:178-182`). Each journal balances to zero in its
own currency, so the per-currency trial-balance invariant survives FX
by construction. Conversion is `buy_minor = round_half_up(sell_minor ×
rate)` with rate limited to 8 decimal places and a rejection when the
result rounds to zero (`tenant_ledger/routers/fx.py:72-77`, `53-58`).

Contract decisions to make explicit and test:

- **The rate's quote convention is implied, not stated.** Because the
  computation is `sell_minor * rate -> buy_minor`, the ledger's rate is today
  *buy minor units per sell minor unit*: the same numeric rate means a
  different major-unit price depending on the exponent pair. The sources
  pin down the amount representation (minor units, exponents as data —
  Stripe, MT) but neither prescribes a rate-quote convention, so
  minor-unit quoting is the ledger's existing behavior, not a verified industry
  contract. **[REQ R23]** — document the current minor-unit quote
  convention as-is (and keep the exponent-0 test: sell 1000 JPY-minor at
  rate 0.005 buys 5 minor of a 2-exponent currency, 0.05 major, with the
  symmetric direction inverting), and treat switching to a major-unit
  quote (rate = buy major per sell major, conversion via both exponents)
  as an explicit user choice — either convention is defensible; the
  requirement is only that it be written down, never changed silently.
- **Rounding is a stated choice.** ROUND_HALF_UP to integer buy minor
  units, with zero-result rejection (`tenant_ledger/routers/fx.py:72-77`). **[REQ R24]** —
  test table: `.5` boundaries round up; a sub-minor result is rejected
  with `E_BAD_AMOUNT`; both journals of the pair carry the identical
  `fx_rate` string.
- **Pair atomicity.** Both journals of the pair insert inside the
  caller's transaction, and the code auditor confirms atomicity
  currently holds — a partial pair cannot commit. This is a regression-
  coverage requirement, not a bug report: **[REQ R25]** — add a test
  that fails the *buy* leg after the sell journal has inserted (e.g. a
  conflicting buy identity) and asserts the API transaction rolls back
  both legs: no sell journal, no `equity:fx` movement, no orphan
  half-pair — proving rollback after partial work, not merely the
  sell-side replay conflict path (`tenant_ledger/routers/fx.py:88-96`).
- **[OURS]** No quote lifecycle: the caller supplies the rate; there is
  no quote object, expiry, or mid-market capture. Adequate for the
  challenge; quote expiry is Class C (section 6).

### 5.9 Concurrency

**[SRC] Modern Treasury** exposes the design tension directly:
synchronous entries guarantee resulting state (a withdrawal must not
overdraw); asynchronous entries guarantee throughput, and hot accounts
(omnibus cash, shared settlement) should receive only asynchronous
entries, applied within 60 seconds; synchronous behavior is selected per
entry by passing balance conditions or `lock_version` — an optimistic
concurrency control (source 3).

**[SRC] SQLite** (the ledger's engine) defines the actual serialization model:
readers do not block writers and writers do not block readers in WAL
mode, but **there is only one writer at a time**; a long-running reader
can starve checkpoints and grow the WAL without bound; the `-wal` and
`-shm` files are part of the database's persistent state (source 10).

**[REPO]** The ledger is synchronous-everything on a single-writer engine: WAL +
`busy_timeout=5000` (`tenant_ledger/db.py:18-19`), every transaction begins as
`BEGIN IMMEDIATE` so writers serialize at BEGIN instead of failing at
snapshot upgrade (`tenant_ledger/db.py:23-31`), the chain head is read inside the
surrounding write-intent transaction so concurrent writers cannot fork
the chain (`tenant_ledger/journals.py:104-109`, `142`), and per-row import inserts
ride savepoints so one bad row cannot roll back the batch
(`docs/ARCHITECTURE.md:285-292`). This is a coherent design for the
challenge's scale and matches SQLite's documented one-writer reality
instead of fighting it.

Testable requirements:

- **[REQ R26]** — concurrent writers serialize correctly: N parallel
  identical-movement POSTs and imports must yield exactly one accepted
  journal (constraint arbitration), no chain fork (verification intact),
  and no lost chain-head reads.
- **[REQ R27]** — a long-running read transaction (simulated held read)
  must not corrupt or lose commits; afterwards verification is intact
  and the WAL/checkpoint state is healthy (document the checkpoint
  starvation caveat from source 10 in ops notes).
- **[Class C note]** MT-style optimistic `lock_version` fields and
  conditional balance writes are an *option* if the ledger ever needs
  compare-and-set semantics (e.g. "create this withdrawal only if
  available >= amount"). Do not add them speculatively; SQLite's
  single-writer serialization already provides stronger ordering than
  optimistic checks at this scale.

### 5.10 Backup, migration, restore

**[SRC] SQLite** is unambiguous: the online backup API produces a
bit-wise identical snapshot and can run incrementally against a live
database; `VACUUM INTO` makes a vacuumed copy of a live database; the
WAL file "is part of the persistent state of the database and should be
kept with the database if the database is copied or moved. If a database
file is separated from its WAL file, then transactions that were
previously committed to the database might be lost, or the database file
might become corrupted"; page size cannot change while in WAL mode
(source 10).

**[REPO]** The repository documents **no backup, restore, or schema-
migration procedure at all** — repo-wide search finds no backup/restore/
migration tooling (only incidental words in a test comment and the gap
doc), and the schema is created by `Base.metadata.create_all`
(`tenant_ledger/db.py:38-41`) with no migration framework in dependencies. The ops
stack (`ops/README.md`) covers monitoring, not durability. For a ledger
whose entire value proposition is provable history, this is the largest
operational gap in the ledger - a gap the challenge's "treat it as a real system
that other people's money depends on" line makes in-scope.

**[REQ R28]** — a documented, tested backup runbook: use the SQLite
online backup API or `VACUUM INTO` against the live database (never a
bare `cp` of a live WAL database, and never a copy that separates
`-wal`/`-shm`); each backup must record the chain head at capture time.
**[REQ R29]** — a restore drill: restore the backup into a fresh
instance and assert `GET /v1/verification` reports intact with the
recorded chain head, and that a statement generated from restored data
matches its stored artifact hash. **[REQ R30]** — decide and document
the schema-evolution contract: `create_all` has no path for changing
live tables; either adopt a migration tool or document the
backup-transform-restore procedure as the sanctioned migration path,
including how triggers are recreated.

## 6. Classification

### Class A — challenge-aligned (the frozen challenge's own scope)

| Challenge requirement | Ledger contract today | Anchor |
|---|---|---|
| Multi-tenant isolation, opaque client refs | firm_id everywhere, firm-scoped uniques, 404 policy | Square shelf namespacing [SRC 5]; R2, R3 |
| Partial acceptance of bulk rows | per-row results, reasons, batch dedupe | [OURS] (challenge-specific) |
| Duplicate detection | constraint-arbitrated identity + `ik:` keys | Stripe keys [SRC 7] (different contract, same goal); R4-R7 |
| Business-date balances ("last quarter-end") | `as_of` over occurred_on | MT `balances[effective_at]` [SRC 4]; R14 |
| Actor audit ("who changed what, when") | same-tx audit_log on most mutations | MT versions/auditability [SRC 2, 4]; gap R10 |
| Corrections without history rewrite | reversal journals, linked, deduped | MT reversing transaction [SRC 2]; Square new-entry corrections [SRC 5] |
| Monthly summaries | summary endpoint per client/month | [OURS] |
| Support least-privilege view | support role, minimal shape | [OURS] |
| History cannot be rewritten | append-only triggers + hash chain | Square immutability [SRC 5]; MT posted immutability [SRC 2] |

### Class B - hardening of the ledger's post-challenge extensions

| Area | Current ledger state | Hardening requirements |
|---|---|---|
| Double-entry core | strong: trigger-enforced, born-sealed, append-only | R1 (same-account-twice contract), R8 (field-set equality) |
| Pending/posted/cancel lifecycle | exists; post/cancel lack audit; chain-vs-walk divergence | R9, R10, R11 |
| Holds vs pending availability | two mechanisms, availability contract unstated | R12, R13 |
| Reconciliation | two-stage matching works; single direction-blind cross-currency variance scalar; implicit population; "first posting" amount | R15-R20 |
| Client statements | frozen artifact + chain-head binding (currently DB-writable); regeneration semantics unspecified | R21, R22 (guard via R20) |
| FX pair | exponent-aware, half-up, linked pair; quote convention implied | R23-R25 |
| Verification | walk population vs chain population mismatch | R9 |

### Class C — optional future design (do not build speculatively)

- **Optimistic versions / conditional writes** — MT's `lock_version` and
  balance-conditioned synchronous entries [SRC 3]. Only if compare-and-
  set semantics are ever needed; SQLite's single-writer BEGIN IMMEDIATE
  already serializes writers.
- **Bitemporal query** — "what did the balance look like at 3pm before
  the 4pm correction": MT's versions + discarded-entry history [SRC 4]
  is the reference design; the ledger already stores `created_at` (recorded
  time) alongside `occurred_on` (business time), so an
  `as_recorded=` parameter is additive. Currently documented as future
  in `docs/GAP-ANALYSIS.md:103-114`.
- **Async entries / hot-account batching** — relevant only at throughput
  far beyond the challenge; MT applies async entries within 60s and
  warns hot accounts must stay async-only [SRC 3].
- **Quote expiry / FX lifecycle** — a quote object with validity window
  if rates are ever captured rather than caller-supplied.
- **Outbox / payment-rail integration** — Stripe's fund-flow model
  (creation/release events as a state machine, clearing-account
  residuals as the break signal) [SRC 6] is the reference if the ledger ever
  connects to real rails; out of scope for a bookkeeping ledger per
  `docs/GAP-ANALYSIS.md:118-122`.

## 7. Source-backed patterns vs our proposed contracts (summary)

| Concern | [SRC] verified pattern | [REPO] contract today | Verdict |
|---|---|---|---|
| Balance invariant | debits = credits per transaction (Square, Stripe, MT) | trigger-enforced at final leg | matches |
| Immutable history | append-only + corrections-as-new-entries (Square, Stripe, MT) | append-only triggers + reversals | matches (core tables); statement/recon tables unguarded (R20) |
| Lifecycle | pending mutable -> posted/archived immutable (MT) | pending -> posted/cancelled; pending not editable | simpler variant; document (R11); transitions unaudited (R10) |
| Balance types | posted / pending / available with direction-aware availability (MT) | posted + include_pending; available = posted − holds | different decomposition; contract must be stated (R12, R13) |
| Idempotency | request-key replay + payload mismatch error + TTL (Stripe) | identity-based constraint dedupe, no replay, no TTL | different contract, fit for purpose; document edge cases (R4-R7) |
| Tenant namespacing | tenant key inside every index/uniqueness (Square) | firm_id in tables, constraints, and lookups | matches; needs collision tests (R2, R3) |
| Reconciliation | signed, per-currency controls over explicit populations with tolerances and PIT (Formance); clearing-account residuals (Stripe) | two-stage exact matching; single scalar signed across sides but direction-blind and cross-currency; implicit population | specification gaps (R15-R19) |
| Statement reproduction | reconstruct from immutable log (Stripe); live effective_at query (MT) | frozen hashed artifact + chain-head binding (no inclusion proof; DB-writable until R20) | different, useful choice; document snapshot semantics (R21, R22) |
| Currency exponents | exponent as data on every object (MT); minor-unit + special cases (Stripe) | per-currency exponent validation, JPY=0 | matches; quote convention must be documented (R23) |
| FX correctness | (no vendor prescribes a conversion algorithm or rate-quote convention in these sources) | linked pair, half-up, zero-reject; pair atomicity holds (auditor-verified) | [OURS]; stated quote convention (R23, user choice) + atomicity regression coverage (R25) |
| Concurrency | sync vs async entries, lock versions, hot accounts (MT); one-writer WAL (SQLite) | synchronous, BEGIN IMMEDIATE serialization | coherent for scale; needs concurrency tests (R26, R27); optimistic locking is optional (Class C) |
| Backup/restore | online backup API / VACUUM INTO; WAL files travel with DB (SQLite) | none documented | gap (R28-R30) |

## 8. Testable requirements (collected)

Each is a concrete, checkable behavior. "Test" means an automated test
plus, where noted, a documentation line in DESIGN.md.

- **R1** — Trigger or constraint rejects a second posting for the same
  (journal, account); contract "one account at most once per journal"
  documented.
- **R2** — Cross-tenant collision test: identical client refs,
  external_ids, and dedupe bases across two firms all succeed; cross-
  firm reads 404.
- **R3** — Reconciliation only matches journals of the statement's own
  firm (duplicate-movement second-firm control).
- **R4** — Retried identical journal POST → 409 with the original
  journal id; import re-send → rows `duplicate` with original ids.
- **R5** — Decide + test idempotency-key reuse with different payload
  (current: 409 duplicate; document or add Stripe-style mismatch error).
- **R6** — Document dedupe keys never expire; test a duplicate detected
  across a "long" period boundary.
- **R7** — Two same-day same-amount deposits with distinct external_ids
  both book; design doc states identical unsigned movements dedupe by
  design.
- **R8** — Hash-covered field set == UPDATE-trigger-blocked field set
  (memo, source, external_id included); per-field UPDATE attempt test.
- **R9** — Chain definition vs walk population resolved; cancel-middle-
  chain scenario verifies intact.
- **R10** — post/cancel write audit events with actor; visible in
  `/v1/audit`.
- **R11** — Pending journals are immutable and editable through no
  endpoint; documented.
- **R12** — Availability contract (pending-outflow journals vs holds)
  decided, documented, tested.
- **R13** — Every read model documents its journal-status population;
  test balance/summary/accounts disagreement under pending + cancelled
  journals matches the documented populations.
- **R14** — Backdated journal changes `as_of` answers but never an
  already-generated statement artifact.
- **R15** — Reconciliation variance reported per currency; two-currency
  opposite breaks never net to zero.
- **R16** — Reconcile request carries explicit scope (clients/types)
  persisted on the run; out-of-scope journals neither matched nor
  counted.
- **R17** — Match amount defined by the run population's control-account
  role (client leg for client statements, custody leg for cash
  statements), resolved by role not positional `.first()`; unequal-leg
  journal test plus a custody-population run test.
- **R18** — Per-currency signed residual AND explicit unresolved counts
  (unmatched/ambiguous) reported; "clean" = residual in tolerance AND
  zero unresolved counts, never inferred from the residual alone;
  equal-and-opposite pair test: residual 0, counts 2, run not clean.
- **R19** — Document exact-match (zero tolerance) semantics and where
  tolerance/PIT would attach.
- **R20** — Imported statement/statement_line content immutable
  (no-UPDATE/no-DELETE also on reconciliation_run and client_statement)
  with the match projection either kept updatable (`matched_journal_id`)
  or moved wholly into append-only run results; reruns preserved (each
  run appends); tests: content UPDATE aborts, match still recorded, two
  runs on one statement coexist.
- **R21** — Regeneration semantics defined; same-period double generate
  never 500.
- **R22** — Snapshot semantics documented; artifact immutability under
  backdated arrival tested (with R14).
- **R23** — FX rate quote convention documented as user choice (current:
  buy-minor per sell-minor; major-unit quoting is the alternative —
  either defensible, none imposed); exponent-0 pair test both
  directions.
- **R24** — Half-up rounding table + zero-result rejection test; pair
  rate-string equality.
- **R25** — Regression coverage (atomicity currently holds,
  auditor-verified): fail the buy leg after the sell journal inserted;
  API transaction rolls back both legs — no half-pair.
- **R26** — Concurrent duplicate writers: one winner, chain intact.
- **R27** — Held read transaction: commits not lost, verification intact;
  checkpoint caveat in ops notes.
- **R28** — Backup runbook using online backup API or `VACUUM INTO`;
  chain head recorded per backup.
- **R29** — Restore drill: verification intact with recorded head;
  statement hashes re-match.
- **R30** — Schema-evolution contract decided (migration tool or
  documented backup-transform-restore) including trigger recreation.

## 9. Limitations and honesty

- **Vendor documentation, not source code.** Modern Treasury, Stripe,
  and Formance claims come from their published docs/blogs fetched on
  2026-11-28; no vendor implementation was inspected. Product docs can
  lag or idealize behavior. Square's post is from 2019 — the described
  system has likely evolved; the durable content is the data-model and
  immutability reasoning, which is what is cited.
- **The frozen challenge is a take-home**, scoped to one hour of work;
  its requirement list is the Class A baseline, not a production
  regulation. Nothing in this dossier should be read as claiming the ledger (or
  any vendor) meets safeguarding or licensing expectations — that is
  regulatory territory explicitly out of scope here.
- **References to the ledger are against commit `4e4475f`.** They describe the
  working tree on 2026-11-28 and will drift. Where I observed a
  contract-level divergence (R8-R10, R13, R15-R18, R20-R21, R25), I cite
  the reading; the separate code audit owns behavioral confirmation and
  severity.
- **No performance claims.** Nothing here measures the ledger; the SQLite
  one-writer observation is a property of the engine, not a benchmark.
- **Two [OURS] labels are load-bearing**: the natural-identity dedupe
  (which can collapse legitimately identical movements) and the
  caller-supplied FX rate (which has no quote lifecycle) are the ledger's own
  contracts, chosen for the challenge, with no vendor precedent cited
  either way in this dossier's sources.
- **Deliberately not repeated here**: prior narrative failure stories
  that appeared in earlier gap-analysis drafts; this dossier argues from
  primary sources only.

## 10. Relationship to the prior gap-closure audit

An earlier audit round described all four `docs/GAP-ANALYSIS.md` gaps as
closed. The comparison above shows the *features* exist (reconciliation
runs, journal lifecycle, client statements — all present in the API
surface since the gap doc was written, with endpoint drift noted in
section 5.6) while several of their *contracts* are unspecified or
under-enforced: per-currency variance, explicit reconciliation scope,
lifecycle audit, chain-vs-walk populations, artifact regeneration,
append-only coverage for the new tables, and the entire backup/restore/
migration surface. This dossier provides the source-backed contracts and
the testable requirements (R1-R30); the code audit provides the
behavioral evidence for each.
