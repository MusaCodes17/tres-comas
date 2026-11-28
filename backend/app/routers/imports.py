"""Import routes: preview, import, list batches.

Job: HTTP only. The service owns the rules; this router owns the commit. Preview
is read-only and always rolls back. Every transaction is written by
``services.imports`` through the ledger (INV-2). Requests are JSON, not
multipart, and carry no account identifier beyond the URL id (INV-8).
"""

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.routers.deps import service_errors
from app.schemas.imports import (
    ImportBatchOut,
    ImportPreviewOut,
    ImportRequest,
    ImportResultOut,
    RowErrorOut,
)
from app.services import imports as imports_service

router = APIRouter(prefix="/api", tags=["imports"])


def _adapter(name: str):
    try:
        return imports_service.ADAPTERS[name]
    except KeyError:
        raise ValueError(f"unknown adapter '{name}'") from None


@router.post("/accounts/{account_id}/imports/preview", response_model=ImportPreviewOut)
def preview_import(
    account_id: int, body: ImportRequest, db: Session = Depends(get_db)
) -> ImportPreviewOut:
    with service_errors(db):
        preview = imports_service.preview_import(
            db, account_id=account_id, adapter=_adapter(body.adapter), content=body.content
        )
        out = ImportPreviewOut.from_preview(preview)
        db.rollback()  # read-only: nothing to keep
        return out


@router.post("/accounts/{account_id}/imports", status_code=201, response_model=ImportResultOut)
def run_import(
    account_id: int,
    body: ImportRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> ImportResultOut:
    with service_errors(db):
        try:
            result = imports_service.run_import(
                db, account_id=account_id, adapter=_adapter(body.adapter), content=body.content
            )
        except imports_service.ImportRejected as exc:
            db.rollback()
            raise HTTPException(
                status_code=422,
                detail={
                    "message": str(exc),
                    "errors": [RowErrorOut.from_row(e).model_dump() for e in exc.errors],
                },
            ) from exc
        db.commit()
        if result.already_imported:
            response.status_code = 200
        return ImportResultOut.from_result(result)


@router.get("/accounts/{account_id}/imports", response_model=list[ImportBatchOut])
def list_batches(account_id: int, db: Session = Depends(get_db)) -> list[ImportBatchOut]:
    with service_errors(db):
        return [
            ImportBatchOut.from_row(b)
            for b in imports_service.list_batches(db, account_id=account_id)
        ]
