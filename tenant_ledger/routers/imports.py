from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import config
from ..auth import TenantContext, get_db, require_advisor
from ..errors import bad_request
from ..schemas import ImportRequest, ImportResponse
from ..service import process_import

router = APIRouter(prefix="/v1", tags=["imports"])


@router.post("/imports", response_model=ImportResponse)
def create_import(payload: ImportRequest,
                  tenant: TenantContext = Depends(require_advisor),
                  db: Session = Depends(get_db)) -> ImportResponse:
    if not payload.rows:
        raise bad_request("rows must not be empty")
    if len(payload.rows) > config.MAX_IMPORT_ROWS:
        raise bad_request(f"rows exceeds the {config.MAX_IMPORT_ROWS}-row limit")
    response = process_import(db, tenant.firm_id, tenant.label, payload.rows)
    db.commit()
    return response
