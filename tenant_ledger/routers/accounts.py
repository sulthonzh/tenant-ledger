from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import TenantContext, get_db, require_advisor
from ..queries import list_accounts
from ..schemas import AccountOut

router = APIRouter(prefix="/v1", tags=["accounts"])


@router.get("/accounts", response_model=list[AccountOut])
def list_accounts_endpoint(
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> list[AccountOut]:
    return [AccountOut(**row) for row in list_accounts(db, tenant.firm_id)]
