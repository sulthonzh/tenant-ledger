"""Client statement generation: for a client and period, produce the
opening balance, every posted journal with running balance, and the closing
balance — sealed with a content hash that includes the ledger's chain head
at generation time, so the statement is provably consistent with the ledger
it was drawn from."""
import hashlib
import json
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .audit import record as _audit
from .errors import bad_request, not_found
from .queries import client_balance

logger = logging.getLogger(__name__)


def generate_statement(db: Session, firm_id: str, actor: str,
                       client_ref: str, from_date: str,
                       to_date: str) -> models.ClientStatement:
    """Generate a period statement: opening balance (before from_date),
    every posted journal in the period with running balance, closing
    balance (through to_date). The statement hash includes the chain head
    so it is provably tied to the ledger state at generation time."""
    if not client_ref.strip():
        raise bad_request("client_ref is required")

    # validate dates
    from .validation import parse_occurred_on
    from_d = parse_occurred_on(from_date)
    to_d = parse_occurred_on(to_date)
    if from_d is None or to_d is None:
        raise bad_request("from_date and to_date must be YYYY-MM-DD")
    if from_d > to_d:
        raise bad_request("from_date must be <= to_date")

    # check the client exists
    account = db.execute(
        select(models.Account).where(
            models.Account.firm_id == firm_id,
            models.Account.kind == "client",
            models.Account.ref == client_ref).limit(1)
    ).scalar_one_or_none()
    if account is None:
        raise not_found(f"client '{client_ref}' not found")

    # opening balance: all postings on the client's accounts before from_date
    opening = client_balance(db, firm_id, client_ref,
                             as_of=_day_before(from_date))

    # closing balance: all postings through to_date
    closing = client_balance(db, firm_id, client_ref, as_of=to_date)

    # journals in the period that touch the client's accounts
    journals = db.execute(
        select(models.Journal).join(
            models.Posting,
            models.Posting.journal_id == models.Journal.id).join(
            models.Account,
            models.Posting.account_id == models.Account.id)
        .where(models.Account.firm_id == firm_id,
               models.Account.kind == "client",
               models.Account.ref == client_ref,
               models.Journal.occurred_on >= from_date,
               models.Journal.occurred_on <= to_date,
               models.Journal.status == "posted")
        .order_by(models.Journal.id)).scalars().unique().all()

    # build the journal list with running balance per currency
    running = {row["currency"]: row["balance_cents"] for row in opening}
    journal_entries = []
    for journal in journals:
        # get the client's posting for this journal
        posting = db.execute(
            select(models.Posting, models.Account.code).join(
                models.Account,
                models.Posting.account_id == models.Account.id)
            .where(models.Posting.journal_id == journal.id,
                   models.Account.kind == "client",
                   models.Account.ref == client_ref)).first()
        if posting is None:
            continue
        posting_obj, _code = posting
        signed = (posting_obj.amount if posting_obj.direction == "credit"
                  else -posting_obj.amount)
        running[journal.currency] = running.get(journal.currency, 0) + signed
        journal_entries.append({
            "journal_id": journal.id, "type": journal.type,
            "source": journal.source, "currency": journal.currency,
            "occurred_on": journal.occurred_on, "memo": journal.memo,
            "external_id": journal.external_id,
            "amount_minor": posting_obj.amount,
            "direction": posting_obj.direction,
            "signed_amount": signed,
            "running_balance": running[journal.currency],
            "entry_hash": journal.entry_hash})

    # chain head at generation time (proves ledger consistency)
    chain_head = db.execute(
        select(models.Journal.entry_hash)
        .where(models.Journal.firm_id == firm_id)
        .order_by(models.Journal.id.desc()).limit(1)).scalar_one_or_none()
    if chain_head is None:
        chain_head = "0" * 64

    # statement hash: sha256 of the full content + chain head
    content = json.dumps({
        "firm_id": firm_id, "client_ref": client_ref,
        "from_date": from_date, "to_date": to_date,
        "opening_balance": opening, "closing_balance": closing,
        "journals": journal_entries, "chain_head": chain_head},
        sort_keys=True)
    statement_hash = hashlib.sha256(content.encode()).hexdigest()

    statement = models.ClientStatement(
        firm_id=firm_id, client_ref=client_ref,
        from_date=from_date, to_date=to_date,
        opening_balance=json.dumps(opening, sort_keys=True),
        closing_balance=json.dumps(closing, sort_keys=True),
        journals_json=json.dumps(journal_entries, sort_keys=True),
        chain_head_at_generation=chain_head,
        statement_hash=statement_hash,
        generated_by=actor)
    db.add(statement)
    _audit(db, firm_id, actor, "statement.generate", "client_statement",
           statement.id, {"client_ref": client_ref,
                          "from_date": from_date, "to_date": to_date,
                          "journal_count": len(journal_entries),
                          "statement_hash": statement_hash})
    logger.info("statement generated firm=%s client=%s period=%s..%s "
                "journals=%d hash=%s",
                firm_id, client_ref, from_date, to_date,
                len(journal_entries), statement_hash[:16])
    return statement


def get_statement(db: Session, firm_id: str,
                  statement_id: int) -> dict:
    stmt = db.execute(
        select(models.ClientStatement).where(
            models.ClientStatement.id == statement_id,
            models.ClientStatement.firm_id == firm_id)
    ).scalar_one_or_none()
    if stmt is None:
        raise not_found("statement not found")
    return _statement_dict(stmt)


def list_statements(db: Session, firm_id: str,
                    client_ref: str) -> list[dict]:
    stmts = db.execute(
        select(models.ClientStatement).where(
            models.ClientStatement.firm_id == firm_id,
            models.ClientStatement.client_ref == client_ref)
        .order_by(models.ClientStatement.id.desc())).scalars().all()
    return [{"id": s.id, "from_date": s.from_date, "to_date": s.to_date,
             "statement_hash": s.statement_hash[:16] + "…",
             "generated_at": s.generated_at,
             "generated_by": s.generated_by,
             "journal_count": len(json.loads(s.journals_json))}
            for s in stmts]


def _statement_dict(stmt: models.ClientStatement) -> dict:
    return {"id": stmt.id, "client_ref": stmt.client_ref,
            "from_date": stmt.from_date, "to_date": stmt.to_date,
            "opening_balance": json.loads(stmt.opening_balance),
            "closing_balance": json.loads(stmt.closing_balance),
            "journals": json.loads(stmt.journals_json),
            "chain_head_at_generation": stmt.chain_head_at_generation,
            "statement_hash": stmt.statement_hash,
            "generated_at": stmt.generated_at,
            "generated_by": stmt.generated_by}


def _day_before(date_str: str) -> str:
    import datetime as dt
    d = dt.date.fromisoformat(date_str)
    return (d - dt.timedelta(days=1)).isoformat()
