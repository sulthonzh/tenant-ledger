# Gap Analysis — v2 vs Real-World Tenant Ledgers

Research sources: Formance (ledger + reconciliation patterns), Modern
Treasury (pending/posted lifecycle, balance types), Blnk (regulatory
requirements), Square Books (immutable double-entry), Stripe (append-only
design).

## What v2 already has (the strong core)

Real-world ledgers enforce these as storage-layer invariants; v2 enforces
all of them:

| Real-world invariant | v2 implementation | Source |
|---|---|---|
| Double-entry sum-to-zero | DB trigger rejects unbalanced final leg | Formance checklist #1 |
| Append-only postings | DB trigger blocks UPDATE/DELETE on journal+posting | Formance #2, Square, Stripe |
| Hash-chained tamper evidence | entry_hash = sha256(prev \| journal+legs) | Formance, Square |
| Idempotent writes | UNIQUE(firm_id, dedupe_hash) constraint | Formance #3 |
| Account-path discipline | client:{ref}, custody:default, income:fees, equity:fx | Formance #4 |
| Corrections via reversal | reverse_journal creates negated legs, linked via reversal_of | Modern Treasury, Stripe |
| Audit trail in same tx | audit.py records in the mutation's transaction | Blnk regulatory |
| Per-currency trial balance | verify_chain groups by account.currency | Accounting standard |
| Holds (reserve→capture) | hold table + capture books withdrawal journal | Modern Treasury available_balance concept |

## The gaps (prioritized by regulatory/operational criticality)

### GAP 1: Reconciliation — the missing operational core

**What real ledgers have:** A dedicated clearing/settlement account whose
residual balance IS the reconciliation break. Internal journals are matched
against external statements (custodian, bank, PSP) by external reference,
amount, and date. Breaks are classified and routed to resolution workflows.
Reconciliation runs are recorded with inputs, results, variance, and how
each was cleared.

**Why it matters:** The Synapse Financial failure ($85M gap) was exactly
this: no way to reconcile internal records against partner banks. The
PAYRNET licence revocation was a reconciliation breakdown that regulators
treat as a safeguarding failure.

**What v2 lacks:** No way to import a custodian statement and match it
against internal journals. No clearing account for in-flight funds. No
break detection or resolution workflow. The custody:default account has no
external reference matching.

**What to build:**
- `custody:pending` clearing account for in-flight movements
- POST /v1/statements — import a custodian statement (batch of lines with
  external_id, amount, currency, date)
- POST /v1/reconciliation-runs — match statement lines against journals
- GET /v1/reconciliation-runs/{id} — report: matched, unmatched-internal,
  unmatched-external, variance
- Reconciliation run stored as an immutable record with its results

### GAP 2: Pending → Posted journal lifecycle

**What real ledgers have:** Modern Treasury's core model: journals start as
`pending` (mutable, replaceable), transition to `posted` (immutable, affects
balance) or `archived` (cancelled). Three balance types: posted_balance
(sum of posted entries), pending_balance (sum of pending + posted),
available_balance (posted + incoming pending − outgoing pending).

**Why it matters:** Without this, the ledger can only model money that has
already settled. Real custodian feeds have T+2 settlement — the withdrawal
is initiated today but the cash doesn't leave the custodian until T+2.
A ledger that posts immediately will disagree with the custodian on timing.

**What v2 lacks:** All journals post immediately. No way to say "this
withdrawal is in flight, it will settle on 2026-12-01." No distinction
between posted balance (money confirmed) and pending balance (money in
motion).

**What to build:**
- Journal.status: pending | posted | cancelled
- POST /v1/journals with status=pending creates journal without affecting
  posted balance
- POST /v1/journals/{id}/post — transitions to posted (seals it)
- POST /v1/journals/{id}/cancel — transitions to cancelled (releases)
- Balance endpoint returns three numbers: posted, pending, available

### GAP 3: Client statements (regulator's question)

**What real ledgers have:** Given a client and a date range, return the
opening balance, every posting in the period, and the closing balance —
without reconstructing from backups. Statements are generated as immutable
documents with a hash, so they can be produced on demand.

**Why it matters:** Blnk's regulatory analysis: "Given an account and
timestamp, can it return the balance and every posting that produced it?"
If the answer depends on a spreadsheet, the property isn't part of the
ledger yet.

**What v2 lacks:** We have journal history and as-of balance, but no formal
statement artifact — no opening/closing pair, no immutable document, no
statement-level integrity hash.

**What to build:**
- POST /v1/statements/generate — for a client + period: opening balance,
  every journal with running balance, closing balance; sealed with a hash
- GET /v1/clients/{ref}/statements — list generated statements
- GET /v1/statements/{id} — the full statement document

### GAP 4: Bi-temporal queries (lower priority, infrastructure)

**What real ledgers have:** Two timestamps on every posting: effective_date
(when the event occurred) and recorded_at (when the system observed it).
Enables: "What did the balance look like at 3pm, before the correction at
4pm?"

**What v2 has:** occurred_on (business date) + created_at (system time),
but no query uses created_at for point-in-time reconstruction.

**What to build:** GET /v1/clients/{ref}/balance?as_recorded=ISO8601 —
reconstruct the balance the system would have shown at that moment.

### What's deliberately out of scope (challenge boundaries)

- PSP/payment-rail integration (we're a bookkeeping ledger, not a processor)
- KYC/AML screening (compliance, not ledger)
- Multi-ledger / multi-custodian architecture
- Event sourcing / CQRS infrastructure
- Real-time streaming webhooks
