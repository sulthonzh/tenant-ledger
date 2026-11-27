# Tenant Ledger — Ops & Monitoring

Runs the [tenant-ledger](https://github.com/sulthonzh/tenant-ledger) service
exactly as submitted (built from its repo, unmodified) inside a monitoring
stack that continuously proves every function works:

- **Synthetic E2E monitor** — the full ledger flow (partial-acceptance
  import, idempotent resend, transfer, as-of balance, summary, support-role
  checks, reversal, audit, export) executed on a schedule against a live
  instance, with exact money-math assertions, exposed as Prometheus metrics.
- **Blackbox probe** — `/health` availability and latency.
- **Log pipeline** — the service's structured mutation logs shipped to Loki
  and shown in Grafana (no application instrumentation needed).
- **Alert rules** — probe failure, any failed flow step, stale runs.
- **Grafana dashboard** — provisioned as code.

```
            ┌─────────────┐   metrics    ┌──────────────┐
            │ Prometheus  │◄─────────────│  Synthetic   │◄──┐
            │  + rules    │◄─────────────│  E2E monitor │   │ full flow
            └──────┬──────┘  blackbox    └──────────────┘   │
                   │         ┌──────────┐                   │
                   └────────►│  Ledger  │◄──────────────────┘
                   │         │ (frozen  │◄── data volume (keys, sqlite)
        ┌──────────┤         │  source) │
        ▼          │         └────┬─────┘
   ┌────────┐      │              │ stdout logs
   │ Grafana│◄─────┘        ┌─────▼────┐
   │ + Loki │◄──────────────│ Promtail │
   └────────┘               └──────────┘
```

## Run

```bash
cp .env.example .env          # set GRAFANA_ADMIN_PASSWORD
./scripts/fetch-ledger.sh     # clones the submission repo as ledger/
./scripts/deploy.sh           # ships to the engine host and starts the stack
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

The synthetic monitor runs as its own tenant (`ledger-synthetic`) with keys
issued directly into the ledger's database by a one-shot init job — the API
itself has no key-issuance endpoint by design. Monitoring traffic therefore
never mixes with real firms, and every run re-proves tenant isolation.

## Endpoints (on the engine host)

| Service | URL |
|---|---|
| **E2E simulator** | `:8220` — one button, live step-by-step trace of the full flow |
| Grafana | `:3300` (anonymous viewer; admin login for editing) |
| Prometheus | `:9190` (targets, alerts, rules) |
| Synthetic metrics | `:9101/metrics` |
| Ledger API | `:8100/docs` |

## The simulator

![E2E flow simulator — all 11 steps green](docs/simulator-e2e-final.png)

The simulator runs the same 11-step flow as the synthetic monitor, but on
demand and watchable: a FastAPI backend (which holds the API keys — they
never reach the browser) executes each step against the live ledger and
streams request/response traces to the page over Server-Sent Events. Every
run uses fresh client references, so the assertions stay exact. The
inter-step pause is presentation only; per-step durations are real.

## Notes

- The synthetic tenant accumulates a few rows per run (fresh client
  references each time, by design, so assertions stay strong). For
  long-running deployments prune old synthetic clients or lower the run
  frequency via `SYNTHETIC_INTERVAL`.
- The ledger is build-pinned to the frozen submission repo; this stack is
  the ops layer only and never modifies ledger source.
