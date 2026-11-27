# Ops & Monitoring (tenant-ledger-v2)

Runs the **v2 ledger from this repo** (built from the repo root, unmodified
by the stack) inside a monitoring layer that continuously proves every
function works:

- **Synthetic E2E monitor** — the full v2 flow (partial-acceptance import,
  idempotent resend, transfer, as-of balance, summary, support-role checks,
  reversal, audit, **hash-chain verification**) executed on a schedule
  against a live instance, with exact money-math assertions, exposed as
  Prometheus metrics.
- **Blackbox probe** — `/health` availability and latency.
- **Log pipeline** — the service's structured mutation logs shipped to Loki
  and shown in Grafana.
- **Alert rules** — probe failure, any failed flow step, stale runs.
- **Grafana dashboard** — provisioned as code.
- **E2E simulator** — one-button, browser-watchable trace of the same flow.

```
            ┌─────────────┐   metrics    ┌──────────────┐
            │ Prometheus  │◄─────────────│  Synthetic   │◄──┐
            │  + rules    │◄─────────────│  E2E monitor │   │ full flow
            └──────┬──────┘  blackbox    └──────────────┘   │
                   │         ┌──────────┐                   │
                   └────────►│  Ledger  │◄──────────────────┘
                   │         │  (this   │◄── data volume (keys, sqlite)
        ┌──────────┤         │  repo)   │
        ▼          │         └────┬─────┘
   ┌────────┐      │              │ stdout logs
   │ Grafana│◄─────┘        ┌─────▼────┐        ┌───────────┐
   │ + Loki │◄──────────────│ Promtail │◄───────│ Simulator │
   └────────┘               └──────────┘        │  (:8220)  │
                                               └───────────┘
```

## Run

```bash
cp ops/.env.example .env     # set GRAFANA_ADMIN_PASSWORD
ops/scripts/deploy.sh        # ships to the engine host and starts the stack
```

`deploy.sh` assumes an ssh host alias `svr1` with Docker — bind mounts must
resolve on the engine host, so compose runs there.

## What it proves, continuously

| Metric | Meaning |
|---|---|
| `ledger_e2e_step_success{step}` | last-run outcome of each of the 11 flow steps |
| `ledger_e2e_runs_total{result}` | cumulative successful / failed runs |
| `ledger_e2e_last_success_timestamp_seconds` | freshness of the last green run |
| `ledger_e2e_step_duration_seconds{step}` | per-step latency |
| `probe_success{job="ledger-health"}` | /health reachability |

Alerts: `LedgerHealthProbeFailing` (3m), `LedgerSyntheticStepFailed` (5m),
`LedgerSyntheticStale` (30m without a green run) — visible in Prometheus
`/alerts` and the Grafana dashboard.

The synthetic monitor and the simulator run in their own tenants
(`ledger-synthetic`, `ledger-simulator`) with keys issued directly into the
ledger's database by a one-shot init job — the API itself has no
key-issuance endpoint by design. Monitoring traffic never mixes with real
firms, and every run re-proves tenant isolation.

## Endpoints (on the engine host)

| Service | URL |
|---|---|
| **E2E simulator** | `:8220` — one button, live step-by-step trace of the full flow |
| Grafana | `:3300` (anonymous viewer; admin login for editing) |
| Prometheus | `:9190` (targets, alerts, rules) |
| Synthetic metrics | `:9101/metrics` |
| Ledger API | `:8100/docs` |

## Notes

- The synthetic tenant accumulates a few rows per run (fresh client
  references each time, by design, so assertions stay strong). For
  long-running deployments prune old synthetic clients or lower the run
  frequency via `SYNTHETIC_INTERVAL`.
- The ledger image is built from the repo root; this stack is the ops layer
  only and never modifies ledger source.
