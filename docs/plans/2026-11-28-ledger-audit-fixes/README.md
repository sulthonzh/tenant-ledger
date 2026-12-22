# Tenant Ledger - Audit Fixes: Proposed Specs & Implementation Plans

> **Status: PROPOSED — NOT APPROVED.** Nothing in this directory is
> implemented, committed, or approved. Every design choice is marked
> `CHOICE-nn` and requires user sign-off. This is a documentation-only
> deliverable: no runtime code, no deployment, no commits to the frozen
> sibling repo `tenant-ledger-v1-archive`.

**For agentic workers:** REQUIRED SUB-SKILL — use superpowers:subagent-driven-development
(recommended) or superpowers:executing-plans to implement a phase task-by-task,
ONLY after the user approves choices and the approval gates in the Gate
Register pass. Steps use checkbox (`- [ ]`) syntax for tracking.

## Provenance

- User request (2026-11-28, repeated): deep-research real-world client-money
  ledgers, compare with tenant-ledger, list gaps/missings with evidence,
  write specifications into implementation plans; re-sharpen existing docs.
- Produced by the prometheus planning session against working tree commit
  `4e4475f`; citations parent-verified against the same tree.
- Research dossier: `docs/research/2026-11-28-real-world-ledger-practices.md`
  (primary sources, R1-R30 requirements, [SRC]/[REPO]/[OURS] provenance labels).
- Verified gap matrix: `docs/GAP-REGISTER.md` (D1-D9 defects, P1-P3 partials,
  O1-O3 optional).
- Re-sharped comparison: `docs/GAP-ANALYSIS.md` (rewritten; GAPs 1-3 are
  implemented, not absent).
- Fresh container baseline: `bash docs/tl-test.sh` -> 65 passed, 8.55s
  (parent-run 2026-11-28; suite green proves the run, not defect absence).

## File map

| File | Content |
|---|---|
| `phase-1-integrity.md` | Chain walk, reversal guard, lifecycle audit, read-model parity (complete code, TDD) |
| `phase-2-statements.md` | Chronological order, deterministic hash inputs, same-content replay, honest seal, artifact triggers |
| `phase-3-reconciliation.md` | Explicit scope, per-currency direction-aware variance, no greedy match, client-leg amounts, import identity, evidence immutability |
| `phase-4-persistence-ops.md` | Versioned migrations (hash-preserving trigger v2), backup/restore runbook, simulator lock fix |
| `phase-5-optional-extensions.md` | UNAPPROVED extensions (bitemporal, MT availability, optimistic locks, quote lifecycle, byte-identical retries) |

## Existing-doc update map (re-sharpen, do not duplicate)

| Existing doc | Update (lands with the phase that lands the behavior) |
|---|---|
| `docs/GAP-ANALYSIS.md` | Status header; endpoint drift fix (`GAP-ANALYSIS.md:50-51` says `POST /v1/reconciliation-runs`; actual route is `POST /v1/statements/{id}/reconcile`, `routers/reconciliation.py:37`) — Phase 1, Task 6 |
| `docs/DESIGN.md` | Read-model populations, availability contract, pending-is-immutable-draft, FX rate convention, statement snapshot + honest seal, replay semantics, exact-match recon + clean predicate, dedupe contracts — Phases 1-3 doc tasks |
| `docs/ARCHITECTURE.md` | Audit coverage incl. post/cancel; walk population vs trial population; ops links to backup runbook — Phases 1 and 4 |
| `docs/research/...` dossier | Unchanged; this README cross-references R1-R30 |
| `README.md` | Optional: extend "every transition audited" once Phase 1 Task 3 lands |

Frozen v1 repo (`tenant-ledger-v1-archive`): untouched - hard rule.

## Design-choice register — ALL UNAPPROVED, recommendations only

