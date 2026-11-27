"""Journal construction and the per-firm hash chain.

A journal is fully built in memory (legs included) before anything is
inserted: the content hash covers the legs, so the row is born sealed and
nothing is ever updated. The chain head is read inside the surrounding
write-intent transaction, so concurrent writers serialize at BEGIN and the
chain cannot fork.
"""
import datetime as dt
import hashlib
import logging
import uuid as uuid_module

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import config, models
from .accounts import (client_account, custody_account, fees_account,
                       fx_equity_account)
from .audit import record
from .errors import bad_request, not_found

logger = logging.getLogger(__name__)

GENESIS = config.GENESIS_HASH

Leg = tuple  # (models.Account, "debit" | "credit", amount_minor:int)


def create_movement_legs(db: Session, firm_id: str, jtype: str, client_ref: str,
                         currency: str, amount: int) -> list[Leg]:
    """Legs for a single-client movement against the custody/fee accounts."""
    if jtype == "deposit":
        return [(custody_account(db, firm_id, currency), "debit", amount),
                (client_account(db, firm_id, client_ref, currency), "credit",
                 amount)]
    if jtype == "withdrawal":
        return [(client_account(db, firm_id, client_ref, currency), "debit",
                 amount),
                (custody_account(db, firm_id, currency), "credit", amount)]
    if jtype == "fee":
        return [(client_account(db, firm_id, client_ref, currency), "debit",
                 amount),
                (fees_account(db, firm_id, currency), "credit", amount)]
    raise ValueError(f"unknown movement type: {jtype}")


def create_transfer_legs(db: Session, firm_id: str, from_ref: str, to_ref: str,
                         currency: str, amount: int) -> list[Leg]:
    """Legs for a client-to-client transfer: the receiver's liability grows
    (credit), the sender's shrinks (debit) — one balanced journal."""
    return [(client_account(db, firm_id, from_ref, currency), "debit", amount),
            (client_account(db, firm_id, to_ref, currency), "credit",
             amount)]


def create_fx_pair(db: Session, *, firm_id: str, actor: str, client_ref: str,
                   sell_currency: str, sell_minor: int,
                   buy_currency: str, buy_minor: int, rate: str,
                   occurred_on: str, dedupe_basis: str,
                   memo: str | None = None) -> tuple[models.Journal,
                                                     models.Journal] | None:
    """A cross-currency exchange for one client: two linked journals sharing
    an fx_pair. The sell journal converts the client's sell-currency
    liability into the firm's FX position; the buy journal converts the
    firm's buy-currency position into a client liability. Custody is never
    touched — the cash does not move, only whose books it sits on. A
    negative equity balance is the firm's live exposure in that currency.
    Returns None when the identity already exists."""
    pair = uuid_module.uuid4().hex
    sell_journal = create_journal(
        db, firm_id=firm_id, actor=actor, jtype="fx_sell",
        client_ref=client_ref, currency=sell_currency,
        occurred_on=occurred_on, source="fx",
        legs=[(client_account(db, firm_id, client_ref, sell_currency),
               "debit", sell_minor),
              (fx_equity_account(db, firm_id, sell_currency), "credit",
               sell_minor)],
        dedupe_hash=hashlib.sha256(
            f"{dedupe_basis}|sell".encode()).hexdigest(),
        memo=memo, fx_pair=pair, fx_rate=rate)
    if sell_journal is None:
        return None
    buy_journal = create_journal(
        db, firm_id=firm_id, actor=actor, jtype="fx_buy",
        client_ref=client_ref, currency=buy_currency,
        occurred_on=occurred_on, source="fx",
        legs=[(fx_equity_account(db, firm_id, buy_currency), "debit",
               buy_minor),
              (client_account(db, firm_id, client_ref, buy_currency),
               "credit", buy_minor)],
        dedupe_hash=hashlib.sha256(
            f"{dedupe_basis}|buy".encode()).hexdigest(),
        memo=memo, fx_pair=pair, fx_rate=rate)
    if buy_journal is None:
        return None
    logger.info("fx firm=%s pair=%s client=%s %d %s -> %d %s @%s",
                firm_id, pair, client_ref, sell_minor, sell_currency,
                buy_minor, buy_currency, rate)
    return sell_journal, buy_journal


def chain_head(db: Session, firm_id: str) -> str:
    row = db.execute(
        select(models.Journal.entry_hash)
        .where(models.Journal.firm_id == firm_id)
        .order_by(models.Journal.id.desc()).limit(1)).scalar_one_or_none()
    return row or GENESIS


def _canonical(firm_id, jtype, client_ref, currency, occurred_on, memo, source,
               reversal_of, hold_id, external_id, fx_pair, fx_rate,
               legs: list[tuple[str, str, int]]) -> str:
    parts = [firm_id, jtype, client_ref or "", currency, occurred_on,
             memo or "", source, str(reversal_of or ""),
             str(hold_id or ""), external_id or "", fx_pair or "",
             fx_rate or ""]
    legs_part = ";".join(
        f"{code}:{direction}:{amount}"
        for code, direction, amount in sorted(legs))
    return "|".join(parts) + "|" + legs_part


def _entry_hash(prev_hash: str, canonical: str) -> str:
    return hashlib.sha256(f"{prev_hash}|{canonical}".encode()).hexdigest()


