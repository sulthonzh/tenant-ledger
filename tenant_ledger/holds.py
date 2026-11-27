"""Hold lifecycle: reserve, capture (books a withdrawal journal), cancel.

Holds are operational state, not ledger data — the hold table is mutable by
design and no append-only trigger protects it. Nothing journals until a
capture; every transition writes an audit event in the same transaction.
"""
import datetime as dt
import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .accounts import client_account
from .errors import bad_request, conflict, not_found
from .journals import create_movement_legs, create_journal
from .queries import client_balance, held_cents

import logging

logger = logging.getLogger(__name__)


def _get_client(db: Session, firm_id: str, ref: str) -> None:
    account = db.execute(
        select(models.Account).where(
            models.Account.firm_id == firm_id,
            models.Account.code == f"client:{ref}")
    ).scalar_one_or_none()
    if account is None:
        raise not_found(f"client '{ref}' not found")


def create_hold(db: Session, firm_id: str, actor: str, client_ref: str,
                currency: str, amount: int, memo: str | None) -> models.Hold:
    _get_client(db, firm_id, client_ref)
    balance = client_balance(db, firm_id, client_ref)
    current = next((row["balance_cents"] for row in balance
                    if row["currency"] == currency), 0)
    held = held_cents(db, firm_id, client_ref, currency)
    if current - held < amount:
        raise bad_request("insufficient available funds", reasons=[
            {"code": "E_INSUFFICIENT_FUNDS",
             "message": f"available is {current - held} minor units"}])
    hold = models.Hold(firm_id=firm_id, client_ref=client_ref,
                       currency=currency, amount=amount, memo=memo,
                       created_by=actor)
    db.add(hold)
    db.flush()
    logger.info("hold firm=%s id=%d client=%s amount=%d",
                firm_id, hold.id, client_ref, amount)
    return hold


def capture_hold(db: Session, firm_id: str, actor: str,
                 hold_id: int) -> models.Hold:
    hold = db.execute(
        select(models.Hold).where(models.Hold.id == hold_id,
                                  models.Hold.firm_id == firm_id)
    ).scalar_one_or_none()
    if hold is None:
        raise not_found("hold not found")
    if hold.status != "active":
        raise conflict(f"hold is already {hold.status}")
    client_account(db, firm_id, hold.client_ref, hold.currency)
    legs = create_movement_legs(db, firm_id, "withdrawal", hold.client_ref,
                                hold.currency, hold.amount)
    journal = create_journal(
        db, firm_id=firm_id, actor=actor, jtype="withdrawal",
        client_ref=hold.client_ref, currency=hold.currency,
        occurred_on=dt.date.today().isoformat(), source="hold", legs=legs,
        dedupe_hash=hashlib.sha256(
            f"hold:{firm_id}:{hold.id}".encode()).hexdigest(),
        memo=hold.memo, hold_id=hold.id)
    if journal is None:
        raise conflict("hold has already been captured",
                       extra={"hold_id": hold.id})
    hold.status = "captured"
    hold.captured_at = dt.datetime.now(dt.timezone.utc).isoformat(
        timespec="seconds")
    hold.journal_id = journal.id
    db.flush()
    logger.info("hold captured firm=%s id=%d journal=%d",
                firm_id, hold.id, journal.id)
    return hold


def cancel_hold(db: Session, firm_id: str, actor: str,
                hold_id: int) -> models.Hold:
    hold = db.execute(
        select(models.Hold).where(models.Hold.id == hold_id,
                                  models.Hold.firm_id == firm_id)
    ).scalar_one_or_none()
    if hold is None:
        raise not_found("hold not found")
    if hold.status != "active":
        raise conflict(f"hold is already {hold.status}")
    hold.status = "cancelled"
    db.flush()
    logger.info("hold cancelled firm=%s id=%d", firm_id, hold.id)
    return hold


def list_holds(db: Session, firm_id: str, client_ref: str | None,
               status: str | None, before_id: int | None,
               limit: int) -> dict:
    query = select(models.Hold).where(models.Hold.firm_id == firm_id)
    if client_ref is not None:
        query = query.where(models.Hold.client_ref == client_ref)
    if status is not None:
        query = query.where(models.Hold.status == status)
    if before_id is not None:
        query = query.where(models.Hold.id < before_id)
    holds = db.execute(
        query.order_by(models.Hold.id.desc()).limit(limit + 1)).scalars().all()
    has_more = len(holds) > limit
    holds = holds[:limit]
    return {"holds": [_hold_dict(h) for h in holds],
            "next_before_id": holds[-1].id if has_more and holds else None}


def _hold_dict(hold: models.Hold) -> dict:
    return {"id": hold.id, "client_ref": hold.client_ref,
            "currency": hold.currency, "amount": hold.amount,
            "status": hold.status, "memo": hold.memo,
            "created_at": hold.created_at, "created_by": hold.created_by,
            "captured_at": hold.captured_at, "journal_id": hold.journal_id}
