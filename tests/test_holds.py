from factories import make_row


def _seed(ledger, amount=10000):
    resp = ledger.client.post("/v1/imports", json={"rows": [
        make_row("C-001", amount=100.0)]})
    assert resp.status_code == 200


def test_hold_reserves_available_not_balance(ledger):
    _seed(ledger)
    resp = ledger.client.post("/v1/holds", json={
        "client_ref": "C-001", "amount": 40.0, "currency": "USD"})
    assert resp.status_code == 200
    hold = resp.json()
    assert hold["status"] == "active"
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"] == [{"currency": "USD", "balance_cents": 10000,
                                    "held_cents": 4000,
                                    "available_cents": 6000}]


def test_hold_beyond_available_funds_is_rejected(ledger):
    _seed(ledger)
    resp = ledger.client.post("/v1/holds", json={
        "client_ref": "C-001", "amount": 200.0, "currency": "USD"})
    assert resp.status_code == 400
    assert resp.json()["error"]["reasons"][0]["code"] == "E_INSUFFICIENT_FUNDS"


def test_hold_on_unknown_client_is_404(ledger):
    resp = ledger.client.post("/v1/holds", json={
        "client_ref": "GHOST", "amount": 1.0, "currency": "USD"})
    assert resp.status_code == 404


def test_capture_books_the_reserved_withdrawal(ledger):
    _seed(ledger)
    hold = ledger.client.post("/v1/holds", json={
        "client_ref": "C-001", "amount": 40.0,
        "currency": "USD"}).json()
    resp = ledger.client.post(f"/v1/holds/{hold['id']}/capture", json={})
    assert resp.status_code == 200
    captured = resp.json()
    assert captured["status"] == "captured"
    assert captured["journal_id"]
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"] == [{"currency": "USD", "balance_cents": 6000,
                                    "held_cents": 0,
                                    "available_cents": 6000}]
    journals = ledger.client.get("/v1/clients/C-001/journals").json()[
        "journals"]
    capture_journal = [j for j in journals
                       if j.get("hold_id") == hold["id"]][0]
    assert capture_journal["type"] == "withdrawal"
    assert capture_journal["source"] == "hold"
    assert ledger.client.get("/v1/verification").json()["intact"] is True


def test_double_capture_conflicts(ledger):
    _seed(ledger)
    hold = ledger.client.post("/v1/holds", json={
        "client_ref": "C-001", "amount": 40.0,
        "currency": "USD"}).json()
    assert ledger.client.post(
        f"/v1/holds/{hold['id']}/capture", json={}).status_code == 200
    resp = ledger.client.post(f"/v1/holds/{hold['id']}/capture", json={})
    assert resp.status_code == 409


def test_cancel_releases_the_reservation(ledger):
    _seed(ledger)
    hold = ledger.client.post("/v1/holds", json={
        "client_ref": "C-001", "amount": 40.0,
        "currency": "USD"}).json()
    resp = ledger.client.post(f"/v1/holds/{hold['id']}/cancel", json={})
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"][0]["available_cents"] == 10000
    resp = ledger.client.post(f"/v1/holds/{hold['id']}/capture", json={})
    assert resp.status_code == 409


def test_holds_list_filters_by_client_and_status(ledger):
    _seed(ledger)
    ledger.client.post("/v1/holds", json={
        "client_ref": "C-001", "amount": 10.0, "currency": "USD"})
    active = ledger.client.get("/v1/holds", params={
        "client_ref": "C-001", "status": "active"}).json()
    assert len(active["holds"]) == 1
    assert active["holds"][0]["status"] == "active"
