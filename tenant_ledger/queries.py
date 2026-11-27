"""Read-side queries: balances, trial balance, journal pages."""

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from . import models


def _balance_expr():
    """Kind-aware sign: custody (asset) is debit-normal; client liabilities
    and income are credit-normal. A positive balance always means 'more of
    what the account tracks'."""
    debit_normal = case((models.Posting.direction == "debit",
                         models.Posting.amount), else_=-models.Posting.amount)
    credit_normal = case((models.Posting.direction == "credit",
                          models.Posting.amount),
                         else_=-models.Posting.amount)
    return case((models.Account.kind == "custody", debit_normal),
                else_=credit_normal)


def client_balance(db: Session, firm_id: str, ref: str,
                   as_of: str | None = None) -> list[dict]:
    """Credit balance (what the firm owes the client) per currency."""
    query = (
        select(models.Account.currency, func.sum(_balance_expr()))
        .join(models.Posting,
              models.Posting.account_id == models.Account.id)
        .join(models.Journal, models.Posting.journal_id == models.Journal.id)
        .where(models.Account.firm_id == firm_id,
               models.Account.kind == "client",
               models.Account.ref == ref))
    if as_of is not None:
        query = query.where(models.Journal.occurred_on <= as_of)
    rows = db.execute(query.group_by(models.Account.currency)).all()
    return [{"currency": currency, "balance_cents": int(total or 0)}
            for currency, total in rows]


def account_balances(db: Session, firm_id: str) -> dict[str, list[dict]]:
    """Balances by account code — the chart of accounts view."""
    rows = db.execute(
        select(models.Account.code, models.Account.currency,
               func.sum(_balance_expr()))
        .join(models.Posting,
              models.Posting.account_id == models.Account.id)
        .where(models.Account.firm_id == firm_id)
        .group_by(models.Account.code, models.Account.currency)
    ).all()
    result: dict[str, list[dict]] = {}
    for code, currency, total in rows:
        result.setdefault(code, []).append(
            {"currency": currency, "balance_cents": int(total or 0)})
    return result


def trial_balance(db: Session, firm_id: str) -> int:
    """Sum of debit-positive postings across every account: zero by
    invariant (total debits equal total credits)."""
    total = db.execute(
        select(func.sum(
            case((models.Posting.direction == "debit",
                  models.Posting.amount),
                 else_=-models.Posting.amount)))
        .join(models.Account,
              models.Posting.account_id == models.Account.id)
        .where(models.Account.firm_id == firm_id)).scalar()
    return int(total or 0)


def list_accounts(db: Session, firm_id: str) -> list[dict]:
    rows = db.execute(
        select(models.Account.code, models.Account.kind, models.Account.ref,
               models.Account.currency, models.Account.created_at,
               func.sum(_balance_expr()))
        .join(models.Posting,
              models.Posting.account_id == models.Account.id)
        .where(models.Account.firm_id == firm_id)
        .group_by(models.Account.id).order_by(models.Account.code)
    ).all()
    return [{"code": code, "kind": kind, "ref": ref, "currency": currency,
             "created_at": created_at,
             "balance_cents": int(total or 0)}
            for code, kind, ref, currency, created_at, total in rows]
