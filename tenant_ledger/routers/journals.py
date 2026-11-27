from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import config
from ..auth import TenantContext, get_db, require_advisor
from ..errors import not_found
from ..journals import reverse_journal
from ..queries import get_client_account, journal_page, journal_with_legs
from ..schemas import JournalOut, JournalPage
from ..service import create_movement

router = APIRouter(prefix="/v1", tags=["journals"])


@router.post("/journals", response_model=JournalOut)
def create_journal_endpoint(payload: dict,
                            tenant: TenantContext = Depends(require_advisor),
                            db: Session = Depends(get_db)) -> JournalOut:
    journal = create_movement(db, tenant.firm_id, tenant.label, payload)
    db.commit()
    return journal


@router.post("/journals/{journal_id}/reverse", response_model=JournalOut)
def reverse_journal_endpoint(journal_id: int,
                             tenant: TenantContext = Depends(require_advisor),
                             db: Session = Depends(get_db)) -> JournalOut:
    reversal = reverse_journal(db, tenant.firm_id, tenant.label, journal_id)
    db.commit()
    return journal_with_legs(db, reversal)


@router.get("/clients/{ref}/journals", response_model=JournalPage)
def list_client_journals(ref: str, before_id: int | None = None,
                         limit: int = 100,
                         tenant: TenantContext = Depends(require_advisor),
                         db: Session = Depends(get_db)) -> JournalPage:
    if get_client_account(db, tenant.firm_id, ref) is None:
        raise not_found(f"client '{ref}' not found")
    return journal_page(db, tenant.firm_id, ref, before_id,
                        config.clamp_limit(limit))
