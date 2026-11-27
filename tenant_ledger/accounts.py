"""Chart-of-accounts management: accounts are auto-created on first use,
one row per (firm, code, currency) — every currency keeps its own books."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import config, models


def get_or_create_account(db: Session, firm_id: str, code: str, kind: str,
                          currency: str,
                          ref: str | None = None) -> models.Account:
    account = db.execute(
        select(models.Account).where(models.Account.firm_id == firm_id,
                                     models.Account.code == code,
                                     models.Account.currency == currency)
    ).scalar_one_or_none()
    if account is not None:
        return account
    account = models.Account(firm_id=firm_id, kind=kind, ref=ref,
                             currency=currency, code=code)
    try:
        with db.begin_nested():
            db.add(account)
            db.flush()
    except IntegrityError:
        account = db.execute(
            select(models.Account).where(models.Account.firm_id == firm_id,
                                         models.Account.code == code,
                                         models.Account.currency == currency)
        ).scalar_one()
    return account


def client_account(db: Session, firm_id: str, ref: str,
                   currency: str) -> models.Account:
    return get_or_create_account(db, firm_id, f"client:{ref}", "client",
                                 currency, ref=ref)


def custody_account(db: Session, firm_id: str,
                    currency: str) -> models.Account:
    return get_or_create_account(db, firm_id, config.CUSTODY_CODE, "custody",
                                 currency)


def fees_account(db: Session, firm_id: str, currency: str) -> models.Account:
    return get_or_create_account(db, firm_id, config.FEES_CODE, "income",
                                 currency)


def fx_equity_account(db: Session, firm_id: str,
                      currency: str) -> models.Account:
    """The firm's FX position per currency. Credit-normal: a negative
    balance is the firm's live exposure in that currency."""
    return get_or_create_account(db, firm_id, "equity:fx", "equity",
                                 currency)
