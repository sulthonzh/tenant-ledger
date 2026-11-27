import pytest
from sqlalchemy import select, text

from tenant_ledger import models
from tenant_ledger.db import init_db, make_engine, make_sessionmaker
from tenant_ledger.errors import ApiError
from tenant_ledger.journals import (create_journal, create_movement_legs,
                                    create_transfer_legs, reverse_journal,
                                    verify_chain)
from tenant_ledger.queries import (account_balances, client_balance,
                                   trial_balance)
from tenant_ledger.service import provision_firm


@pytest.fixture()
def factory(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/ledger.db")
    init_db(engine)
    return make_sessionmaker(engine)


@pytest.fixture()
def firm(factory):
    result = provision_firm(factory, "Acme Advisory")
    return result["firm_id"]


def _movement(db, firm, ref="C-001", jtype="deposit", amount=10000,
              occurred_on="2026-01-15", dedupe=None):
    legs = create_movement_legs(db, firm, jtype, ref, "USD", amount)
    return create_journal(
        db, firm_id=firm, actor="t", jtype=jtype, client_ref=ref,
        currency="USD", occurred_on=occurred_on, source="api",
        legs=legs, dedupe_hash=dedupe or f"d{amount}-{jtype}-{ref}")


def test_deposit_creates_balanced_journal(factory, firm):
    with factory() as db:
        journal = _movement(db, firm)
        assert journal.expected_legs == 2
        legs = db.execute(select(models.Posting)).scalars().all()
        assert len(legs) == 2
        assert {(leg.direction, leg.amount) for leg in legs} == {
            ("debit", 10000), ("credit", 10000)}
        assert client_balance(db, firm, "C-001") == [
            {"currency": "USD", "balance_cents": 10000}]
        assert trial_balance(db, firm) == 0


def test_fee_flows_to_income_account(factory, firm):
    with factory() as db:
        _movement(db, firm, jtype="deposit", amount=10000)
        _movement(db, firm, jtype="fee", amount=500, dedupe="fee1")
        assert client_balance(db, firm, "C-001") == [
            {"currency": "USD", "balance_cents": 9500}]
        assert account_balances(db, firm)["income:fees"] == [
            {"currency": "USD", "balance_cents": 500}]
        assert account_balances(db, firm)["custody:default"] == [
            {"currency": "USD", "balance_cents": 10000}]
        assert trial_balance(db, firm) == 0


def test_transfer_moves_value_between_clients(factory, firm):
    with factory() as db:
        _movement(db, firm, ref="A-1", amount=5000)
        _movement(db, firm, ref="B-1", amount=1000, dedupe="d-B")
        legs = create_transfer_legs(db, firm, "A-1", "B-1", "USD", 2000)
        create_journal(db, firm_id=firm, actor="t", jtype="transfer",
                       client_ref="A-1", currency="USD",
                       occurred_on="2026-02-01", source="transfer",
                       legs=legs, dedupe_hash="tr1")
        assert client_balance(db, firm, "A-1") == [
            {"currency": "USD", "balance_cents": 3000}]
        assert client_balance(db, firm, "B-1") == [
            {"currency": "USD", "balance_cents": 3000}]
        assert trial_balance(db, firm) == 0


def test_chain_links_journals_in_order(factory, firm):
    with factory() as db:
        first = _movement(db, firm, amount=1000)
        second = _movement(db, firm, amount=2000, dedupe="d2",
                           jtype="withdrawal")
        assert second.prev_hash == first.entry_hash
        report = verify_chain(db, firm)
        assert report["intact"] is True
        assert report["journals"] == 2
        assert report["chain_head"] == second.entry_hash
        assert report["trial_balance_minor"] == 0


def test_reversal_negates_legs_and_keeps_history(factory, firm):
    with factory() as db:
        original = _movement(db, firm, amount=10000)
        reversal = reverse_journal(db, firm, "t", original.id)
        assert reversal.type == "reversal"
        assert reversal.reversal_of == original.id
        assert client_balance(db, firm, "C-001") == [
            {"currency": "USD", "balance_cents": 0}]
        assert account_balances(db, firm)["custody:default"] == [
            {"currency": "USD", "balance_cents": 0}]
        assert len(db.execute(select(models.Journal)).scalars().all()) == 2
        assert verify_chain(db, firm)["intact"] is True


def test_verification_detects_tampered_posting(factory, firm):
    with factory() as db:
        _movement(db, firm, amount=10000)
        db.commit()
        assert verify_chain(db, firm)["intact"] is True
    # simulate an attacker with direct DB access: drop the append-only
    # trigger, mutate a posting, restore the trigger
    with factory() as db:
        db.execute(text("DROP TRIGGER posting_no_update"))
        db.execute(text("UPDATE posting SET amount = 9999 WHERE id = 1"))
        db.execute(text(
            "CREATE TRIGGER posting_no_update BEFORE UPDATE ON posting "
            "BEGIN SELECT RAISE(ABORT, 'posting is append-only'); END"))
        db.commit()
    with factory() as db:
        report = verify_chain(db, firm)
        assert report["intact"] is False
        assert report["failures"]
        assert report["trial_balance_minor"] == -1


def test_duplicate_identity_returns_none(factory, firm):
    with factory() as db:
        first = _movement(db, firm, amount=10000, dedupe="same")
        second = _movement(db, firm, amount=10000, dedupe="same")
        assert first is not None
        assert second is None
        assert len(db.execute(select(models.Journal)).scalars().all()) == 1


def test_reversal_of_reversal_is_rejected(factory, firm):
    with factory() as db:
        original = _movement(db, firm, amount=10000)
        reversal = reverse_journal(db, firm, "t", original.id)
        with pytest.raises(ApiError):
            reverse_journal(db, firm, "t", reversal.id)