| ID | Choice | Recommended | Alternatives |
|---|---|---|---|
| CHOICE-01 | Where post/cancel audit lives | Domain functions in `journals.py` (matches `reverse_journal` audit at `journals.py:203-205`) | Audit call in router (matches `routers/holds.py:51,63,74`) |
| CHOICE-02 | `verify_chain` walk population | Walk ALL chained journals (posted+pending+cancelled); trial stays posted-only. Forced: excluding cancelled from linkage would require re-hashing successors — prohibited | None viable without hash change |
| CHOICE-03 | Statement regeneration semantics | Identical sealed content -> return existing artifact, 200, no new row, no new audit event | 409 conflict with existing id |
| CHOICE-04 | Chain-seal claim | Docs-only honesty rewording now; optional `chain_intact_at_generation` column deferred to Phase 4 | Add verified-at-generation field now (pulls Phase 4 forward) |
| CHOICE-05 | `journal_page` / `journal_count` population | Listings show ALL statuses (status field in response); money aggregates posted-only. Documented | Posted-only listings (hides in-flight items) |
| CHOICE-06 | Availability contract | PRESERVE legacy `available_cents = posted - active holds`; holds are the only reservation mechanism; optional additive `pending_in_cents` / `pending_out_cents` | MT-style direction-aware availability (breaking; needs field versioning) |
| CHOICE-07 | Recon default population | Period defaults to statement-line min/max (documented); `include_types` defaults to deposit/withdrawal/fee — transfers EXCLUDED (custody-population default; client-subledger mode opt-in) | Transfers included by default |
| CHOICE-08 | `variance_minor` legacy field | Keep old mixed-currency formula, mark deprecated; add additive `variance_by_currency` | Redefine `variance_minor` (breaking) |
| CHOICE-09 | Statement import identity | Content-identity: sha256 over canonical `(source_label, sorted validated lines)` in new `statement.content_hash`, `UNIQUE(firm_id, content_hash)`; identical re-import returns the existing statement | Client-supplied idempotency key; docs-only |
| CHOICE-10 | `statement_line` immutability | Column-scoped UPDATE guard: block every column EXCEPT `matched_journal_id` (legitimately re-pointed per run, `reconciliation.py:178`) | Move projection out of `statement_line`; drop the column later |
| CHOICE-11 | Migration version marker | `PRAGMA user_version` (SQLite-native) | `schema_migration` table |
| CHOICE-12 | Reversal of hold-capture journals (`source="hold"`) | Not-defect-today: allow + document; optional guard in Phase 5 | Block with 400 |

No overdraft constraint anywhere (parent ruling; withdrawals book against
empty balances today — `service.py:51-82` has no balance check — and that stays).

## Auditor-mistake register (encoded as tests, never as claims)

| Mistake to avoid | Where encoded |
|---|---|
| "Cancelling a journal immediately breaks verification" | `test_cancelled_journal_mid_chain_keeps_verification_intact` (only the surviving successor flags) PLUS `test_cancelled_tail_journal_does_not_flag` (tail stays intact) |
| "Re-import doubles variance within a run" | Phase 3 Task 5 framing + test: two reconcile calls on one statement produce independent runs; re-import creates separate records, never duplicate lines within a statement |
| "Receiver transfer lines must match" | Phase 3 Task 1 scope contract: receiver-side matching only in `include_types=["transfer"]` (client-subledger population); custody default excludes transfers |

## Full finding disposition (every substantive finding has a disposition)

| Finding | Disposition | Where |
|---|---|---|
| R1 one-account-per-journal | not-defect (constraint `models.py:105`, test `test_db.py:110`) + doc line | Phase 1 Task 6 |
| R2 cross-tenant collisions | covered (`test_isolation.py`) | none |
| R3 recon firm-scoping | covered (`test_gap_impl.py:107-123`) | none |
| R4 retry -> 409 + duplicate rows | covered (`test_api.py:55-63`) + doc contract | Phase 1 Task 6 |
| R5 ik-reuse-different-payload | documented choice (current 409) | Phase 2 docs; Stripe-style error = Phase 5 |
| R6 dedupe keys never expire | docs | Phase 2 docs |
| R7 identical unsigned movements dedupe | by-design + regression pin | Phase 1 Task 5 |
| R8 trigger set differs from canonical set | FIX (hash-preserving trigger v2) | Phase 4 Task 1 |
| R9 walk vs chain population | FIX (walk all statuses) | Phase 1 Task 1 |
| R10 post/cancel unaudited | FIX | Phase 1 Task 3 |
| R11 pending = immutable draft | not-defect (no PATCH path) + docs | Phase 1 Task 6 |
| R12 availability contract | design choice, legacy preserved (CHOICE-06) | Phase 2 docs |
| R13 read-model populations | FIX + docs | Phase 1 Tasks 4/6 |
| R14 backdated vs stored artifact | by-design + pin | Phase 2 |
| R15 variance per currency | FIX | Phase 3 Task 2 |
| R16 explicit scope/period | FIX | Phase 3 Task 1 |
| R17 client-leg amount | FIX | Phase 3 Task 4 |
| R18 signed residual + clean | FIX (clean = residual AND counts) | Phase 3 Task 2 |
| R19 exact-match semantics + tolerance/PIT | docs now; tolerance/PIT = Phase 5 | Phase 3 docs |
| R20 append-only on statement/recon tables | FIX (scoped; `matched_journal_id` stays mutable) | Phase 2 Task 5, Phase 3 Task 6, Phase 4 rollout |
| R21 regeneration semantics | FIX (replay, CHOICE-03) | Phase 2 Task 4 |
| R22 snapshot semantics | docs + pin | Phase 2 |
| R23 FX rate convention | docs | Phase 1 Task 6 / Phase 2 docs; major-unit API = Phase 5 |
| R24 rounding table + zero-reject | regression pins | Phase 1 Task 5 |
| R25 FX pair atomicity | covered-by-design; pin | Phase 1 Task 5 |
| R26 concurrent duplicate writers | covered by design (BEGIN IMMEDIATE + constraint) | none new |
| R27 held-read/checkpoint caveat | ops doc note | Phase 4 Task 2 |
| R28-R30 backup/restore/migration | FIX | Phase 4 Tasks 1-2 |
| Reverse pending/cancelled originals | FIX (confirmed missing guard) | Phase 1 Task 2 |
| Statement 500 on identical regeneration | FIX | Phase 2 Task 4 |
| Statement order by id, not chronological | FIX | Phase 2 Task 1 |
| Currency list order not contractual | FIX (explicit ORDER BY) | Phase 2 Task 2 |
| Overclaiming "proves consistency" | FIX (honest wording) | Phase 2 Task 3 |
| Simulator stale-lock NameError | FIX | Phase 4 Task 3 |
| Reversal of hold-capture journals | not-defect-today, optional guard | Phase 5 (CHOICE-12) |
| No overdraft constraint | by-design (parent ruling) | Phase 1 Task 6 doc line |

