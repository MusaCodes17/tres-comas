"""Broker file import: turn a parsed activity file into ledger transactions (T5 write half, F2).

Job: take file text and an adapter, resolve each parsed row to a security,
compute a stable dedup key, and either preview the outcome or record it. Parsing
lives in ``importers/`` (adapters never write); every transaction is born in
``ledger.record_transaction`` with ``source="import"``.

Invariants upheld:
    INV-1  File import only; nothing here reaches a broker or the network.
    INV-2  Transactions are written solely through ``ledger.record_transaction``.
           Positions are derived, never set, by an import.
    INV-8  No account number exists in the file, the rows or any result; the
           account is chosen by id (nickname) by the caller.
    INV-9  Quantities, prices and amounts stay ``Decimal`` end to end; the dedup
           key normalises them as strings, never through float.

Rules:
    - ``preview_import`` never writes: it only reads, so a caller may roll back.
    - ``run_import`` is all-or-nothing: the first row the ledger refuses raises
      ``ImportRejected`` and the caller rolls the session back, leaving no batch
      and no transaction. This module flushes and never commits; the router owns
      the commit.
    - Idempotent (D-29): a file whose sha256 matches an existing batch is a
      no-op; a row whose ``natural_key`` already exists on any transaction
      (voided or not) is a duplicate and is skipped. Identical rows within one
      file differ by an occurrence counter, so both import.
    - Logging carries batch id and counts only, never tickers, quantities or
      amounts.
"""

from __future__ import annotations

import csv
import hashlib
import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.importers.base import ImportAdapter, ParsedRow, RowError, SkippedRow
from app.importers.wealthsimple import WealthsimpleActivityAdapter
from app.models import Account, ImportBatch, Security, Transaction
from app.services import ledger

logger = logging.getLogger(__name__)

ADAPTERS: dict[str, ImportAdapter] = {"wealthsimple": WealthsimpleActivityAdapter()}
MAX_CONTENT_CHARS = 2_000_000

_ROW_CODE = {"buy": "BUY", "sell": "SELL", "dividend": "DIV"}
# Same-day order: buys before dividends before sells, so a sell never precedes
# the buy that funds it.
_RANK = {"buy": 0, "dividend": 1, "sell": 2}
_KEY_CHUNK = 500


@dataclass(frozen=True)
class PlannedRow:
    """A parsed row resolved to a security, with its dedup key and status."""

    line_no: int
    status: Literal["new", "duplicate"]
    type: str
    ticker: str
    security_id: int
    quantity: Decimal | None
    price: Decimal | None
    amount: Decimal
    currency: str
    trade_date: date
    natural_key: str


@dataclass(frozen=True)
class ImportPreview:
    file_hash: str
    already_imported: bool
    existing_batch_id: int | None
    rows: tuple[PlannedRow, ...]
    skipped: tuple[SkippedRow, ...]
    errors: tuple[RowError, ...]


@dataclass(frozen=True)
class ImportResult:
    batch_id: int
    already_imported: bool
    rows_new: int
    rows_duplicate: int
    rows_skipped: int


class ImportRejected(ValueError):
    """The import was refused as a whole; ``errors`` says which rows and why."""

    def __init__(self, message: str, errors: tuple[RowError, ...]) -> None:
        super().__init__(message)
        self.errors = errors


