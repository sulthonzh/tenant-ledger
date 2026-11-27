import datetime as dt

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import config
from ..auth import TenantContext, get_db, get_tenant, require_advisor
from ..errors import not_found
from ..models import Account, Posting
from ..queries import (client_view, get_client_account, list_clients,
                       summary)
from ..schemas import (BalanceResponse, ClientDetail, ClientPage,
                       SummaryResponse)

router = APIRouter(prefix="/v1", tags=["clients"])


@router.get("/clients", response_model=ClientPage)
def list_clients_endpoint(before_id: int | None = None,
                          limit: int = config.DEFAULT_PAGE_LIMIT,
                          tenant: TenantContext = Depends(require_advisor),
                          db: Session = Depends(get_db)) -> ClientPage:
    return ClientPage(**list_clients(db, tenant.firm_id, before_id,
                                     config.clamp_limit(limit)))


@router.get("/clients/{ref}", response_model=ClientDetail,
            response_model_exclude_none=True)
def get_client_endpoint(ref: str,
                        tenant: TenantContext = Depends(get_tenant),
                        db: Session = Depends(get_db)) -> ClientDetail:
    account = get_client_account(db, tenant.firm_id, ref)
    if account is None:
        raise not_found(f"client '{ref}' not found")
    balances = client_view(db, tenant.firm_id, ref)
    journal_count = None
    if tenant.is_advisor:
        journal_count = int(db.execute(
            select(func.count(func.distinct(Posting.journal_id)))
            .where(Posting.account_id == account.id)).scalar() or 0)
    return ClientDetail(ref=ref, created_at=account.created_at,
                        balances=balances, journal_count=journal_count)


@router.get("/clients/{ref}/balance", response_model=BalanceResponse)
def get_balance_endpoint(ref: str, as_of: dt.date | None = None,
                         include_pending: bool = False,
                         tenant: TenantContext = Depends(get_tenant),
                         db: Session = Depends(get_db)) -> BalanceResponse:
    account = get_client_account(db, tenant.firm_id, ref)
    if account is None:
        raise not_found(f"client '{ref}' not found")
    as_of = as_of or dt.date.today()
    return BalanceResponse(
        client_ref=ref, as_of=as_of.isoformat(),
        balances=client_view(db, tenant.firm_id, ref, as_of.isoformat(),
                             include_pending))


@router.get("/clients/{ref}/summary", response_model=SummaryResponse)
def get_summary_endpoint(ref: str,
                         date_from: dt.date | None = Query(
                             default=None, alias="from"),
                         date_to: dt.date | None = Query(
                             default=None, alias="to"),
                         tenant: TenantContext = Depends(require_advisor),
                         db: Session = Depends(get_db)) -> SummaryResponse:
    account = get_client_account(db, tenant.firm_id, ref)
    if account is None:
        raise not_found(f"client '{ref}' not found")
    return SummaryResponse(
        client_ref=ref,
        rows=summary(db, tenant.firm_id, ref, date_from,
                     date_to or dt.date.today()))
