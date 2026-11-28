"""Import request and response schemas.

INV-8: ``ImportRequest`` forbids extra fields, so no account number or other
identifier can be sent; the account is in the URL. INV-9: decimals leave the API
as strings via ``dec_str``. The dedup ``natural_key`` is internal and not exposed.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.importers.base import RowError, SkippedRow
from app.models import ImportBatch
from app.schemas import dec_str
from app.services.imports import ImportPreview, ImportResult, PlannedRow


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: Literal["wealthsimple"] = "wealthsimple"
    content: str


class PlannedRowOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_no: int
    status: Literal["new", "duplicate"]
    type: str
    ticker: str
    security_id: int
    quantity: str | None
    price: str | None
    amount: str
    currency: str
    trade_date: date

    @classmethod
    def from_row(cls, row: PlannedRow) -> "PlannedRowOut":
        return cls(
            line_no=row.line_no,
            status=row.status,
            type=row.type,
            ticker=row.ticker,
            security_id=row.security_id,
            quantity=dec_str(row.quantity),
            price=dec_str(row.price),
            amount=dec_str(row.amount),
            currency=row.currency,
            trade_date=row.trade_date,
        )


class SkippedRowOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_no: int
    code: str
    reason: str

    @classmethod
    def from_row(cls, row: SkippedRow) -> "SkippedRowOut":
        return cls(line_no=row.line_no, code=row.code, reason=row.reason)


class RowErrorOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_no: int
    code: str
    message: str

    @classmethod
    def from_row(cls, row: RowError) -> "RowErrorOut":
        return cls(line_no=row.line_no, code=row.code, message=row.message)


class ImportCountsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new: int
    duplicate: int
    skipped: int
    rejected: int


class ImportPreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    already_imported: bool
    existing_batch_id: int | None
    counts: ImportCountsOut
    rows: list[PlannedRowOut]
    skipped: list[SkippedRowOut]
    errors: list[RowErrorOut]

    @classmethod
    def from_preview(cls, preview: ImportPreview) -> "ImportPreviewOut":
        return cls(
            already_imported=preview.already_imported,
            existing_batch_id=preview.existing_batch_id,
            counts=ImportCountsOut(
                new=sum(1 for r in preview.rows if r.status == "new"),
                duplicate=sum(1 for r in preview.rows if r.status == "duplicate"),
                skipped=len(preview.skipped),
                rejected=len(preview.errors),
            ),
            rows=[PlannedRowOut.from_row(r) for r in preview.rows],
            skipped=[SkippedRowOut.from_row(s) for s in preview.skipped],
            errors=[RowErrorOut.from_row(e) for e in preview.errors],
        )


class ImportResultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_id: int
    already_imported: bool
    rows_new: int
    rows_duplicate: int
    rows_skipped: int

    @classmethod
    def from_result(cls, result: ImportResult) -> "ImportResultOut":
        return cls(
            batch_id=result.batch_id,
            already_imported=result.already_imported,
            rows_new=result.rows_new,
            rows_duplicate=result.rows_duplicate,
            rows_skipped=result.rows_skipped,
        )


class ImportBatchOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    adapter: str
    file_kind: str
    status: str
    rows_parsed: int
    rows_new: int
    rows_duplicate: int
    rows_rejected: int
    created_at: datetime

    @classmethod
    def from_row(cls, row: ImportBatch) -> "ImportBatchOut":
        return cls(
            id=row.id,
            adapter=row.adapter,
            file_kind=row.file_kind,
            status=row.status,
            rows_parsed=row.rows_parsed,
            rows_new=row.rows_new,
            rows_duplicate=row.rows_duplicate,
            rows_rejected=row.rows_rejected,
            created_at=row.created_at,
        )
