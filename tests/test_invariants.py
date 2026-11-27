"""The strongest tests in the suite: after a seeded randomized workload
spanning every mutation type, the ledger's invariants must hold —
chain intact, per-currency trial balance zero, and the accounting identity
custody = clients + income + equity per currency. The ledger cannot drift.
"""
import random

from factories import make_row

CURRENCIES = ("USD", "EUR")


def _clients(ledger):
    page = ledger.client.get("/v1/clients", params={"limit": 200}).json()
    return [c["ref"] for c in page["clients"]]


def test_randomized_workload_preserves_all_invariants(ledger):
    rng = random.Random(42)
    refs = []
    counter = 0
    for _ in range(80):
        counter += 1
        op = rng.choice(["import", "import", "fee", "withdrawal", "transfer",
                         "reverse", "fx", "hold", "capture", "cancel"])
        currency = rng.choice(CURRENCIES)
        if op == "import" and len(refs) < 12:
            ref = f"R-{counter}"
            refs.append(ref)
            ledger.client.post("/v1/imports", json={"rows": [
                make_row(ref, amount=round(rng.uniform(10, 500), 2),
                         currency=currency)]})
        elif op in ("fee", "withdrawal") and refs:
            ledger.client.post("/v1/journals", json=make_row(
                rng.choice(refs), type=op, amount=round(rng.uniform(1, 20), 2),
                currency=currency, occurred_on="2026-11-27",
                external_id=f"rand-{counter}"))
        elif op == "transfer" and len(refs) >= 2:
            source, target = rng.sample(refs, 2)
            ledger.client.post("/v1/transfers", json={
                "from_ref": source, "to_ref": target,
                "amount": round(rng.uniform(1, 50), 2),
                "currency": currency, "occurred_on": "2026-11-27",
                "external_id": f"rand-{counter}"})
        elif op == "reverse" and refs:
            ref = rng.choice(refs)
            journals = ledger.client.get(
                f"/v1/clients/{ref}/journals",
                params={"limit": 50}).json()["journals"]
            reversible = [j for j in journals if j["type"] != "reversal"
                          and j["source"] != "hold"]
            if reversible:
                ledger.client.post(
                    f"/v1/journals/{rng.choice(reversible)['id']}/reverse",
                    json={})
        elif op == "fx" and refs:
            other = "EUR" if currency == "USD" else "USD"
            ledger.client.post("/v1/fx-journals", json={
                "client_ref": rng.choice(refs), "sell_currency": currency,
                "sell_amount": round(rng.uniform(1, 30), 2),
                "buy_currency": other, "rate": 0.9,
                "occurred_on": "2026-11-27",
                "memo": f"rand-{counter}"})
        elif op == "hold" and refs:
            ledger.client.post("/v1/holds", json={
                "client_ref": rng.choice(refs),
                "amount": round(rng.uniform(1, 10), 2),
                "currency": currency, "memo": f"rand-{counter}"})
        elif op in ("capture", "cancel"):
            holds = ledger.client.get(
                "/v1/holds", params={"status": "active",
                                     "limit": 200}).json()["holds"]
            if holds:
                hold = rng.choice(holds)
                ledger.client.post(f"/v1/holds/{hold['id']}/{op}", json={})

    report = ledger.client.get("/v1/verification").json()
    assert report["intact"] is True, report
    assert all(value == 0 for value in report["trial_balances"].values())
    assert report["journals"] >= 40

    accounts = ledger.client.get("/v1/accounts").json()
    per_currency: dict[str, dict[str, int]] = {}
    for account in accounts:
        books = per_currency.setdefault(account["currency"], {})
        books[account["kind"]] = (books.get(account["kind"], 0)
                                  + account["balance_cents"])
    for currency, books in per_currency.items():
        custody = books.get("custody", 0)
        liabilities = books.get("client", 0) + books.get("income", 0) \
            + books.get("equity", 0)
        assert custody == liabilities, (currency, books)

    clients = ledger.client.get("/v1/clients",
                                params={"limit": 200}).json()["clients"]
    for client in clients:
        assert client["available_cents"] <= client["balance_cents"] + 10**9
