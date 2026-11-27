from factories import make_row


def _import(ledger, rows):
    resp = ledger.client.post("/v1/imports", json={"rows": rows})
    assert resp.status_code == 200
    return resp.json()


def test_import_creates_balanced_journals(ledger):
    body = _import(ledger, [make_row("C-001", amount=100.25)])
    assert (body["accepted"], body["duplicates"], body["rejected"]) == (1, 0, 0)
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"] == [{"currency": "USD", "balance_cents": 10025,
                                    "held_cents": 0,
                                    "available_cents": 10025}]
    accounts = ledger.client.get("/v1/accounts").json()
    by_code = {a["code"]: a for a in accounts}
    assert by_code["custody:default"]["balance_cents"] == 10025
    assert by_code["client:C-001"]["balance_cents"] == 10025
    report = ledger.client.get("/v1/verification").json()
    assert report["intact"] is True
    assert report["journals"] == 1
    assert report["trial_balance_minor"] == 0


def test_bad_rows_are_rejected_individually(ledger):
    rows = [
        make_row("C-001"),
        make_row("C-002", amount=-5),
        make_row("C-003", currency="ZZZ"),
        make_row("C-004", occurred_on="2999-01-01"),
        {"type": "deposit", "amount": 1, "currency": "USD",
         "occurred_on": "2026-01-15"},
        make_row("C-005", type="settle"),
        make_row("C-006", type="transfer"),
        make_row("C-007", currency="JPY", amount=5000.5),
        "not-a-row",
    ]
    body = _import(ledger, rows)
    assert body["accepted"] == 1
    assert body["rejected"] == 8
    codes = {r["index"]: [reason["code"] for reason in r["reasons"]]
             for r in body["results"] if r["status"] == "rejected"}
    assert codes[1] == ["E_BAD_AMOUNT"]
    assert codes[2] == ["E_UNKNOWN_CURRENCY"]
    assert codes[3] == ["E_FUTURE_DATE"]
    assert codes[4] == ["E_MISSING_FIELD"]
    assert codes[5] == ["E_BAD_TYPE"]
    assert codes[6] == ["E_BAD_TYPE"]
    assert codes[7] == ["E_BAD_PRECISION"]
    assert codes[8] == ["E_ROW_NOT_OBJECT"]


def test_resending_a_file_duplicates_every_row(ledger):
    rows = [make_row("C-001", amount=100.0),
            make_row("C-002", amount=42.0)]
    first = _import(ledger, rows)
    second = _import(ledger, rows)
    assert first["accepted"] == 2
    assert second["duplicates"] == 2
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"][0]["balance_cents"] == 10000


def test_manual_journal_shows_its_legs(ledger):
    resp = ledger.client.post("/v1/journals", json=make_row("C-001"))
    assert resp.status_code == 200
    journal = resp.json()
    assert journal["type"] == "deposit"
    assert journal["source"] == "api"
    assert journal["entry_hash"]
    assert journal["prev_hash"] == "0" * 64
    legs = {(leg["account"], leg["direction"], leg["amount"])
            for leg in journal["legs"]}
    assert legs == {("custody:default", "debit", 10000),
                    ("client:C-001", "credit", 10000)}


def test_reversal_negates_the_journal(ledger):
    _import(ledger, [make_row("C-001", amount=100.0)])
    journal_id = ledger.client.get(
        "/v1/clients/C-001/journals").json()["journals"][0]["id"]
    resp = ledger.client.post(f"/v1/journals/{journal_id}/reverse", json={})
    assert resp.status_code == 200
    reversal = resp.json()
    assert reversal["type"] == "reversal"
    assert reversal["reversal_of"] == journal_id
    legs = {(leg["account"], leg["direction"], leg["amount"])
            for leg in reversal["legs"]}
    assert legs == {("custody:default", "credit", 10000),
                    ("client:C-001", "debit", 10000)}
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"][0]["balance_cents"] == 0
    report = ledger.client.get("/v1/verification").json()
    assert report["intact"] is True and report["journals"] == 2


def test_transfer_moves_value_between_clients(ledger):
    _import(ledger, [make_row("A-1", amount=500.0),
                     make_row("B-1", amount=100.0)])
    resp = ledger.client.post("/v1/transfers", json={
        "from_ref": "A-1", "to_ref": "B-1", "amount": 200.0,
        "currency": "USD", "occurred_on": "2026-02-01"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["from_balance_cents"] == 30000
    assert body["to_balance_cents"] == 30000
    journals = ledger.client.get("/v1/clients/A-1/journals").json()["journals"]
    transfer = [j for j in journals if j["type"] == "transfer"][0]
    legs = {(leg["account"], leg["direction"]) for leg in transfer["legs"]}
    assert legs == {("client:A-1", "debit"), ("client:B-1", "credit")}
    assert ledger.client.get("/v1/verification").json()["intact"] is True


def test_transfer_to_unknown_client_is_404_and_writes_nothing(ledger):
    _import(ledger, [make_row("A-1", amount=500.0)])
    resp = ledger.client.post("/v1/transfers", json={
        "from_ref": "A-1", "to_ref": "GHOST", "amount": 200.0,
        "currency": "USD", "occurred_on": "2026-02-01"})
    assert resp.status_code == 404
    count = ledger.client.get("/v1/clients/A-1/journals").json()["journals"]
    assert len(count) == 1


def test_summary_buckets_by_month(ledger):
    _import(ledger, [
        make_row("C-001", amount=100.0, occurred_on="2026-01-10"),
        make_row("C-001", type="fee", amount=5.0, occurred_on="2026-01-20"),
        make_row("C-001", type="withdrawal", amount=30.0,
                 occurred_on="2026-02-05"),
    ])
    rows = ledger.client.get("/v1/clients/C-001/summary", params={
        "from": "2026-01-01", "to": "2026-12-31"}).json()["rows"]
    assert rows == [
        {"month": "2026-01", "currency": "USD", "inflow_cents": 10000,
         "outflow_cents": 0, "fee_cents": 500, "net_cents": 9500},
        {"month": "2026-02", "currency": "USD", "inflow_cents": 0,
         "outflow_cents": 3000, "fee_cents": 0, "net_cents": -3000},
    ]


def test_journal_history_is_keyset_paged_with_legs(ledger):
    _import(ledger, [make_row("C-001", external_id=f"e{i}")
                     for i in range(5)])
    page1 = ledger.client.get("/v1/clients/C-001/journals",
                              params={"limit": 3}).json()
    ids = [j["id"] for j in page1["journals"]]
    assert len(ids) == 3 and ids == sorted(ids, reverse=True)
    assert page1["next_before_id"] == ids[-1]
    assert all(len(j["legs"]) == 2 for j in page1["journals"])
    page2 = ledger.client.get("/v1/clients/C-001/journals", params={
        "limit": 3, "before_id": page1["next_before_id"]}).json()
    assert len(page2["journals"]) == 2
    assert page2["next_before_id"] is None


def test_empty_and_oversized_batches_are_rejected(ledger):
    assert ledger.client.post(
        "/v1/imports", json={"rows": []}).status_code == 400
    rows = [make_row(f"C-{i}", external_id=f"e{i}") for i in range(1001)]
    assert ledger.client.post(
        "/v1/imports", json={"rows": rows}).status_code == 400
