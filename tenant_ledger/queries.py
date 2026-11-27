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
                   as_of: str | None = None,
                   include_pending: bool = False) -> list[dict]:
    """Balance per currency. Posted balance by default (only posted
    journals); pending balance includes pending journals too."""
    query = (
        select(models.Account.currency, func.sum(_balance_expr()))
        .select_from(models.Account)
        .join(models.Posting,
              models.Posting.account_id == models.Account.id)
        .join(models.Journal, models.Posting.journal_id == models.Journal.id)
        .where(models.Account.firm_id == firm_id,
               models.Account.kind == "client",
               models.Account.ref == ref,
               models.Journal.status.in_(("posted", "pending")
                                          if include_pending else ("posted",))))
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


def held_cents(db: Session, firm_id: str, ref: str, currency: str) -> int:
    total = db.execute(
        select(func.sum(models.Hold.amount)).where(
            models.Hold.firm_id == firm_id,
            models.Hold.client_ref == ref,
            models.Hold.currency == currency,
            models.Hold.status == "active")).scalar()
    return int(total or 0)


def client_view(db: Session, firm_id: str, ref: str,
                as_of: str | None = None,
                include_pending: bool = False) -> list[dict]:
    """Balances with held and available amounts per currency."""
    balances = client_balance(db, firm_id, ref, as_of, include_pending)
    held = {row["currency"]: held_cents(db, firm_id, ref, row["currency"])
            for row in balances}
    return [{"currency": row["currency"],
             "balance_cents": row["balance_cents"],
             "held_cents": held.get(row["currency"], 0),
             "available_cents": row["balance_cents"]
             - held.get(row["currency"], 0)}
            for row in balances]


def list_clients(db: Session, firm_id: str, before_id: int | None,
                 limit: int) -> dict:
    query = (select(models.Account)
             .where(models.Account.firm_id == firm_id,
                    models.Account.kind == "client"))
    if before_id is not None:
        query = query.where(models.Account.id < before_id)
    accounts = db.execute(
        query.order_by(models.Account.id.desc()).limit(limit + 1)
    ).scalars().all()
    has_more = len(accounts) > limit
    accounts = accounts[:limit]
    clients = []
    for account in accounts:
        balance = db.execute(
            select(func.sum(_balance_expr()))
            .select_from(models.Account)
            .join(models.Posting,
                  models.Posting.account_id == models.Account.id)
            .where(models.Posting.account_id == account.id)
        ).scalar() or 0
        journal_count = db.execute(
            select(func.count(func.distinct(models.Posting.journal_id)))
            .where(models.Posting.account_id == account.id)).scalar() or 0
        held = held_cents(db, firm_id, account.ref, account.currency)
        clients.append({
            "ref": account.ref, "created_at": account.created_at,
            "balance_cents": int(balance), "available_cents": int(balance) - held,
            "journal_count": int(journal_count)})
    return {"clients": clients,
            "next_before_id": accounts[-1].id if has_more and accounts else None}


def summary(db: Session, firm_id: str, ref: str, date_from,
            date_to) -> list[dict]:
    """Monthly buckets from the client account's postings, bucketed by the
    journal type. Inflows are credits (deposits and incoming transfers),
    outflows are debits (withdrawals and outgoing transfers), fees debit;
    reversals fold into net only."""
    month = func.strftime("%Y-%m", models.Journal.occurred_on)
    credit_amount = case((models.Posting.direction == "credit",
                          models.Posting.amount), else_=0)
    debit_amount = case((models.Posting.direction == "debit",
                         models.Posting.amount), else_=0)
    query = (
        select(month.label("month"), models.Account.currency,
               func.sum(case((models.Journal.type.in_(("deposit", "transfer")),
                              credit_amount), else_=0)).label("inflow"),
               func.sum(case((models.Journal.type.in_(("withdrawal", "transfer")),
                              debit_amount), else_=0)).label("outflow"),
               func.sum(case((models.Journal.type == "fee",
                              debit_amount), else_=0)).label("fees"),
               func.sum(case((models.Posting.direction == "credit",
                              models.Posting.amount),
                             else_=-models.Posting.amount)).label("net"))
        .select_from(models.Posting)
        .join(models.Account, models.Posting.account_id == models.Account.id)
        .join(models.Journal, models.Posting.journal_id == models.Journal.id)
        .where(models.Account.firm_id == firm_id,
               models.Account.kind == "client",
               models.Account.ref == ref))
    if date_from is not None:
        query = query.where(models.Journal.occurred_on >= date_from.isoformat())
    query = query.where(models.Journal.occurred_on <= date_to.isoformat())
    rows = db.execute(
        query.group_by(month, models.Account.currency).order_by(month)).all()
    return [{"month": row.month, "currency": row.currency,
             "inflow_cents": int(row.inflow or 0),
             "outflow_cents": int(row.outflow or 0),
             "fee_cents": int(row.fees or 0),
             "net_cents": int(row.net or 0)} for row in rows]


