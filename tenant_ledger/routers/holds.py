from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import config
from ..auth import TenantContext, get_db, require_advisor
from ..audit import record as _audit
from ..errors import bad_request
from ..holds import cancel_hold, capture_hold, create_hold, list_holds
from ..schemas import HoldOut, HoldPage, HoldRequest

from ..validation import amount_minor, normalize_currency, parse_amount

router = APIRouter(prefix="/v1", tags=["holds"])


def _validated_amount(payload: HoldRequest) -> tuple[str, int]:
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
    return currency, amount


def _hold_out(hold) -> HoldOut:
    return HoldOut(id=hold.id, client_ref=hold.client_ref,
                   currency=hold.currency, amount=hold.amount,
                   status=hold.status, memo=hold.memo,
                   created_at=hold.created_at, created_by=hold.created_by,
                   captured_at=hold.captured_at, journal_id=hold.journal_id)


@router.post("/holds", response_model=HoldOut)
def create_hold_endpoint(payload: HoldRequest,
                         tenant: TenantContext = Depends(require_advisor),
                         db: Session = Depends(get_db)) -> HoldOut:
    currency, amount = _validated_amount(payload)
    hold = create_hold(db, tenant.firm_id, tenant.label,
                       payload.client_ref.strip(), currency, amount,
                       payload.memo)
    _audit(db, tenant.firm_id, tenant.label, "hold.create", "hold", hold.id,
           {"client_ref": payload.client_ref, "amount": amount,
            "currency": currency})
    db.commit()
    return _hold_out(hold)


@router.post("/holds/{hold_id}/capture", response_model=HoldOut)
def capture_hold_endpoint(hold_id: int,
                          tenant: TenantContext = Depends(require_advisor),
                          db: Session = Depends(get_db)) -> HoldOut:
    hold = capture_hold(db, tenant.firm_id, tenant.label, hold_id)
    _audit(db, tenant.firm_id, tenant.label, "hold.capture", "hold", hold.id,
           {"journal_id": hold.journal_id})
    db.commit()
    return _hold_out(hold)


@router.post("/holds/{hold_id}/cancel", response_model=HoldOut)
def cancel_hold_endpoint(hold_id: int,
                         tenant: TenantContext = Depends(require_advisor),
                         db: Session = Depends(get_db)) -> HoldOut:
    hold = cancel_hold(db, tenant.firm_id, tenant.label, hold_id)
    _audit(db, tenant.firm_id, tenant.label, "hold.cancel", "hold", hold.id,
           {})
    db.commit()
    return _hold_out(hold)


@router.get("/holds", response_model=HoldPage)
def list_holds_endpoint(client_ref: str | None = None,
                        status: str | None = None,
                        before_id: int | None = None,
                        limit: int = config.DEFAULT_PAGE_LIMIT,
                        tenant: TenantContext = Depends(require_advisor),
                        db: Session = Depends(get_db)) -> HoldPage:
    return HoldPage(**list_holds(db, tenant.firm_id, client_ref, status,
                                 before_id, config.clamp_limit(limit)))
