import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from tenant_ledger import models
from tenant_ledger.db import init_db, make_engine, make_sessionmaker
from tenant_ledger.service import provision_firm


@pytest.fixture()
def factory(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/ledger.db")
    init_db(engine)
    return make_sessionmaker(engine)


def test_provision_creates_firm_and_hashed_keys(factory):
    result = provision_firm(factory, "Acme Advisory", with_support=True)
    assert result["firm_id"] == "acme-advisory"
    assert set(result["api_keys"]) == {"advisor", "support"}
    with factory() as db:
        firm = db.get(models.Firm, "acme-advisory")
        assert firm.name == "Acme Advisory"
        keys = db.execute(
            select(models.ApiKey).where(models.ApiKey.firm_id == firm.id)
        ).scalars().all()
        assert len(keys) == 2
        for key in keys:
            assert key.key_hash != result["api_keys"][key.role]
            assert key.label == f"{firm.id}/{key.role}"


def test_provision_rejects_duplicate_firm(factory):
    provision_firm(factory, "Acme Advisory")
    with pytest.raises(ValueError):
        provision_firm(factory, "Acme Advisory")


def _journal(db, expected_legs=2, dedupe_hash="h1"):
    row = models.Journal(
        firm_id="f", type="deposit", client_ref="C-001", currency="USD",
        occurred_on="2026-01-01", source="api", dedupe_hash=dedupe_hash,
        expected_legs=expected_legs, prev_hash="0" * 64, entry_hash="e1",
        created_by="t")
    db.add(row)
    db.flush()
    return row


def _posting(db, journal_id, account_id, direction, amount):
    db.add(models.Posting(journal_id=journal_id, account_id=account_id,
                          direction=direction, amount=amount))


@pytest.fixture()
def accounts(factory):
    with factory() as db:
        db.execute(insert(models.Firm).values(id="f", name="F"))
        db.flush()
        custody = models.Account(firm_id="f", kind="custody", ref=None,
                                 currency="USD", code="custody:default")
        client = models.Account(firm_id="f", kind="client", ref="C-001",
                                currency="USD", code="client:C-001")
        fees = models.Account(firm_id="f", kind="income", ref=None,
                              currency="USD", code="income:fees")
        db.add_all([custody, client, fees])
        db.commit()
        ids = {}
        for account in (custody, client, fees):
            ids[account.code] = account.id
        return ids


def test_balanced_journal_is_accepted(factory, accounts):
    with factory() as db:
        journal = _journal(db)
        _posting(db, journal.id, accounts["custody:default"], "debit", 100)
        _posting(db, journal.id, accounts["client:C-001"], "credit", 100)
        db.commit()
    with factory() as db:
        legs = db.execute(select(models.Posting)).scalars().all()
        assert len(legs) == 2


def test_unbalanced_journal_is_rejected_at_the_final_leg(factory, accounts):
    with pytest.raises(IntegrityError, match="balance to zero"):
        with factory() as db:
            journal = _journal(db)
            _posting(db, journal.id, accounts["custody:default"], "debit", 100)
            _posting(db, journal.id, accounts["client:C-001"], "credit", 90)
            db.commit()
    with factory() as db:
        assert db.execute(select(models.Posting)).scalars().first() is None


def test_extra_leg_beyond_expected_is_rejected(factory, accounts):
    with factory() as db:
        journal = _journal(db)
        _posting(db, journal.id, accounts["custody:default"], "debit", 100)
        _posting(db, journal.id, accounts["client:C-001"], "credit", 100)
        db.commit()
    with pytest.raises(IntegrityError, match="exceeds journal leg count"):
        with factory() as db:
            journal_id = db.execute(
                select(models.Journal.id)).scalar_one()
            _posting(db, journal_id, accounts["income:fees"], "credit", 100)
            db.commit()


def test_duplicate_account_leg_within_a_journal_is_rejected(factory, accounts):
    with pytest.raises(IntegrityError):
        with factory() as db:
            journal = _journal(db, expected_legs=2, dedupe_hash="h2")
            _posting(db, journal.id, accounts["custody:default"], "debit", 50)
            _posting(db, journal.id, accounts["custody:default"], "credit", 50)
            db.commit()


def test_append_only_triggers_block_content_changes_and_deletes(factory, accounts):
    with factory() as db:
        journal = _journal(db)
        _posting(db, journal.id, accounts["custody:default"], "debit", 100)
        _posting(db, journal.id, accounts["client:C-001"], "credit", 100)
        db.execute(insert(models.AuditEvent).values(
            firm_id="f", at="2026-01-01T00:00:00+00:00", actor="t",
            action="journal.create", entity_type="journal",
            entity_id="1", detail="{}"))
        db.commit()
    # content changes are blocked (hash, type, amount fields)
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(update(models.Journal).values(memo="tampered",
                                                     entry_hash="tampered"))
            db.commit()
    # status changes ARE allowed (lifecycle transitions)
    with factory() as db:
        db.execute(update(models.Journal).values(status="cancelled"))
        db.commit()
    # posting deletes are blocked
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(delete(models.Posting))
            db.commit()
    # audit log updates are blocked
    with pytest.raises(IntegrityError, match="append-only"):
        with factory() as db:
            db.execute(update(models.AuditEvent).values(actor="tampered"))
            db.commit()
