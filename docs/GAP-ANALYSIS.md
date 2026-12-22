# Gap Analysis - the ledger vs Real-World Tenant Ledgers

Refreshed: 2026-11-28 (supersedes the 2026-11-27 version of this file).
Status: comparison and entrypoint. It makes **no claim of regulatory
compliance or production readiness**.

Role of this file changed. Behavioral verdicts now live in the fresh audit,
[docs/GAP-REGISTER.md](GAP-REGISTER.md) (static, citation-verified, commit
`4e4475f`). Industry sourcing with provenance labels lives in the companion
research dossier `docs/research/2026-11-28-real-world-ledger-practices.md`
(written independently). Two corrections to the previous version of this
file, applied here:

1. The claim that "the ledger enforces all of" the real-world storage-layer
   invariants (old lines 10-11) was false and is withdrawn — the register
   documents audit-event and trigger-coverage holes (D7, D8).
2. The Synapse/PAYRNET causal anecdotes (old lines 36-39) were unsourced and
   are removed, not repeated. Vendor-level claims belong in the research
   dossier, where they carry [SRC] provenance.

## Baseline

Fresh suite run (`bash docs/tl-test.sh`, svr1 container): 65 passed,
1 StarletteDeprecationWarning, 8.55s. Green suite proves the tests pass —
not defect absence; the register's findings are static, and nearly all sit
in untested behavior.

## What the ledger is

Multi-tenant double-entry money-movement ledger: balanced journals over a
chart of accounts, per-firm hash chain, holds, reconciliation, client
statements (`README.md:1-18`, `docs/DESIGN.md`). FastAPI + SQLAlchemy sync +
SQLite WAL (`docs/DESIGN.md:83-86`).

Implemented API surface (verified against routers): `POST /v1/imports`
(`routers/imports.py:13`); clients directory/detail/balance/summary
(`routers/clients.py:19,28,46,61`); client journal history
(`routers/journals.py:78`); journal create/reverse/post/cancel
(`routers/journals.py:18,27,36,58`); transfers (`routers/transfers.py:21`);
fx pairs (`routers/fx.py:22`); holds create/capture/cancel/list
(`routers/holds.py:43,58,69,80`); accounts (`routers/accounts.py:11`);
verification (`routers/verification.py:11`); custodian statement import /
list / reconcile / run fetch (`routers/reconciliation.py:14,30,37,48`);
client statement generate / list / fetch
(`routers/client_statements.py:16,30,48`); audit (`routers/audit.py:12`).

## Comparison - practice vs the ledger today

| Real-world practice | Ledger status | Where / caveat |
|---|---|---|
| Double-entry enforced at storage | Present | `db.py:46-71` posting_validate trigger; `tests/test_db.py:74-118` |
| Append-only core | Present for journal/posting/audit_log | `db.py:92-106`; **holes**: hash-relevant fields `memo/source/external_id/idempotency_key` unguarded; statement/line/run/client_statement tables unprotected → register D8 |
| Hash-chained tamper evidence | Present with a lifecycle defect | `journals.py:104-109` head is all-status vs verifier excluding cancelled (`journals.py:216-220`) → D1 |
| Idempotent journal writes | Present | `models.py:53-54` UNIQUE(firm_id, dedupe_hash); constraint-arbitrated (`service.py:71-78`) |
| Corrections via reversal | Present with a guard gap | `journals.py:174-198` checks type only — pending/cancelled originals reversible → D3 |
| Audit trail in same tx as mutation | Present except two transitions | post/cancel unaudited (`routers/journals.py:36-75`) vs README:18 guarantee → D7 |
| Trial balance provable | Present, divergent across callers | `queries.py:62-73` is status-blind vs posted-only verifier trial (`journals.py:253-265`) → D2 |
| Holds (reserve→capture) | Present | `holds.py`, availability = balance − active holds (`queries.py:102-114`, `docs/DESIGN.md:51`) |
| Pending→posted lifecycle | **Partial** | Transitions exist; promised posted/pending/available triple does not (see below) |
| Custodian reconciliation | **Partial** | Import/match/run exist with population and match-guard defects → D4, D5, P2 |
| Client statements | **Partial** | Sealed documents exist; regeneration 500s, running balance id-ordered → D6, P3 |

## Balance semantics — corrected

The previous version stated Modern Treasury's available balance as
"posted + incoming pending − outgoing pending". That formula is wrong. Per
the sourced research dossier, MT's available balance **excludes pending
incoming** (posted minus outgoing pending).

The ledger today ships a hold-only design: `balance/held/available` where
`available = balance − active_holds` (`queries.py:102-114`), and
`include_pending=true` swaps the balance to posted+pending, both directions
counted (`queries.py:22-42`, `routers/clients.py:46-58`). The old promise of
a three-number posted/pending/available endpoint (old line 79, commit
`8ca57b0` message) is unimplemented — register P1. Which available
convention the ledger should adopt is an open design decision for the spec; this
file only records the distinction.

## Old GAP 1-4 → current status → phase (continuity map)

| Old gap | Old claim ("what the ledger lacks") | Current reality | Phase in register |
|---|---|---|---|
| GAP 1 — Reconciliation | "No way to import a custodian statement... no break detection" (old line 41) | **Stale claim.** Import, matching, break classification, immutable runs all exist (`reconciliation.py`); defects: population/match guards (D4), variance semantics (D5), transfer population undefined (P2). The proposed `custody:pending` clearing account (old line 47) was **not** built (`config.py:21` has only `custody:default`) | Phase 3 |
| GAP 2 — Pending lifecycle | "All journals post immediately... no distinction" (old line 68) | **Stale claim.** pending/posted/cancelled transitions exist; the promised three-number balance endpoint does not (P1); lifecycle transitions unaudited (D7); cancelled-journal chain semantics broken (D1) | Phase 1 (+ P1 decision) |
| GAP 3 — Client statements | "No formal statement artifact" (old line 93) | **Stale claim.** Sealed statements exist (`statements.py`); regeneration hits the unique hash with an unhandled 500 (D6); running balance ordered by id not date (P3) | Phase 2 |
| GAP 4 — Bitemporal | No `as_recorded` reconstruction | Unbuilt, as before — stays optional | Optional lane |

Execution order with test-first gates: see "Recommended phased order" in
[docs/GAP-REGISTER.md](GAP-REGISTER.md) (Phases 1-4 + optional lane).

## Still out of scope (challenge boundaries, unchanged)

PSP/payment-rail integration; KYC/AML screening; multi-ledger /
multi-custodian architecture; event sourcing / CQRS; real-time webhooks
(old lines 116-122, carried forward). Negative client balances remain
allowed by the original challenge — holds guard reservations, withdrawals
are not balance-checked (`service.py:51-82`); the register records this so
it is not misread as a defect. Ops items (migrations, backups) are tracked
as O1/O2 in the register, not as scope commitments.