def _norm(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _resolve(db: Session, ticker: str, cache: dict[str, list[Security]]) -> list[Security]:
    key = ticker.upper()
    if key not in cache:
        cache[key] = list(
            db.scalars(
                select(Security)
                .where(func.upper(Security.ticker) == key)
                .order_by(Security.id)
            )
        )
    return cache[key]


def _existing_keys(db: Session, keys: list[str]) -> set[str]:
    found: set[str] = set()
    for i in range(0, len(keys), _KEY_CHUNK):
        chunk = keys[i : i + _KEY_CHUNK]
        found.update(
            db.scalars(select(Transaction.natural_key).where(Transaction.natural_key.in_(chunk)))
        )
    return found


def preview_import(
    db: Session, *, account_id: int, adapter: ImportAdapter, content: str
) -> ImportPreview:
    """Parse, resolve and classify every row without writing anything.

    Returns:
        The preview. ``errors`` holds parser errors first, then securities
        that are unknown, ambiguous or in another currency; rows with an error
        are absent from ``rows``.

    Raises:
        LookupError: The account does not exist.
        ValueError: The content is over ``MAX_CONTENT_CHARS``; ImportFormatError
            (a ValueError) when the file is not in the adapter's format.
    """
    if db.get(Account, account_id) is None:
        raise LookupError(f"account {account_id} not found")
    if len(content) > MAX_CONTENT_CHARS:
        raise ValueError(f"file is too large (over {MAX_CONTENT_CHARS} characters)")

    file_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    existing_batch_id = db.scalar(
        select(ImportBatch.id).where(ImportBatch.file_hash == file_hash)
    )

    try:
        parsed = adapter.parse(content)
    except csv.Error as exc:  # e.g. a field over the csv module's size limit
        raise ValueError(f"file is not valid CSV: {exc}") from exc
    errors: list[RowError] = list(parsed.errors)
    cache: dict[str, list[Security]] = {}
    seen: dict[str, int] = {}
    resolved: list[tuple[ParsedRow, Security, str]] = []

    for row in parsed.rows:
        code = _ROW_CODE.get(row.type, row.type.upper())
        matches = _resolve(db, row.ticker, cache)
        ticker_u = row.ticker.upper()
        if not matches:
            errors.append(
                RowError(
                    row.line_no,
                    code,
                    f"unknown security '{ticker_u}'; add it on the Securities screen first",
                )
            )
            continue
        if len(matches) > 1:
            errors.append(
                RowError(
                    row.line_no,
                    code,
                    f"ticker '{ticker_u}' matches {len(matches)} securities; "
                    "cannot tell which exchange",
                )
            )
            continue
        security = matches[0]
        if security.currency != row.currency:
            errors.append(
                RowError(
                    row.line_no,
                    code,
                    f"currency {row.currency} does not match security {ticker_u} "
                    f"({security.currency})",
                )
            )
            continue
        base = "|".join(
            [
                str(account_id),
                row.trade_date.isoformat(),
                row.type,
                f"{ticker_u}:{security.exchange}",
                _norm(row.quantity) if row.quantity is not None else "",
                _norm(row.amount),
                row.currency,
            ]
        )
        n = seen.get(base, 0)
        seen[base] = n + 1
        key = hashlib.sha256(f"{base}|{n}".encode("utf-8")).hexdigest()
        resolved.append((row, security, key))

    taken = _existing_keys(db, [key for _, _, key in resolved])
    planned = tuple(
        PlannedRow(
            line_no=row.line_no,
            status="duplicate" if key in taken else "new",
            type=row.type,
            ticker=row.ticker,
            security_id=security.id,
            quantity=row.quantity,
            price=row.price,
            amount=row.amount,
            currency=row.currency,
            trade_date=row.trade_date,
            natural_key=key,
        )
        for row, security, key in resolved
    )
    return ImportPreview(
        file_hash=file_hash,
        already_imported=existing_batch_id is not None,
        existing_batch_id=existing_batch_id,
        rows=planned,
        skipped=parsed.skipped,
        errors=tuple(errors),
    )


def run_import(
    db: Session, *, account_id: int, adapter: ImportAdapter, content: str
) -> ImportResult:
    """Record the new rows of a file as one batch; flush, never commit.

    The caller must roll back if this raises: nothing is safe to keep after a
    partial failure, and the batch row is flushed before the transactions.

    Returns:
        The result. An already-imported file returns the existing batch id with
        zero new and zero duplicate rows and writes nothing.

    Raises:
        LookupError: The account does not exist.
        ValueError: As for ``preview_import``.
        ImportRejected: Any row was rejected (parse, security or ledger rule).
            Nothing is kept once the caller rolls back.
    """
    preview = preview_import(db, account_id=account_id, adapter=adapter, content=content)
    if preview.already_imported:
        assert preview.existing_batch_id is not None
        return ImportResult(
            preview.existing_batch_id, True, 0, 0, len(preview.skipped)
        )
    if preview.errors:
        raise ImportRejected(
            f"{len(preview.errors)} rows rejected; nothing imported", preview.errors
        )

    batch = ImportBatch(
        account_id=account_id,
        adapter=adapter.name,
        file_kind=adapter.file_kind,
        file_hash=preview.file_hash,
        status="pending",
    )
    db.add(batch)
    db.flush()

    new_rows = [r for r in preview.rows if r.status == "new"]
    new_rows.sort(key=lambda r: (r.trade_date, _RANK.get(r.type, 1), r.line_no))
    for row in new_rows:
        fields: dict[str, object] = {"security_id": row.security_id}
        if row.type in ("buy", "sell"):
            fields["quantity"] = row.quantity
            fields["price"] = row.price
        try:
            ledger.record_transaction(
                db,
                account_id=account_id,
                type=row.type,
                amount=row.amount,
                currency=row.currency,
                trade_date=row.trade_date,
                source="import",
                import_batch_id=batch.id,
                natural_key=row.natural_key,
                **fields,
            )
        except (ValueError, TypeError) as exc:
            raise ImportRejected(
                "1 rows rejected; nothing imported",
                (RowError(row.line_no, _ROW_CODE.get(row.type, row.type.upper()), str(exc)),),
            ) from exc

    batch.rows_parsed = len(preview.rows)
    batch.rows_new = len(new_rows)
    batch.rows_duplicate = len(preview.rows) - len(new_rows)
    batch.rows_rejected = 0
    batch.status = "imported"
    db.flush()
    logger.info(
        "import batch %s: %s new, %s duplicate, %s skipped",
        batch.id,
        batch.rows_new,
        batch.rows_duplicate,
        len(preview.skipped),
    )
    return ImportResult(
        batch.id, False, batch.rows_new, batch.rows_duplicate, len(preview.skipped)
    )


def list_batches(db: Session, *, account_id: int) -> list[ImportBatch]:
    """Import batches of one account, newest first.

    Raises:
        LookupError: The account does not exist.
    """
    if db.get(Account, account_id) is None:
        raise LookupError(f"account {account_id} not found")
    return list(
        db.scalars(
            select(ImportBatch)
            .where(ImportBatch.account_id == account_id)
            .order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
        )
    )
