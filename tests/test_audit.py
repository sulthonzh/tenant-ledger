from factories import make_row


def test_every_mutation_is_audited(ledger):
    ledger.client.post("/v1/imports", json={"rows": [make_row("A-1")]})
    journal = ledger.client.post("/v1/journals",
                                 json=make_row("C-001")).json()
    ledger.client.post(f"/v1/journals/{journal['id']}/reverse", json={})
    ledger.client.post("/v1/transfers", json={
        "from_ref": "A-1", "to_ref": "C-001", "amount": 10.0,
        "currency": "USD", "occurred_on": "2026-02-01"})
    hold = ledger.client.post("/v1/holds", json={
        "client_ref": "C-001", "amount": 5.0, "currency": "USD"}).json()
    ledger.client.post(f"/v1/holds/{hold['id']}/capture", json={})
    events = ledger.client.get("/v1/audit").json()["events"]
    actions = [e["action"] for e in events]
    assert actions == ["hold.capture", "hold.create", "transfer",
                       "journal.reverse", "journal.create", "import"]
    imp = events[-1]
    assert imp["actor"] == "acme-advisory/advisor"
    assert imp["detail"]["accepted"] == 1


def test_audit_is_firm_scoped(ledger):
    other = {"X-API-Key": ledger.other_key}
    ledger.client.post("/v1/imports", json={"rows": [make_row("C-001")]})
    ledger.client.post("/v1/imports", headers=other,
                       json={"rows": [make_row("C-001")]})
    own = [e["actor"] for e in ledger.client.get("/v1/audit").json()["events"]]
    theirs = [e["actor"] for e in ledger.client.get(
        "/v1/audit", headers=other).json()["events"]]
    assert own == ["acme-advisory/advisor"]
    assert theirs == ["globex-wealth/advisor"]
