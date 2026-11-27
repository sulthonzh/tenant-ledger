from factories import make_row


def _deposit(ledger, ref="C-001", amount=100.0, currency="USD"):
    resp = ledger.client.post("/v1/imports", json={"rows": [
        make_row(ref, amount=amount, currency=currency)]})
    assert resp.status_code == 200


def _fx(ledger, **extra):
    body = {"client_ref": "C-001", "sell_currency": "USD",
            "sell_amount": 100.0, "buy_currency": "EUR", "rate": 0.9,
            "occurred_on": "2026-02-01"}
    body.update(extra)
    return ledger.client.post("/v1/fx-journals", json=body)


def test_fx_exchanges_currency_with_linked_journals(ledger):
    _deposit(ledger)
    resp = _fx(ledger)
    assert resp.status_code == 200
    body = resp.json()
    assert body["sell_amount_minor"] == 10000
    assert body["buy_amount_minor"] == 9000
    assert body["sell_balance_minor"] == 0
    assert body["buy_balance_minor"] == 9000
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    by_ccy = {row["currency"]: row["balance_cents"]
              for row in balance["balances"]}
    assert by_ccy == {"USD": 0, "EUR": 9000}

    journals = ledger.client.get("/v1/clients/C-001/journals").json()[
        "journals"]
    fx_journals = [j for j in journals if j["type"].startswith("fx_")]
    assert [j["type"] for j in fx_journals] == ["fx_buy", "fx_sell"]
    assert {j["fx_pair"] for j in fx_journals} == {body["fx_pair"]}
    assert {j["fx_rate"] for j in fx_journals} == {"0.9"}
    sell = [j for j in fx_journals if j["type"] == "fx_sell"][0]
    assert {(leg["account"], leg["direction"]) for leg in sell["legs"]} == {
        ("client:C-001", "debit"), ("equity:fx", "credit")}
    buy = [j for j in fx_journals if j["type"] == "fx_buy"][0]
    assert {(leg["account"], leg["direction"]) for leg in buy["legs"]} == {
        ("equity:fx", "debit"), ("client:C-001", "credit")}

    accounts = ledger.client.get("/v1/accounts").json()
    by_pair = {(a["code"], a["currency"]): a for a in accounts}
    assert by_pair[("custody:default", "USD")]["balance_cents"] == 10000
    assert by_pair[("equity:fx", "USD")]["balance_cents"] == 10000
    assert by_pair[("equity:fx", "EUR")]["balance_cents"] == -9000
    assert ("custody:default", "EUR") not in by_pair

    report = ledger.client.get("/v1/verification").json()
    assert report["intact"] is True
    assert report["trial_balances"] == {"EUR": 0, "USD": 0}


def test_fx_rounding_is_half_up(ledger):
    _deposit(ledger, amount=33.33)
    resp = _fx(ledger, rate=0.9234, sell_amount=33.33)
    body = resp.json()
    # 3333 minor units * 0.9234 = 3078.2322 -> 3078 minor units
    assert body["sell_amount_minor"] == 3333
    assert body["buy_amount_minor"] == 3078


def test_fx_same_currency_is_rejected(ledger):
    _deposit(ledger)
    resp = _fx(ledger, buy_currency="USD")
    assert resp.status_code == 400
    assert resp.json()["error"]["reasons"][0]["code"] == "E_SAME_CURRENCY"


def test_fx_bad_rate_is_rejected(ledger):
    _deposit(ledger)
    resp = _fx(ledger, rate=-0.9)
    assert resp.status_code == 400
    assert resp.json()["error"]["reasons"][0]["code"] == "E_BAD_RATE"
    resp = _fx(ledger, rate=0.123456789)
    assert resp.status_code == 400


def test_fx_unknown_client_is_404(ledger):
    resp = _fx(ledger, client_ref="GHOST")
    assert resp.status_code == 404


def test_fx_resend_conflicts(ledger):
    _deposit(ledger)
    assert _fx(ledger).status_code == 200
    resp = _fx(ledger)
    assert resp.status_code == 409
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    by_ccy = {row["currency"]: row["balance_cents"]
              for row in balance["balances"]}
    assert by_ccy == {"USD": 0, "EUR": 9000}


def test_fx_support_role_is_forbidden(ledger):
    _deposit(ledger)
    resp = ledger.client.post(
        "/v1/fx-journals", headers={"X-API-Key": ledger.support_key},
        json={"client_ref": "C-001", "sell_currency": "USD",
              "sell_amount": 100.0, "buy_currency": "EUR", "rate": 0.9,
              "occurred_on": "2026-02-01"})
    assert resp.status_code == 403
