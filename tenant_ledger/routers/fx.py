import datetime as dt
import hashlib
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config, models
from ..auth import TenantContext, get_db, require_advisor
from ..audit import record as _audit
from ..errors import bad_request, conflict, not_found
from ..journals import create_fx_pair
from ..queries import client_balance, get_client_account
from ..schemas import FxRequest, FxResponse
from ..validation import (amount_minor, normalize_currency, parse_amount,
                          parse_occurred_on, parse_rate)

router = APIRouter(prefix="/v1", tags=["fx"])


@router.post("/fx-journals", response_model=FxResponse)
def create_fx_endpoint(payload: FxRequest,
                       tenant: TenantContext = Depends(require_advisor),
                       db: Session = Depends(get_db)) -> FxResponse:
    client_ref = payload.client_ref.strip()
    if not client_ref:
        raise bad_request("client_ref is required")

    sell_currency = normalize_currency(payload.sell_currency)
    buy_currency = normalize_currency(payload.buy_currency)
    if sell_currency is None or buy_currency is None:
        raise bad_request("currency is not supported", reasons=[
            {"code": "E_UNKNOWN_CURRENCY",
             "message": "currency is not supported"}])
    if sell_currency == buy_currency:
        raise bad_request("sell and buy currencies must differ", reasons=[
            {"code": "E_SAME_CURRENCY",
             "message": "sell and buy currencies must differ"}])

    sell_dec = parse_amount(payload.sell_amount)
    if sell_dec is None:
        raise bad_request("sell_amount must be a positive number", reasons=[
            {"code": "E_BAD_AMOUNT",
             "message": "sell_amount must be a positive number"}])
    sell_minor = amount_minor(sell_dec, sell_currency)
    if sell_minor is None:
        raise bad_request(
            f"sell_amount exceeds the precision of {sell_currency}",
            reasons=[{"code": "E_BAD_PRECISION",
                      "message": "sell_amount precision is invalid"}])

    rate = parse_rate(payload.rate)
    if rate is None:
        raise bad_request("rate must be a positive number with at most 8 "
                          "decimal places", reasons=[
                              {"code": "E_BAD_RATE",
                               "message": "rate is invalid"}])

    occurred = parse_occurred_on(payload.occurred_on)
    if occurred is None:
        raise bad_request("occurred_on must be a YYYY-MM-DD date", reasons=[
            {"code": "E_BAD_DATE", "message": "occurred_on is invalid"}])
    if occurred > dt.date.today():
        raise bad_request("occurred_on must not be in the future", reasons=[
            {"code": "E_FUTURE_DATE", "message": "occurred_on is in the "
                                                 "future"}])

    if get_client_account(db, tenant.firm_id, client_ref) is None:
        raise not_found(f"client '{client_ref}' not found")

    buy_minor = int((Decimal(sell_minor) * Decimal(rate)).quantize(
        Decimal(1), rounding=ROUND_HALF_UP))
    if buy_minor <= 0:
        raise bad_request("converted amount rounds to zero", reasons=[
            {"code": "E_BAD_AMOUNT",
             "message": "converted amount rounds to zero"}])

    occurred_on = occurred.isoformat()
    basis = (f"{tenant.firm_id}|fx|{client_ref}|{sell_currency}|{sell_minor}"
             f"|{buy_currency}|{rate}|{occurred_on}")
    pair = create_fx_pair(
        db, firm_id=tenant.firm_id, actor=tenant.label,
        client_ref=client_ref, sell_currency=sell_currency,
        sell_minor=sell_minor, buy_currency=buy_currency,
        buy_minor=buy_minor, rate=rate, occurred_on=occurred_on,
        dedupe_basis=basis, memo=payload.memo)
    if pair is None:
        existing = db.execute(
            select(models.Journal.id).where(
                models.Journal.firm_id == tenant.firm_id,
                models.Journal.dedupe_hash == hashlib.sha256(
                    f"{basis}|sell".encode()).hexdigest())
        ).scalar_one_or_none()
        raise conflict("an fx exchange with this identity already exists",
                       extra={"journal_id": existing})
    sell_journal, buy_journal = pair
    _audit(db, tenant.firm_id, tenant.label, "fx", "journal",
           sell_journal.id, {"fx_pair": sell_journal.fx_pair,
                             "sell_journal_id": sell_journal.id,
                             "buy_journal_id": buy_journal.id,
                             "sell_minor": sell_minor,
                             "buy_minor": buy_minor, "rate": rate})
    db.commit()
    sell_balance = next(
        (row["balance_cents"] for row in
         client_balance(db, tenant.firm_id, client_ref)
         if row["currency"] == sell_currency), 0)
    buy_balance = next(
        (row["balance_cents"] for row in
         client_balance(db, tenant.firm_id, client_ref)
         if row["currency"] == buy_currency), 0)
    return FxResponse(fx_pair=sell_journal.fx_pair, rate=rate,
                      sell_journal_id=sell_journal.id,
                      buy_journal_id=buy_journal.id,
                      sell_currency=sell_currency, buy_currency=buy_currency,
                      sell_amount_minor=sell_minor,
                      buy_amount_minor=buy_minor,
                      sell_balance_minor=sell_balance,
                      buy_balance_minor=buy_balance)
