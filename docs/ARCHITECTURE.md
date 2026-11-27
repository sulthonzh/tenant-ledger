# Architecture

Tenant Ledger v2 is a multi-tenant double-entry ledger: every client money
movement is a **balanced journal** (debits = credits, enforced by a database
trigger) over a per-currency **chart of accounts**, each journal is sealed
into a per-firm **hash chain** (tamper-evident), and the whole book is
provable via **trial-balance verification**.

## System overview

```mermaid
flowchart TB
    subgraph clients["Clients of the API"]
        ADV["Advisor\n(X-API-Key, read/write)"]
        SUP["Support\n(X-API-Key, read-only minimal view)"]
        MON["Ops stack\n(synthetic monitor, simulator)"]
    end

    subgraph service["tenant_ledger (FastAPI)"]
        AUTH["auth: X-API-Key -> TenantContext"]
        VAL["validation: reason codes, money parsing"]
        JRNL["journals: legs, hash chain, reversal"]
        HOLDS["holds: reserve / capture / cancel"]
        QRY["queries: balances, summaries, pages"]
        AUD["audit: same-transaction events"]
    end

    subgraph books["SQLite (WAL, BEGIN IMMEDIATE)"]
        ACCOUNTS[("account\nchart per (firm, code, currency)")]
        JOURNALS[("journal\nsealed: prev_hash + entry_hash")]
        POSTINGS[("posting\nlegs, direction, amount")]
        HOLDSDB[("hold\noperational state")]
        AUDITDB[("audit_log\nappend-only")]
        TRIGGERS["triggers\nbalance-to-zero, leg count,\nappend-only"]
    end

    ADV --> AUTH --> VAL --> JRNL
    SUP --> AUTH
    MON --> AUTH
    JRNL --> POSTINGS
    JRNL --> ACCOUNTS
    HOLDS --> HOLDSDB
    JRNL --> AUD --> AUDITDB
    POSTINGS --- TRIGGERS
    QRY --> POSTINGS
    QRY --> ACCOUNTS
```

## C4 Level 1 — Context

```mermaid
C4Context
    title Tenant Ledger v2 — System Context
    Person(advisor, "Advisor", "Records money movements and corrections for the firm's clients")
    Person(support, "Support staff", "Looks up a client's balances, nothing more")
    Person(compliance, "Compliance", "Walks the audit trail and verifies the hash chain")
    System(tl, "Tenant Ledger v2", "Multi-tenant double-entry ledger with tamper-evident journals")
    System_Ext(custodian, "Custodian / spreadsheets", "Bulk movement files arrive as import rows")
    System_Ext(ops, "Ops & monitoring stack", "Synthetic E2E monitor, simulator, Prometheus, Grafana")
    Rel(advisor, tl, "Imports, transfers, FX, holds, reversals", "HTTPS, X-API-Key")
    Rel(support, tl, "Client lookup, balances", "HTTPS, X-API-Key")
    Rel(compliance, tl, "Audit trail, verification", "HTTPS, X-API-Key")
    Rel(custodian, tl, "Movement rows", "via advisor imports")
    Rel(ops, tl, "Full flow on a schedule", "HTTPS, X-API-Key (own tenant)")
```

## C4 Level 2 — Container

```mermaid
C4Container
    title Tenant Ledger v2 — Containers
    Container_Boundary(c1, "tenant-ledger-v2 repository") {
        Container(api, "Ledger API", "FastAPI, SQLAlchemy 2.x", "Journals, holds, verification, audit")
        ContainerDb(db, "Ledger store", "SQLite (WAL)", "Accounts, journals, postings, holds, audit log")
        Container(synth, "Synthetic E2E monitor", "Python, Prometheus client", "Runs the full flow every interval; exposes metrics")
        Container(sim, "E2E simulator", "FastAPI + SSE page", "One-button, browser-watchable flow trace")
        Container(obs, "Observability", "Prometheus, Loki, Grafana, blackbox", "Metrics, logs, dashboards, alerts")
    }
    Rel(api, db, "SQLAlchemy, write-intent transactions")
    Rel(synth, api, "HTTPS, own tenant")
    Rel(sim, api, "HTTPS, own tenant")
    Rel(obs, synth, "Scrape metrics")
    Rel(obs, api, "Probe /health, ship logs")
```

