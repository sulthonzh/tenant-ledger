"""Tests for the three real-world gap implementations:
reconciliation (statement import + matching), pending/posted lifecycle,
and client statement generation."""
import pytest
from factories import make_row

from tenant_ledger import models


def _deposit(ledger, ref="C-001", amount=100.0, currency="USD",
             external_id=None):
    row = make_row(ref, amount=amount, currency=currency)
    if external_id:
        row["external_id"] = external_id
    resp = ledger.client.post("/v1/imports", json={"rows": [row]})
    assert resp.status_code == 200
    return resp.json()


# --- reconciliation ---


def test_statement_import_and_exact_match(ledger):
    _deposit(ledger, "C-001", 100.0, external_id="cust-001")
    _deposit(ledger, "C-002", 50.0, external_id="cust-002")

    resp = ledger.client.post("/v1/statements", json={
        "source_label": "Prime Custodian Nov",
        "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "cust-001"},
            {"client_ref": "C-002", "type": "deposit", "amount": 50.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "cust-002"},
        ]})
    assert resp.status_code == 200
    statement = resp.json()
    assert statement["line_count"] == 2
    assert statement["source_label"] == "Prime Custodian Nov"

    resp = ledger.client.post(f"/v1/statements/{statement['id']}/reconcile")
    assert resp.status_code == 200
    run = resp.json()
    assert run["matched_count"] == 2
    assert run["unmatched_internal_count"] == 0
    assert run["unmatched_external_count"] == 0
    assert run["variance_minor"] == 0


def test_reconciliation_detects_unmatched_external(ledger):
    _deposit(ledger, "C-001", 100.0, external_id="cust-001")

    resp = ledger.client.post("/v1/statements", json={
        "source_label": "Prime Custodian Nov",
        "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "cust-001"},
            {"client_ref": "C-999", "type": "deposit", "amount": 500.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "cust-999"},
        ]})
    statement = resp.json()
    resp = ledger.client.post(f"/v1/statements/{statement['id']}/reconcile")
    run = resp.json()
    assert run["matched_count"] == 1
    assert run["unmatched_external_count"] == 1
    assert run["variance_minor"] == 50000


def test_reconciliation_detects_unmatched_internal(ledger):
    _deposit(ledger, "C-001", 100.0, external_id="cust-001")
    _deposit(ledger, "C-002", 50.0, external_id="cust-002")

    resp = ledger.client.post("/v1/statements", json={
        "source_label": "Prime Custodian Nov",
        "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "cust-001"},
        ]})
    statement = resp.json()
    resp = ledger.client.post(f"/v1/statements/{statement['id']}/reconcile")
    run = resp.json()
    assert run["matched_count"] == 1
    assert run["unmatched_internal_count"] == 1
    assert run["variance_minor"] == -5000


def test_reconciliation_fuzzy_match_without_external_id(ledger):
    _deposit(ledger, "C-001", 100.0)

    resp = ledger.client.post("/v1/statements", json={
        "source_label": "Prime Custodian Nov",
        "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15"},
        ]})
    statement = resp.json()
    resp = ledger.client.post(f"/v1/statements/{statement['id']}/reconcile")
    run = resp.json()
    assert run["matched_count"] == 1
    assert run["results"]["lines"][0]["match_method"] == "natural_key"


def test_reconciliation_is_firm_scoped(ledger):
    _deposit(ledger, "C-001", 100.0, external_id="cust-001")
    other = {"X-API-Key": ledger.other_key}
    resp = ledger.client.post("/v1/statements", headers=other, json={
        "source_label": "Other Firm",
        "lines": [
            {"client_ref": "C-001", "type": "deposit", "amount": 100.0,
             "currency": "USD", "occurred_on": "2026-01-15",
             "external_id": "cust-001"},
        ]})
    statement = resp.json()
    resp = ledger.client.post(f"/v1/statements/{statement['id']}/reconcile",
                              headers=other)
    run = resp.json()
    assert run["matched_count"] == 0
    assert run["unmatched_external_count"] == 1


# --- client statements ---


