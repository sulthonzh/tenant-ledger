# Tenant Ledger

[![CI](https://github.com/sulthonzh/tenant-ledger/actions/workflows/ci.yml/badge.svg)](https://github.com/sulthonzh/tenant-ledger/actions/workflows/ci.yml)

Multi-tenant double-entry money-movement ledger: every client movement is a
balanced journal (debits = credits) over a chart of accounts, entries are
hash-chained per firm (tamper-evident), the trial balance is provably zero,
and funds can be reserved with holds. Evolution of
the archived first-generation tenant-ledger-v1 - same domain,
same API shape, much stronger core. See
[docs/DESIGN.md](docs/DESIGN.md) and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (mermaid overview, C4 model,
sequence diagrams, ER).

**Guarantees**
- **Double-entry, enforced by the database** — a trigger rejects any journal whose legs don't balance to zero (and any leg beyond the journal's expected count); the service cannot create an unbalanced entry even by bug.
- **Tamper-evident hash chain** — each journal is sealed with `sha256(prev_hash | journal + legs)`; `GET /v1/verification` walks the chain, re-verifies every journal, and asserts the trial balance. UPDATE/DELETE are physically blocked by triggers; forged inserts break the chain.
- **Trial balance invariant** — summing signed postings over all accounts is zero after any workload, provable at any time.
- **Holds** — reserve funds (available = balance − held), capture books a withdrawal journal linked to the hold, cancel releases; every transition audited.
- Idempotent imports (constraint-arbiterated dedupe, machine-readable reason codes), tenant isolation via 404, integer minor units per currency (JPY handled), least-privilege roles, append-only audit trail written in the same transaction as every mutation.

## Run

```bash
pip install -r requirements-dev.txt
uvicorn tenant_ledger.main:app
pytest
```

API documentation: http://localhost:8000/docs

## Provision a firm

Firms and API keys are issued out-of-band; keys are stored hashed and shown once.

```bash
python -m tenant_ledger provision "Acme Advisory" --support
```

Authenticate every request with the `X-API-Key` header.

## The chart of accounts

The ledger is the firm's book of client money: `custody:default` (asset),
`client:<ref>` (liability per client), `income:fees`.

| Movement | Debit | Credit |
|---|---|---|
| deposit to C | custody:default | client:C |
| withdrawal from C | client:C | custody:default |
| fee to C | client:C | income:fees |
| transfer A to B | client:A | client:B |
| reversal | the original journal's legs, direction-swapped | |

## API overview

| Method | Path | Role | Purpose |
|---|---|---|---|
| POST | /v1/imports | advisor | bulk movement import → journals, per-row results |
| GET | /v1/clients | advisor | client directory (paged) |
| GET | /v1/clients/{ref} | advisor, support | overview (support: minimal shape) |
| GET | /v1/clients/{ref}/balance?as_of= | advisor, support | balance / held / available per currency |
| GET | /v1/clients/{ref}/summary?from=&to= | advisor | monthly inflow/outflow/fee/net |
| GET | /v1/clients/{ref}/journals | advisor | journal history **with legs** |
| POST | /v1/journals | advisor | single movement (deposit/withdrawal/fee) |
| POST | /v1/journals/{id}/reverse | advisor | reversal journal |
| POST | /v1/transfers | advisor | one journal: debit sender, credit receiver |
| POST | /v1/fx-journals | advisor | cross-currency exchange (linked journal pair, firm FX equity) |
| POST | /v1/holds | advisor | reserve funds |
| POST | /v1/holds/{id}/capture | advisor | book the reserved withdrawal |
| POST | /v1/holds/{id}/cancel | advisor | release the reservation |
| GET | /v1/holds | advisor | list holds (filter by client/status) |
| GET | /v1/accounts | advisor | chart of accounts with balances |
| GET | /v1/verification | advisor | hash-chain walk + trial balance |
| GET | /v1/audit | advisor | audit trail (paged) |

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| DATABASE_URL | sqlite:///./tenant_ledger.db | SQLAlchemy URL |
| LOG_LEVEL | INFO | logging level |

## Known limitations (by design)

- One currency per journal; cross-currency movements need explicit FX
  entries (next step).
- The hash chain detects tampering but cannot stop an attacker with full DB
  access from recomputing the whole chain; non-repudiation needs external
  anchoring of the head hash.
- Reversals of journals tied to active holds are not special-cased; capture
  or cancel the hold first.

## Ops & monitoring

[ops/](ops/) contains the full monitoring stack for this service: a
synthetic E2E monitor that runs the whole flow every few minutes (including
hash-chain verification), blackbox probes, Loki log shipping, Grafana
dashboards, alert rules, and a browser-watchable E2E simulator. Run it with
`ops/scripts/deploy.sh` — see [ops/README.md](ops/README.md).