## C4 Level 3 — Component

```mermaid
C4Component
    title Ledger API — Components
    Container_Boundary(api, "tenant_ledger") {
        Component(routers, "routers/", "FastAPI routers", "Thin HTTP layer; owns db.commit()")
        Component(auth, "auth.py", "", "X-API-Key -> TenantContext(firm, role); 404 isolation policy")
        Component(validation, "validation.py", "", "Row validation, reason codes, money/rate parsing")
        Component(journals, "journals.py", "", "Leg templates, sealed hash chain, reversal, verification")
        Component(accounts, "accounts.py", "", "Chart of accounts, per (firm, code, currency)")
        Component(holds, "holds.py", "", "Reserve / capture / cancel lifecycle")
        Component(queries, "queries.py", "", "Balances, summaries, journal pages")
        Component(audit, "audit.py", "", "Same-transaction audit events")
        Component(db, "db.py + models.py", "", "Engine recipe (WAL, BEGIN IMMEDIATE) and schema")
    }
    Rel(routers, auth, "tenant context")
    Rel(routers, validation, "validate rows")
    Rel(routers, journals, "create / reverse / verify")
    Rel(routers, holds, "hold lifecycle")
    Rel(routers, queries, "read models")
    Rel(journals, accounts, "resolve legs")
    Rel(journals, audit, "record events")
    Rel(holds, journals, "capture books a withdrawal")
    Rel(journals, db, "savepoint inserts")
```

## Data model (ER)

```mermaid
erDiagram
    FIRM ||--o{ API_KEY : issues
    FIRM ||--o{ ACCOUNT : owns
    FIRM ||--o{ JOURNAL : books
    FIRM ||--o{ HOLD : reserves
    FIRM ||--o{ AUDIT_EVENT : records
    ACCOUNT ||--o{ POSTING : receives
    JOURNAL ||--o{ POSTING : consists-of
    JOURNAL |o--o| JOURNAL : "reversal_of"
    HOLD |o--o| JOURNAL : "captured as"

    ACCOUNT {
        string firm_id FK
        string kind "client | custody | income | equity"
        string ref "client reference"
        string currency
        string code "client:C-001 | custody:default | income:fees | equity:fx"
    }
    JOURNAL {
        string firm_id FK
        string type "deposit|withdrawal|fee|transfer|fx_sell|fx_buy|reversal"
        string source "import|api|transfer|reversal|hold|fx"
        string currency
        string occurred_on
        int expected_legs
        string prev_hash "chain link"
        string entry_hash "sealed content hash"
        string dedupe_hash "idempotency arbiter"
        string fx_pair "links fx_sell/fx_buy"
        string fx_rate
    }
    POSTING {
        int journal_id FK
        int account_id FK
        string direction "debit | credit"
        int amount "positive minor units"
    }
    HOLD {
        string firm_id FK
        string client_ref
        string currency
        int amount
        string status "active | captured | cancelled"
        int journal_id FK "capture journal"
    }
```

## The chart of accounts and movement templates

The ledger is the firm's book of client money. Custody is debit-normal;
client liabilities, income, and FX equity are credit-normal — a positive
balance always means "more of what the account tracks".

| Movement | Debit | Credit |
|---|---|---|
| deposit to C | custody:default | client:C |
| withdrawal from C | client:C | custody:default |
| fee to C | client:C | income:fees |
| transfer A to B | client:A | client:B |
| FX: C sells USD, buys EUR | client:C:USD / equity:fx:USD | client:C:USD / equity:fx:USD (linked pair) |
| reversal | the original journal's legs, direction-swapped | |

FX is two linked journals sharing an `fx_pair`: the sell converts the
client's liability into the firm's FX position; the buy converts the firm's
position into a client liability. Custody is never touched — the cash does
not move, only whose books it sits on. A negative `equity:fx` balance is the
firm's live exposure in that currency.

## Sequence — bulk import (partial acceptance, idempotent)

