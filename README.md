# Tenant Ledger v2

Multi-tenant double-entry money-movement ledger: every client movement is a
balanced journal (debits = credits) over a chart of accounts, entries are
hash-chained per firm (tamper-evident), the trial balance is provably zero,
and funds can be reserved with holds. See [docs/DESIGN.md](docs/DESIGN.md).

## Run

```bash
pip install -r requirements-dev.txt
uvicorn tenant_ledger.main:app
pytest
```

API documentation: http://localhost:8000/docs
