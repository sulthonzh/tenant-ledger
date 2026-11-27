def make_row(ref="C-001", amount=100, currency="USD", occurred_on="2026-01-15",
             type="deposit", **extra):
    row = {
        "client_ref": ref,
        "type": type,
        "amount": amount,
        "currency": currency,
        "occurred_on": occurred_on,
    }
    row.update(extra)
    return row