```mermaid
sequenceDiagram
    participant A as Advisor
    participant R as POST /v1/imports
    participant V as validation
    participant J as journals
    participant DB as SQLite (BEGIN IMMEDIATE)

    A->>R: rows[] + X-API-Key
    R->>V: validate each row
    V-->>R: NormalizedRow | reasons[] (E_BAD_AMOUNT, ...)
    loop each valid row
        R->>J: legs + dedupe_hash
        J->>DB: SELECT chain head
        J->>J: entry_hash = sha256(prev | journal+legs)
        J->>DB: SAVEPOINT insert journal (sealed)
        J->>DB: insert legs
        DB-->>J: trigger: legs balance to zero at the final leg
        alt UNIQUE(firm, dedupe_hash) violated
            J-->>R: duplicate (rollback to savepoint)
        end
    end
    R->>DB: audit event + COMMIT
    R-->>A: {accepted, duplicates, rejected, per-row results}
```

## Sequence — FX exchange

```mermaid
sequenceDiagram
    participant A as Advisor
    participant R as POST /v1/fx-journals
    participant J as journals
    participant DB as SQLite

    A->>R: sell 100.00 USD, rate 0.9, buy EUR
    R->>R: buy_minor = round_half_up(10000 * 0.9) = 9000
    R->>J: create_fx_pair(...)
    J->>DB: journal 1 (fx_sell): DR client:USD 10000 / CR equity:fx:USD 10000
    J->>DB: journal 2 (fx_buy): DR equity:fx:EUR 9000 / CR client:EUR 9000
    Note over J,DB: both share fx_pair + fx_rate; both sealed into the chain
    R->>DB: audit "fx" + COMMIT
    R-->>A: pair, both journal ids, balances per currency
```

## Sequence — hold capture

```mermaid
sequenceDiagram
    participant A as Advisor
    participant R as POST /v1/holds/{id}/capture
    participant H as holds
    participant J as journals
    participant DB as SQLite

    Note over A,DB: earlier: hold created (available reduced, no journal)
    A->>R: capture
    R->>H: status must be active (else 409)
    H->>J: withdrawal legs, dedupe hold:firm:id
    J->>DB: sealed journal linked via hold_id
    H->>DB: hold -> captured, journal_id set
    R->>DB: audit "hold.capture" + COMMIT
    R-->>A: captured hold + journal
```

## Sequence — verification (tamper detection)

```mermaid
sequenceDiagram
    participant C as Compliance / Advisor
    participant R as GET /v1/verification
    participant DB as SQLite

    C->>R: X-API-Key
    R->>DB: journals ORDER BY id
    loop each journal
        R->>DB: legs + account codes
        R->>R: recompute sha256(prev | canonical)
        R->>R: prev link ok? hash ok? legs sum to 0? count == expected?
    end
    R->>DB: trial balance per currency
    R-->>C: {intact, chain_head, trial_balances: {USD: 0, EUR: 0}, failures[]}
    Note over C,DB: UPDATE/DELETE are blocked by triggers; forged INSERTs break the chain
```

## Invariants (all machine-checked)

1. **Per journal:** Σ(debits) − Σ(credits) = 0 — rejected by trigger at the
   final leg; re-provable at any time.
2. **Per currency:** trial balance is zero — `verify_chain` groups signed
   postings by account currency.
3. **Accounting identity:** per currency,
   `custody = Σ clients + Σ income + Σ equity` — asserted by the randomized
   workload test after 80 mixed operations.
4. **Append-only:** journal, posting, and audit_log reject UPDATE/DELETE at
   the database level.
5. **Chain integrity:** every journal's `entry_hash` covers its full content
   including legs; any mutation or forged insert breaks recomputation.

## Transaction recipe

SQLite runs with WAL, `busy_timeout=5000`, and SQLAlchemy-managed
transactions whose BEGIN is emitted as `BEGIN IMMEDIATE` (write intent):
concurrent writers serialize at BEGIN instead of failing at read-snapshot
upgrade, and per-row import inserts ride savepoints so one bad row cannot
roll back the batch. Mutation paths commit once, in the router, with their
audit event inside the same transaction.
