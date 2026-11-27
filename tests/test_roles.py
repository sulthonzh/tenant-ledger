from factories import make_row


def test_missing_or_unknown_key_is_401(ledger):
    saved = dict(ledger.client.headers)
    ledger.client.headers.pop("X-API-Key", None)
    try:
        resp = ledger.client.get("/v1/accounts")
    finally:
        ledger.client.headers.update(saved)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"
    resp = ledger.client.get("/v1/accounts",
                             headers={"X-API-Key": "tlk_bogus"})
    assert resp.status_code == 401


def test_support_cannot_write(ledger):
    ledger.client.post("/v1/imports", json={"rows": [make_row("C-001")]})
    support = {"X-API-Key": ledger.support_key}
    assert ledger.client.post(
        "/v1/imports", headers=support,
        json={"rows": [make_row("C-002")]}).status_code == 403
    assert ledger.client.post(
        "/v1/journals", headers=support,
        json=make_row("C-002")).status_code == 403
    assert ledger.client.post(
        "/v1/transfers", headers=support, json={
            "from_ref": "C-001", "to_ref": "C-001", "amount": 1,
            "currency": "USD", "occurred_on": "2026-01-15"}).status_code == 403
    assert ledger.client.post(
        "/v1/holds", headers=support, json={
            "client_ref": "C-001", "amount": 1,
            "currency": "USD"}).status_code == 403


def test_support_sees_a_minimal_client_view(ledger):
    ledger.client.post("/v1/imports", json={"rows": [make_row("C-001")]})
    support = {"X-API-Key": ledger.support_key}
    resp = ledger.client.get("/v1/clients/C-001", headers=support)
    assert resp.status_code == 200
    assert set(resp.json()) == {"ref", "created_at", "balances"}
    advisor = ledger.client.get("/v1/clients/C-001")
    assert set(advisor.json()) == {"ref", "created_at", "balances",
                                   "journal_count"}


def test_support_reads_balances_but_not_history_or_admin_views(ledger):
    ledger.client.post("/v1/imports", json={"rows": [make_row("C-001")]})
    support = {"X-API-Key": ledger.support_key}
    assert ledger.client.get(
        "/v1/clients/C-001/balance", headers=support).status_code == 200
    assert ledger.client.get(
        "/v1/clients/C-001/journals", headers=support).status_code == 403
    assert ledger.client.get(
        "/v1/audit", headers=support).status_code == 403
    assert ledger.client.get(
        "/v1/accounts", headers=support).status_code == 403
    assert ledger.client.get(
        "/v1/verification", headers=support).status_code == 403
    assert ledger.client.get(
        "/v1/holds", headers=support).status_code == 403
    assert ledger.client.get(
        "/v1/clients", headers=support).status_code == 403