def journal_page(db: Session, firm_id: str, ref: str, before_id: int | None,
                 limit: int) -> dict:
    """Journals that touch the client's account, newest first, with legs."""
    query = (select(models.Journal).join(
        models.Posting,
        models.Posting.journal_id == models.Journal.id).join(
        models.Account, models.Posting.account_id == models.Account.id)
        .where(models.Account.firm_id == firm_id,
               models.Account.kind == "client",
               models.Account.ref == ref))
    if before_id is not None:
        query = query.where(models.Journal.id < before_id)
    journals = db.execute(
        query.order_by(models.Journal.id.desc()).limit(limit + 1)
    ).scalars().unique().all()
    has_more = len(journals) > limit
    journals = journals[:limit]
    if journals:
        leg_rows = db.execute(
            select(models.Posting, models.Account.code)
            .join(models.Account,
                  models.Posting.account_id == models.Account.id)
            .where(models.Posting.journal_id.in_([j.id for j in journals]))
        ).all()
        legs_by_journal: dict[int, list[dict]] = {}
        for posting, code in leg_rows:
            legs_by_journal.setdefault(posting.journal_id, []).append(
                {"account": code, "direction": posting.direction,
                 "amount": posting.amount})
    else:
        legs_by_journal = {}
    return {"journals": [_journal_dict(j, legs_by_journal.get(j.id, []))
                         for j in journals],
            "next_before_id": journals[-1].id if has_more and journals else None}


def journal_with_legs(db: Session, journal: models.Journal) -> dict:
    leg_rows = db.execute(
        select(models.Posting, models.Account.code)
        .join(models.Account, models.Posting.account_id == models.Account.id)
        .where(models.Posting.journal_id == journal.id)).all()
    legs = [{"account": code, "direction": posting.direction,
             "amount": posting.amount} for posting, code in leg_rows]
    return _journal_dict(journal, legs)


def get_client_account(db: Session, firm_id: str,
                       ref: str) -> models.Account | None:
    """The client's existence check: any account row for this client (the
    client may hold books in several currencies)."""
    return db.execute(
        select(models.Account).where(
            models.Account.firm_id == firm_id,
            models.Account.kind == "client",
            models.Account.ref == ref).limit(1)
    ).scalar_one_or_none()


def _journal_dict(journal: models.Journal, legs: list[dict]) -> dict:
    return {"id": journal.id, "type": journal.type,
            "client_ref": journal.client_ref, "currency": journal.currency,
            "occurred_on": journal.occurred_on, "memo": journal.memo,
            "external_id": journal.external_id,
            "idempotency_key": journal.idempotency_key,
            "source": journal.source, "status": journal.status,
            "expected_legs": journal.expected_legs,
            "entry_hash": journal.entry_hash, "prev_hash": journal.prev_hash,
            "reversal_of": journal.reversal_of, "hold_id": journal.hold_id,
            "fx_pair": journal.fx_pair, "fx_rate": journal.fx_rate,
            "posted_at": journal.posted_at,
            "created_at": journal.created_at, "created_by": journal.created_by,
            "legs": legs}
