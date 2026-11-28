"""Wealthsimple activity CSV adapter (T5 parse half, F2).

Parses the activity export into ``ParsedRow`` objects. Pure: no database,
network or logging of values (balance is ignored entirely; error messages never
include amounts or quantities).

Invariants: INV-1 (file import only), INV-8 (the file has no account-number
column and none is read), INV-9 (all numbers go str -> Decimal, never float).
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import Decimal

from app.connections.client import TICKER_RE
from app.importers.base import (
    ImportFormatError,
    ParsedRow,
    ParseResult,
    RowError,
    SkippedRow,
)

HEADER = ["date", "transaction", "description", "amount", "balance", "currency"]

_NUM = r"\d[\d,]*(?:\.\d+)?"
_DATE = r"\d{4}-\d{2}-\d{2}"
_TRADE_RE = {
    "BUY": re.compile(
        rf"^.*?: Bought (?P<qty>{_NUM}) shares at \$(?P<price>{_NUM}) per share "
        rf"\(executed at (?P<date>{_DATE})\)$"
    ),
    "SELL": re.compile(
        rf"^.*?: Sold (?P<qty>{_NUM}) shares at \$(?P<price>{_NUM}) per share "
        rf"\(executed at (?P<date>{_DATE})\)$"
    ),
}
_DIV_RE = re.compile(r"^.*?: Cash dividend distribution\b")
_AMOUNT_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_DATE_RE = re.compile(rf"^{_DATE}$")
_LENDING_REASON = "securities lending, no economic effect"


def _dec(text: str) -> Decimal | None:
    """str -> Decimal after removing thousands commas; None if malformed."""
    cleaned = text.strip().replace(",", "")
    if not _AMOUNT_RE.match(cleaned):
        return None
    return Decimal(cleaned)


def _date(text: str) -> date | None:
    text = text.strip()
    if not _DATE_RE.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


class WealthsimpleActivityAdapter:
    name = "wealthsimple"
    file_kind = "activity"

    def parse(self, content: str) -> ParseResult:
        """Parse an activity export.

        Raises:
            ImportFormatError: the header is not the activity header.
        """
        reader = csv.reader(io.StringIO(content.lstrip("﻿"), newline=""))
        try:
            header = next(reader)
        except StopIteration:
            header = []
        if [h.strip().lower() for h in header] != HEADER:
            raise ImportFormatError("not a Wealthsimple activity export (unexpected header)")

        rows: list[ParsedRow] = []
        skipped: list[SkippedRow] = []
        errors: list[RowError] = []
        prev_line = reader.line_num
        for fields in reader:
            line_no = prev_line + 1
            prev_line = reader.line_num
            if not fields or all(not f.strip() for f in fields):
                continue
            code = fields[1].strip() if len(fields) > 1 else ""
            if len(fields) != len(HEADER):
                errors.append(RowError(line_no, code, "wrong number of columns"))
                continue
            outcome = self._parse_row(line_no, fields)
            if isinstance(outcome, ParsedRow):
                rows.append(outcome)
            elif isinstance(outcome, SkippedRow):
                skipped.append(outcome)
            else:
                errors.append(outcome)
        return ParseResult(tuple(rows), tuple(skipped), tuple(errors))

    def _parse_row(self, line_no: int, fields: list[str]) -> ParsedRow | SkippedRow | RowError:
        date_s, code_raw, desc, amount_s, _balance, currency = fields
        code = code_raw.strip()
        key = code.upper()

        def err(msg: str) -> RowError:
            return RowError(line_no, code, msg)

        if key not in ("BUY", "SELL", "DIV", "RECALL", "LOAN"):
            return err(f"unrecognised transaction code '{code}'")

        amount = _dec(amount_s)
        if amount is None:
            return err("amount is not a valid decimal")

        if key in ("RECALL", "LOAN"):
            if amount != 0:
                return err(f"{key} row has a non-zero amount")
            return SkippedRow(line_no, code, _LENDING_REASON)

        currency = currency.strip()
        if not _CURRENCY_RE.match(currency):
            return err("currency is not a 3-letter uppercase code")
        file_date = _date(date_s)
        if file_date is None:
            return err("date is not a valid YYYY-MM-DD date")

        desc = desc.strip()
        ticker, sep, _rest = desc.partition(" - ")
        ticker = ticker.strip()
        if not sep or not TICKER_RE.match(ticker):
            return err(f"description does not match the {key} format")

        if key == "DIV":
            if not _DIV_RE.match(desc.partition(" - ")[2]):
                return err("description does not match the DIV format")
            if amount <= 0:
                return err(f"DIV amount must be positive (ticker {ticker})")
            return ParsedRow(line_no, "dividend", ticker, None, None, amount, currency, file_date)

        m = _TRADE_RE[key].match(desc.partition(" - ")[2])
        if not m:
            return err(f"description does not match the {key} format")
        if key == "BUY" and amount >= 0:
            return err(f"BUY amount must be negative (ticker {ticker})")
        if key == "SELL" and amount <= 0:
            return err(f"SELL amount must be positive (ticker {ticker})")
        quantity, price = _dec(m["qty"]), _dec(m["price"])
        executed = _date(m["date"])
        if quantity is None or price is None:
            return err("quantity or price is not a valid decimal")
        if executed is None:
            return err("executed date is not a valid date")
        if quantity <= 0:
            return err(f"quantity must be positive (ticker {ticker})")
        return ParsedRow(
            line_no, key.lower(), ticker, quantity, price, abs(amount), currency, executed
        )
