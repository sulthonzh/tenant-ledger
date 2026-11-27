from factories import make_row


def test_cross_firm_lookups_are_404(ledger):
    ledger.client.post("/v1/imports", json={"rows": [make_row("C-001")]})
    other = {"X-API-Key": ledger.other_key}
    for path in ("/v1/clients/C-001", "/v1/clients/C-001/balance",
                 "/v1/clients/C-001/journals", "/v1/clients/C-001/summary"):
        resp = ledger.client.get(path, headers=other)
        assert resp.status_code == 404, path
        assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_cross_firm_transfer_reverse_and_hold_are_404(ledger):
    ledger.client.post("/v1/imports", json={"rows": [
        make_row("C-001"), make_row("C-002", amount=5.0)]})
    other = {"X-API-Key": ledger.other_key}
    resp = ledger.client.post("/v1/transfers", headers=other, json={
        "from_ref": "C-001", "to_ref": "C-002", "amount": 1.0,
        "currency": "USD", "occurred_on": "2026-02-01"})
    assert resp.status_code == 404
    journal_id = ledger.client.get(
        "/v1/clients/C-001/journals").json()["journals"][0]["id"]
    resp = ledger.client.post(f"/v1/journals/{journal_id}/reverse",
                              headers=other, json={})
    assert resp.status_code == 404
    resp = ledger.client.post("/v1/holds", headers=other, json={
        "client_ref": "C-001", "amount": 1.0, "currency": "USD"})
    assert resp.status_code == 404


def test_same_client_ref_coexists_in_two_firms(ledger):
    ledger.client.post("/v1/imports", json={"rows": [
        make_row("C-001", amount=100.0)]})
    other = {"X-API-Key": ledger.other_key}
    resp = ledger.client.post("/v1/imports", headers=other, json={
        "rows": [make_row("C-001", amount=50.0)]})
    assert resp.json()["accepted"] == 1
    own = ledger.client.get("/v1/clients/C-001/balance").json()["balances"]
    theirs = ledger.client.get(
        "/v1/clients/C-001/balance", headers=other).json()["balances"]
    assert own[0]["balance_cents"] == 10000
    assert theirs[0]["balance_cents"] == 5000


def test_verification_is_firm_scoped(ledger):
    ledger.client.post("/v1/imports", json={"rows": [make_row("C-001")]})
    other = {"X-API-Key": ledger.other_key}
    ledger.client.post("/v1/imports", headers=other, json={
        "rows": [make_row("X-001", amount=10.0)]})
    own = ledger.client.get("/v1/verification").json()
    theirs = ledger.client.get("/v1/verification", headers=other).json()
    assert own["intact"] is True and own["journals"] == 1
    assert theirs["intact"] is True and theirs["journals"] == 1
    assert own["chain_head"] != theirs["chain_head"]
