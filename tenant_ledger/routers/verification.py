from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import TenantContext, get_db, require_advisor
from ..journals import verify_chain
from ..schemas import VerificationReport

router = APIRouter(prefix="/v1", tags=["verification"])


@router.get("/verification", response_model=VerificationReport)
def verification_endpoint(
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> VerificationReport:
    return VerificationReport(**verify_chain(db, tenant.firm_id))
