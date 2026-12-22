# Tenant Ledger - Double-Entry Core

A multi-tenant, double-entry money-movement ledger: every client movement is
a balanced journal (debits = credits) over a chart of accounts, entries are
hash-chained per firm (tamper-evident), balances are provably consistent via
a trial-balance invariant, and funds can be reserved with holds.

Evolution of [tenant-ledger-v1-archive](https://github.com/sulthonzh/tenant-ledger-v1-archive)
(single-leg movement log) — same domain, same API shape, much stronger core.

## Accounting model

The ledger is the firm's book of client money (fund-administrator pattern):

- `custody:default` — asset account: client money the firm holds at its custodian
- `client:<ref>` — liability account per client: what the firm owes that client
- `income:fees` — income account for charged fees

| Movement | Debit | Credit |
|---|---|---|
| deposit to C | custody:default | client:C |
| withdrawal from C | client:C | custody:default |
| fee to C | client:C | income:fees |
| transfer A to B | client:A | client:B |
| reversal | the original journal's legs, direction-swapped |

Invariants:

1. **Per journal:** `SUM(debit) - SUM(credit) = 0` — enforced by a database
   trigger when the last expected leg lands, and re-provable at any time.
2. **Global trial balance:** summing signed postings over ALL accounts and
   currencies is always zero.
3. **Append-only:** journals, postings, and the audit log reject UPDATE and
   DELETE at the database level (triggers).
4. **Hash chain:** `journal.entry_hash = sha256(prev_hash | canonical(journal
   + legs))`, chained per firm in id order. Any inserted/forged or mutated
   data breaks recomputation — `GET /v1/verification` reports chain head,
   per-journal balance failures, and the trial balance. (Caveat, by design:
   an attacker with full DB access who can recompute the entire chain could
   rewrite it — non-repudiation against that requires externally anchoring
   the head hash; noted as the next step.)

## Money

Integer minor units per currency (JPY exponent 0), one currency per journal
(cross-currency journals require FX — out of scope, documented). Amounts are
positive integers on postings; direction carries the sign.

## Holds

`POST /v1/holds` reserves funds: `available = balance - active_holds`.
Holds are operational state (mutable), not ledger data — nothing journals
until `capture`, which books a withdrawal journal linked via `hold_id`, or
`cancel`, which releases. Full-amount capture only. Every transition is
audited.

## API (v1 surface, stronger core)

| Method | Path | Role | Purpose |
|---|---|---|---|
| POST | /v1/imports | advisor | bulk movement import → journals, per-row results |
| GET | /v1/clients | advisor | client directory (paged) |
| GET | /v1/clients/{ref} | advisor, support | overview (support: minimal shape) |
| GET | /v1/clients/{ref}/balance?as_of= | advisor, support | balance / held / available per currency |
| GET | /v1/clients/{ref}/summary?from=&to= | advisor | monthly inflow/outflow/fee/net |
| GET | /v1/clients/{ref}/journals | advisor | journal history **with legs** (double-entry view) |
| POST | /v1/journals | advisor | single movement (deposit/withdrawal/fee) |
| POST | /v1/journals/{id}/reverse | advisor | reversal journal |
| POST | /v1/transfers | advisor | one journal: credit A, debit B |
| POST | /v1/holds | advisor | reserve funds |
| POST | /v1/holds/{id}/capture | advisor | book the reserved withdrawal |
| POST | /v1/holds/{id}/cancel | advisor | release the reservation |
| GET | /v1/holds | advisor | list holds (filter by client/status) |
| GET | /v1/accounts | advisor | chart of accounts with balances |
| GET | /v1/verification | advisor | hash-chain walk + trial balance |
| GET | /v1/audit | advisor | audit trail (paged) |

Imports keep v1's validation reason codes, batch-internal dedupe, and
constraint-arbitrated idempotency (`UNIQUE(firm_id, dedupe_hash)`).

## Stack

Python 3.11, FastAPI, SQLAlchemy 2.x (sync), SQLite (WAL, write-intent
BEGIN IMMEDIATE transactions — the v1-proven recipe), pytest. Firms and API
keys provisioned out-of-band via CLI (`python -m tenant_ledger provision`),
keys stored sha256-hashed.
