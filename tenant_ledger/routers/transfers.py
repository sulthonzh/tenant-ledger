import datetime as dt
import hashlib

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..auth import TenantContext, get_db, require_advisor
from ..audit import record as _audit
from ..errors import bad_request, conflict, not_found
from ..journals import create_journal, create_transfer_legs
from ..queries import client_balance, get_client_account
from ..schemas import TransferRequest, TransferResponse
from ..validation import (amount_minor, normalize_currency, parse_amount,
                          parse_occurred_on)

router = APIRouter(prefix="/v1", tags=["transfers"])


@router.post("/transfers", response_model=TransferResponse)
def create_transfer(payload: TransferRequest,
                    tenant: TenantContext = Depends(require_advisor),
                    db: Session = Depends(get_db)) -> TransferResponse:
    from_ref = payload.from_ref.strip()
    to_ref = payload.to_ref.strip()
    if not from_ref or not to_ref:
        raise bad_request("from_ref and to_ref are required")
    if from_ref == to_ref:
        raise bad_request("cannot transfer to the same client")

    currency = normalize_currency(payload.currency)
    if currency is None:
        raise bad_request("currency is not supported", reasons=[
            {"code": "E_UNKNOWN_CURRENCY",
             "message": "currency is not supported"}])
    amount_dec = parse_amount(payload.amount)
    if amount_dec is None:
        raise bad_request("amount must be a positive number", reasons=[
            {"code": "E_BAD_AMOUNT",
             "message": "amount must be a positive number"}])
    amount = amount_minor(amount_dec, currency)
    if amount is None:
        raise bad_request(f"amount exceeds the precision of {currency}",
                          reasons=[{"code": "E_BAD_PRECISION",
                                    "message": "amount precision is invalid"}])
    occurred = parse_occurred_on(payload.occurred_on)
    if occurred is None:
        raise bad_request("occurred_on must be a YYYY-MM-DD date", reasons=[
            {"code": "E_BAD_DATE", "message": "occurred_on is invalid"}])
    if occurred > dt.date.today():
        raise bad_request("occurred_on must not be in the future", reasons=[
            {"code": "E_FUTURE_DATE",
             "message": "occurred_on is in the future"}])
    for ref in (from_ref, to_ref):
        if get_client_account(db, tenant.firm_id, ref) is None:
            raise not_found(f"client '{ref}' not found")

    occurred_on = occurred.isoformat()
    key = payload.idempotency_key
    basis = (f"ik:{tenant.firm_id}:{key}" if key else
             f"{tenant.firm_id}|transfer|{from_ref}|{to_ref}|{amount}"
             f"|{currency}|{occurred_on}")
    legs = create_transfer_legs(db, tenant.firm_id, from_ref, to_ref,
                                currency, amount)
    journal = create_journal(
        db, firm_id=tenant.firm_id, actor=tenant.label, jtype="transfer",
        client_ref=from_ref, currency=currency, occurred_on=occurred_on,
        source="transfer", legs=legs,
        dedupe_hash=hashlib.sha256(basis.encode()).hexdigest(),
        memo=payload.memo, idempotency_key=key)
    if journal is None:
        existing = db.execute(
            select(models.Journal.id).where(
                models.Journal.firm_id == tenant.firm_id,
                models.Journal.dedupe_hash ==
                hashlib.sha256(basis.encode()).hexdigest())
        ).scalar_one_or_none()
        raise conflict("a transfer with this identity already exists",
                       extra={"journal_id": existing})
    _audit(db, tenant.firm_id, tenant.label, "transfer", "journal",
           journal.id, {"from_ref": from_ref, "to_ref": to_ref,
                        "amount": amount, "currency": currency,
                        "entry_hash": journal.entry_hash})
    db.commit()
    from_balance = next(
        (row["balance_cents"] for row in
         client_balance(db, tenant.firm_id, from_ref)
         if row["currency"] == currency), 0)
    to_balance = next(
        (row["balance_cents"] for row in
         client_balance(db, tenant.firm_id, to_ref)
         if row["currency"] == currency), 0)
    return TransferResponse(journal_id=journal.id,
                            entry_hash=journal.entry_hash,
                            from_balance_cents=from_balance,
                            to_balance_cents=to_balance)