def test_statement_generation(ledger):
    _deposit(ledger, "C-001", 100.0)
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", type="fee", amount=5.0, occurred_on="2026-01-20",
        external_id="fee-1"))

    resp = ledger.client.post("/v1/clients/C-001/statements/generate",
                              json={"from_date": "2026-01-01",
                                    "to_date": "2026-12-31"})
    assert resp.status_code == 200
    stmt = resp.json()
    assert stmt["opening_balance"] == []
    assert stmt["closing_balance"] == [
        {"currency": "USD", "balance_cents": 9500}]
    assert len(stmt["journals"]) == 2
    assert stmt["journals"][0]["running_balance"] == 10000
    assert stmt["journals"][1]["running_balance"] == 9500
    assert stmt["statement_hash"]
    assert stmt["chain_head_at_generation"]

    # the statement is retrievable
    resp = ledger.client.get(f"/v1/statements/{stmt['id']}")
    assert resp.status_code == 200
    assert resp.json()["statement_hash"] == stmt["statement_hash"]

    # and listed
    resp = ledger.client.get("/v1/clients/C-001/statements")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


def test_statement_opening_balance_from_prior_period(ledger):
    _deposit(ledger, "C-001", 100.0, external_id="prior")
    ledger.client.post("/v1/journals", json=make_row(
        "C-001", type="fee", amount=5.0, occurred_on="2026-02-20",
        external_id="feb-fee"))

    resp = ledger.client.post("/v1/clients/C-001/statements/generate",
                              json={"from_date": "2026-02-01",
                                    "to_date": "2026-02-28"})
    stmt = resp.json()
    assert stmt["opening_balance"] == [
        {"currency": "USD", "balance_cents": 10000}]
    assert stmt["closing_balance"] == [
        {"currency": "USD", "balance_cents": 9500}]
    assert len(stmt["journals"]) == 1
    assert stmt["journals"][0]["running_balance"] == 9500


def test_statement_unknown_client_is_404(ledger):
    resp = ledger.client.post("/v1/clients/GHOST/statements/generate",
                              json={"from_date": "2026-01-01",
                                    "to_date": "2026-12-31"})
    assert resp.status_code == 404


def test_statement_is_firm_scoped(ledger):
    _deposit(ledger, "C-001", 100.0)
    other = {"X-API-Key": ledger.other_key}
    resp = ledger.client.post("/v1/clients/C-001/statements/generate",
                              headers=other,
                              json={"from_date": "2026-01-01",
                                    "to_date": "2026-12-31"})
    assert resp.status_code == 404


# --- pending/posted lifecycle ---


def test_pending_journal_does_not_affect_posted_balance(ledger):
    resp = ledger.client.post("/v1/journals", json={
        **make_row("C-001", amount=100.0), "status": "pending"})
    assert resp.status_code == 200
    journal = resp.json()
    assert journal["status"] == "pending"

    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"] == []

    # pending balance shows it
    pending = ledger.client.get("/v1/clients/C-001/balance",
                                params={"include_pending": "true"}).json()
    assert pending["balances"] == [
        {"currency": "USD", "balance_cents": 10000, "held_cents": 0,
         "available_cents": 10000}]


def test_posting_a_pending_journal_seals_it(ledger):
    resp = ledger.client.post("/v1/journals", json={
        **make_row("C-001", amount=100.0), "status": "pending"})
    journal_id = resp.json()["id"]

    resp = ledger.client.post(f"/v1/journals/{journal_id}/post")
    assert resp.status_code == 200
    assert resp.json()["status"] == "posted"
    assert resp.json()["posted_at"]

    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"][0]["balance_cents"] == 10000


def test_cancelling_a_pending_journal(ledger):
    resp = ledger.client.post("/v1/journals", json={
        **make_row("C-001", amount=100.0), "status": "pending"})
    journal_id = resp.json()["id"]

    resp = ledger.client.post(f"/v1/journals/{journal_id}/cancel")
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"

    # cancelled journals never affect balance
    balance = ledger.client.get("/v1/clients/C-001/balance").json()
    assert balance["balances"] == []


def test_posting_a_posted_journal_fails(ledger):
    resp = ledger.client.post("/v1/journals", json=make_row("C-001"))
    journal_id = resp.json()["id"]
    resp = ledger.client.post(f"/v1/journals/{journal_id}/post")
    assert resp.status_code == 400


def test_pending_journal_support_role_is_forbidden(ledger):
    resp = ledger.client.post(
        "/v1/journals",
        headers={"X-API-Key": ledger.support_key},
        json={**make_row("C-001"), "status": "pending"})
    assert resp.status_code == 403
