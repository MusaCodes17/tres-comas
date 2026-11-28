"""FX routes: read the stored rate, and trigger a sync now.

Job: HTTP translation only; rules live in ``app/services/fx.py``. Reads are
read-only. The sync goes through ``fx.sync_rates`` and the registry (INV-7), so
a switched-off connection makes no call and answers 409.

Invariants upheld: INV-7, INV-9 (rate as a Decimal string).
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.connections import ConnectionDisabled, ConnectionNotConfigured, ProviderError
from app.connections.providers import boc_valet
from app.database import get_db
from app.jobs import toronto_today
from app.routers.deps import service_errors
from app.schemas.fx import FxRateOut, FxSyncIn, FxSyncOut, quote_out
from app.services import fx as fx_service

router = APIRouter(prefix="/api/fx", tags=["fx"])

NO_RATE_REASON = "no rate stored yet; switch on boc_valet in Connections"


@router.get("/latest", response_model=FxRateOut)
def latest(pair: str = "USD_CAD", db: Session = Depends(get_db)) -> FxRateOut:
    with service_errors(db):
        return quote_out(pair, fx_service.latest_rate(db, pair=pair), NO_RATE_REASON)


@router.get("/on", response_model=FxRateOut)
def on_date(date: date, pair: str = "USD_CAD", db: Session = Depends(get_db)) -> FxRateOut:
    with service_errors(db):
        quote = fx_service.rate_on_or_before(db, pair=pair, on_date=date)
        return quote_out(pair, quote, "no rate stored on or before that date")


@router.post("/sync", response_model=FxSyncOut)
def sync(body: FxSyncIn, db: Session = Depends(get_db)) -> FxSyncOut:
    db.rollback()  # sync_rates -> connections.call refuses pending changes
    try:
        with service_errors(db):
            inserted = fx_service.sync_rates(db, pair=body.pair, today=toronto_today())
    except (ConnectionDisabled, ConnectionNotConfigured) as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"{boc_valet.CONNECTION_NAME} is switched off or not configured",
        ) from exc
    except ProviderError as exc:
        db.rollback()
        raise HTTPException(status_code=502, detail="FX provider failed") from exc
    return FxSyncOut(pair=body.pair, inserted=inserted)