def create_journal(db: Session, *, firm_id: str, actor: str, jtype: str,
                   client_ref: str | None, currency: str, occurred_on: str,
                   source: str, legs: list[Leg], dedupe_hash: str,
                   memo: str | None = None, external_id: str | None = None,
                   idempotency_key: str | None = None,
                   reversal_of: int | None = None,
                   hold_id: int | None = None,
                   fx_pair: str | None = None,
                   fx_rate: str | None = None,
                   status: str = "posted") -> models.Journal | None:
    """Insert a sealed, balanced journal. Returns None when a journal with
    the same identity (dedupe hash) already exists — the UNIQUE constraint
    is the arbiter."""
    prev = chain_head(db, firm_id)
    canonical = _canonical(
        firm_id, jtype, client_ref, currency, occurred_on, memo, source,
        reversal_of, hold_id, external_id, fx_pair, fx_rate,
        [(account.code, direction, amount) for account, direction, amount
         in legs])
    journal = models.Journal(
        firm_id=firm_id, type=jtype, client_ref=client_ref,
        currency=currency, occurred_on=occurred_on, memo=memo,
        external_id=external_id, idempotency_key=idempotency_key,
        source=source, status=status, dedupe_hash=dedupe_hash,
        expected_legs=len(legs),
        prev_hash=prev, entry_hash=_entry_hash(prev, canonical),
        reversal_of=reversal_of, hold_id=hold_id, fx_pair=fx_pair,
        fx_rate=fx_rate, created_by=actor)
    try:
        with db.begin_nested():
            db.add(journal)
            db.flush()
            for account, direction, amount in legs:
                db.add(models.Posting(journal_id=journal.id,
                                      account_id=account.id,
                                      direction=direction, amount=amount))
            db.flush()  # fires posting_validate on the final leg
    except IntegrityError:
        return None
    logger.info("journal firm=%s id=%d type=%s legs=%d amount=%d",
                firm_id, journal.id, jtype, len(legs),
                legs[0][2] if legs else 0)
    return journal


def reverse_journal(db: Session, firm_id: str, actor: str,
                    journal_id: int) -> models.Journal:
    original = db.execute(
        select(models.Journal).where(models.Journal.id == journal_id,
                                     models.Journal.firm_id == firm_id)
    ).scalar_one_or_none()
    if original is None:
        raise not_found("journal not found")
    if original.type == "reversal":
        raise bad_request("a reversal journal cannot itself be reversed")
    legs = db.execute(
        select(models.Posting).where(models.Posting.journal_id == original.id)
    ).scalars().all()
    swapped = []
    for leg in legs:
        account = db.get(models.Account, leg.account_id)
        direction = "credit" if leg.direction == "debit" else "debit"
        swapped.append((account, direction, leg.amount))
    reversal = create_journal(
        db, firm_id=firm_id, actor=actor, jtype="reversal",
        client_ref=original.client_ref, currency=original.currency,
        occurred_on=dt.date.today().isoformat(), source="reversal",
        legs=swapped, dedupe_hash=hashlib.sha256(
            f"rv:{firm_id}:{original.id}".encode()).hexdigest(),
        reversal_of=original.id)
    if reversal is None:
        from .errors import conflict
        raise conflict("journal has already been reversed",
                       extra={"journal_id": original.id})
    record(db, firm_id, actor, "journal.reverse", "journal", reversal.id, {
        "original_journal_id": original.id,
        "reversal_journal_id": reversal.id})
    return reversal


def verify_chain(db: Session, firm_id: str) -> dict:
    """Walk the firm's hash chain: linkage, content hashes, per-journal
    balance, leg counts — and the global trial balance."""
    failures: list[dict] = []
    prev = GENESIS
    head = GENESIS
    count = 0
    journals = db.execute(
        select(models.Journal).where(
            models.Journal.firm_id == firm_id,
            models.Journal.status.in_(("posted", "pending")))
        .order_by(models.Journal.id)).scalars().all()
    for journal in journals:
        count += 1
        rows = db.execute(
            select(models.Posting, models.Account.code)
            .join(models.Account,
                  models.Posting.account_id == models.Account.id)
            .where(models.Posting.journal_id == journal.id)
        ).all()
        leg_view = [(code, posting.direction, posting.amount)
                    for posting, code in rows]
        signed = sum(posting.amount if posting.direction == "debit"
                     else -posting.amount for posting, _code in rows)
        reasons = []
        if journal.prev_hash != prev:
            reasons.append("prev_hash_mismatch")
        recomputed = _entry_hash(journal.prev_hash, _canonical(
            journal.firm_id, journal.type, journal.client_ref,
            journal.currency, journal.occurred_on, journal.memo,
            journal.source, journal.reversal_of, journal.hold_id,
            journal.external_id, journal.fx_pair, journal.fx_rate,
            leg_view))
        if recomputed != journal.entry_hash:
            reasons.append("hash_mismatch")
        if signed != 0:
            reasons.append("unbalanced")
        if len(rows) != journal.expected_legs:
            reasons.append("leg_count")
        if reasons:
            failures.append({"journal_id": journal.id, "reasons": reasons})
        prev = journal.entry_hash
        head = journal.entry_hash

    trial_rows = db.execute(
        select(models.Account.currency,
               func.sum(case((models.Posting.direction == "debit",
                              models.Posting.amount),
                             else_=-models.Posting.amount)))
        .select_from(models.Posting)
        .join(models.Account,
              models.Posting.account_id == models.Account.id)
        .join(models.Journal,
              models.Posting.journal_id == models.Journal.id)
        .where(models.Account.firm_id == firm_id,
               models.Journal.status == "posted")
        .group_by(models.Account.currency)).all()
    trial_balances = {currency: int(total or 0) for currency, total
                      in trial_rows}
    trial_total = sum(trial_balances.values())
    return {"intact": not failures and all(v == 0 for v
                                            in trial_balances.values()),
            "journals": count, "chain_head": head,
            "trial_balance_minor": int(trial_total),
            "trial_balances": trial_balances,
            "failures": failures[:20]}