## Gate register (REQUIRED before any implementation)

1. **Pre-implementation gate:** read-only `gpt-planner` (GLM-5.4, isolated
   context, MCP-free) reviews each phase before that phase starts.
   Critical/high findings block.
2. **Post-verification gate:** read-only `gpt-reviewer` (GLM-5.4) reviews each
   phase's diff after its suite is green. Critical/high findings block.
3. **Gate tooling status (updated 2026-11-28):** the runner wrapper is
   VERIFIED live at
   `/Users/sulthonzh/Data/projects/quadbyte/platform/opencode/tools/lib/gpt-gate-runner-wrapper.mjs`
   (parent read). The first START attempt was rejected with
   `timeoutMs must be finite in [5000, 1200000], got 2000` — root cause: the
   parent's params file set `killGraceMs: 2000`, which the worker validates
   against the SAME [5000, 1200000] range (the error message mislabels the
   field). That was a parent params error, not tooling loss; corrected
   dispatches ran with killGraceMs 15000.
4. **Review history (2026-11-28):** review 1 BLOCK — 5 high findings, all
   remediated (two unreachable plan tests, two false statements in the gap
   register, phases 2-4 contracts without implementation code). Review 2
   BLOCK — 2 high findings, both remediated (period-scoping test seed,
   missing Firm FK seed); the reviewer confirmed those fixes sound. Review
   3: worker terminated (transient) -> single sanctioned retry returned a
   MALFORMED envelope — the verdict text carried a substantive BLOCK
   (two more high findings) but its first line was not PASS/BLOCK, so the
   envelope could not be parsed as a verdict. Open items from that run:
   finding 1 ("apply_migrations nests engine.begin() blocks") is contested
   by direct file evidence (phase-4 lines 362-364: the outer with closes
   before the loop; transactions are sequential — the same engine.begin()
   pattern _create_triggers uses today, exercised by the 65-test suite on
   every fixture); finding 2 was truncated and is unrecoverable (raw dir
   cleaned per the runner's retention policy).
5. **User decision (2026-11-28):** accept this document set as PROPOSED
   with the review-3 outcome recorded as open items. The malformed verdict
   does NOT constitute gate approval: every task below already requires
   executor-time RED verification (expected failures confirmed before
   implementation), and each phase requires the pre-implementation gate
   (item 1) before any code change. No phase has started.
4. Safety gates before each "done" claim:
   `bash ~/.config/opencode/bin/safety-gates.sh`.

## Verification and rollback summary

- All test execution is container-only: `bash docs/tl-test.sh [args]`
  (rsync -> svr1 docker -> pytest).
- Baseline: 65 passed / 8.55s. Expected after Phase 1: 76 passed.
- Old-record guarantees: no task changes `_canonical`/`_entry_hash`/dedupe
  formulas; DDL is additive columns + triggers, versioned for live DBs
  (Phase 4 Task 1) and created by `create_all`/`init_db` for fresh ones.
- Rollback: every task is one micro-commit, `git revert <sha>`; risky steps
  carry per-migration reverse SQL.
- Must-nots honored: no frozen-v1 edits; no optimistic locks, quote
  lifecycle, or byte-identical retry replay universalized (all quarantined in
  Phase 5); no overdraft constraint; no silent MT availability adoption; no
  unversioned canonical-hash/idempotency change.
