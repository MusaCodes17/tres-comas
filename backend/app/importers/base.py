"""Importer interface and result types (D-7).

An adapter only parses: it takes file text and returns rows. It never writes,
holds no session, makes no network call and never touches the ledger; a later
service passes the parsed rows to ``ledger.record_transaction``.

Invariants upheld here:
- INV-8: ``ParsedRow`` has no account field. Exports carry no account number
  and none is ever added; the account is chosen by nickname at upload.
- INV-9: every quantity, price and amount is a ``Decimal`` built from a string,
  never a float, and travels with its currency.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol


class ImportFormatError(ValueError):
    """The file as a whole is not in the adapter's format (e.g. wrong header)."""


@dataclass(frozen=True)
class ParsedRow:
    """One importable transaction. ``amount`` is a non-negative magnitude."""

    line_no: int  # 1-based file line; the header is line 1
    type: str  # "buy" | "sell" | "dividend"
    ticker: str
    quantity: Decimal | None
    price: Decimal | None
    amount: Decimal
    currency: str
    trade_date: date


@dataclass(frozen=True)
class SkippedRow:
    """A recognised row with no economic effect; ``code`` is the raw code."""

    line_no: int
    code: str
    reason: str


@dataclass(frozen=True)
class RowError:
    """A row that could not be parsed; the message never carries amounts."""

    line_no: int
    code: str
    message: str


@dataclass(frozen=True)
class ParseResult:
    rows: tuple[ParsedRow, ...]
    skipped: tuple[SkippedRow, ...]
    errors: tuple[RowError, ...]


class ImportAdapter(Protocol):
    name: str
    file_kind: str

    def parse(self, content: str) -> ParseResult:
        """Parse file text. Raises ImportFormatError for a wrong file type."""
        ...
