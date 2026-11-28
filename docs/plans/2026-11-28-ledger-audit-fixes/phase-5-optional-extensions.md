# Phase 5 — Optional Extensions (DISTINCTLY UNAPPROVED)

> **Status: UNAPPROVED — DO NOT IMPLEMENT without explicit user sign-off.**
> None of these are required by the original challenge or by the verified
> defect register. Each is a design choice with legitimate alternatives;
> vendor conventions must not be universalized into requirements.

| Extension | Sketch | Why deferred |
|---|---|---|
| Bitemporal `as_recorded=` query (GAP 4, dossier R-bitemporal) | `created_at`-bounded reconstruction alongside `as_of` | Infrastructure; additive later |
| Currency-correct export | Statement export converting per-currency balances to a reporting currency | Needs an FX valuation policy first |
| FX enhancements | Quote object with expiry; major-unit quote conversion as an explicit API change; mid-market capture | Caller-supplied rate is the documented contract; changes are API-breaking |
| MT-style direction-aware `available_balance` | `posted + pending_in - pending_out - holds` | Would change `available_cents` semantics — requires field versioning (CHOICE-06 rejected alternative) |
| Optimistic `lock_version` / conditional writes | MT compare-and-set | SQLite BEGIN IMMEDIATE already serializes writers; do not universalize |
| Stripe-style byte-identical retry replay | Saved response keyed by idempotency key | Different contract than identity-dedupe; do not universalize |
| Reversal guard for hold-capture journals | 400 on reversing `source="hold"` journals | CHOICE-12: not-defect-today, documented |
| Recon tolerance / per-source PIT | Configurable integer tolerances, source cut-off alignment | Formance-style; overkill at current scale |
| External chain-head anchoring | Periodic notarization of the head hash | DESIGN.md "next step" item |
| Simulator single-flight generation counter | Replace force-release lock with owner-checked generation release | Ops hardening beyond the Phase 4 crash fix |

Each of these, if ever picked, gets its own spec with an
"Alternatives rejected" section before any plan is written from it.
