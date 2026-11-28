"""Tests for importers/wealthsimple.py (T5 parse half). Synthetic fixtures only."""

import dataclasses
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from app.importers.base import ImportFormatError, ParsedRow
from app.importers.wealthsimple import WealthsimpleActivityAdapter

FIX = Path(__file__).parent / "fixtures" / "wealthsimple"
HDR = "date,transaction,description,amount,balance,currency\n"
adapter = WealthsimpleActivityAdapter()


def load(name):
    return (FIX / name).read_text(encoding="utf-8")


@pytest.fixture
def basic():
    return adapter.parse(load("activity_basic.csv"))


def buy_line(ticker="XEQT", qty="1.0000", price="$30.00", amount="-30.00", executed="2026-03-02"):
    return (f'2026-03-03,BUY,"{ticker} - Some Fund: Bought {qty} shares at {price} per share '
            f'(executed at {executed})","{amount}",0.0,CAD\n')


def test_adapter_identity():
    assert (adapter.name, adapter.file_kind) == ("wealthsimple", "activity")


def test_buy_parsed_with_executed_date(basic):
    r = basic.rows[0]
    assert (r.line_no, r.type, r.ticker) == (2, "buy", "XEQT")
    assert (r.quantity, r.price, r.amount, r.currency) == (D("2.5000"), D("30.00"), D("75.00"), "CAD")
    assert r.trade_date == date(2026, 2, 26)  # executed date, not the date column (02-27)


def test_sell_parsed_with_executed_date(basic):
    r = next(x for x in basic.rows if x.type == "sell")
    assert (r.ticker, r.quantity, r.price, r.amount) == ("XEQT", D("1.0000"), D("31.00"), D("31.00"))
    assert r.trade_date == date(2026, 3, 4)


def test_dividend_uses_date_column_and_has_no_quantity(basic):
    r = next(x for x in basic.rows if x.type == "dividend")
    assert (r.ticker, r.quantity, r.price, r.amount) == ("ZCB", None, None, D("4.25"))
    assert r.trade_date == date(2026, 3, 10)


def test_recall_skipped(basic):
    assert len(basic.skipped) == 1
    s = basic.skipped[0]
    assert (s.line_no, s.code, s.reason) == (8, "RECALL", "securities lending, no economic effect")
    assert not basic.errors


def test_thousands_commas_dotted_ticker_and_integer_quantity(basic):
    r = next(x for x in basic.rows if x.ticker == "ZUAG.F")
    assert (r.quantity, r.price, r.amount) == (D("10"), D("1234.50"), D("12345.00"))


def test_loan_with_nonzero_amount_is_error():
    res = adapter.parse(HDR + '2026-03-01,LOAN,"XGRO - X: Loan of 1 shares",5.00,0,CAD\n')
    assert [e.line_no for e in res.errors] == [2] and not res.skipped


def test_identical_rows_both_returned(basic):
    twins = [r for r in basic.rows if r.line_no in (4, 5)]
    assert len(twins) == 2
    assert dataclasses.replace(twins[0], line_no=0) == dataclasses.replace(twins[1], line_no=0)


def test_bom_header_and_case_and_whitespace():
    text = "﻿ Date , Transaction,DESCRIPTION,amount,Balance,currency \n" + buy_line()
    res = adapter.parse(text)
    assert len(res.rows) == 1 and not res.errors


def test_blank_trailing_lines_ignored():
    res = adapter.parse(HDR + buy_line() + "\n\n")
    assert len(res.rows) == 1 and not res.errors


@pytest.mark.parametrize("text", ["", "a,b,c\n1,2,3\n", "date,transaction,description,amount,currency\n"])
def test_wrong_header_raises(text):
    with pytest.raises(ImportFormatError, match="not a Wealthsimple activity export"):
        adapter.parse(text)
    assert issubclass(ImportFormatError, ValueError)


def test_bad_rows_reported_with_line_numbers():
    res = adapter.parse(load("activity_bad.csv"))
    got = {e.line_no: (e.code, e.message) for e in res.errors}
    assert set(got) == {2, 3, 4, 5}
    assert got[2] == ("WIRE", "unrecognised transaction code 'WIRE'")
    assert "BUY amount must be negative" in got[3][1]
    assert got[4][1] == "description does not match the BUY format"
    assert "date" in got[5][1]
    assert [r.line_no for r in res.rows] == [6]  # the good row still parses


def test_error_messages_never_leak_numbers():
    res = adapter.parse(load("activity_bad.csv"))
    for e in res.errors:
        for secret in ("30.00", "10.00", "5.00", "4.25"):
            assert secret not in e.message


@pytest.mark.parametrize("line", [
    buy_line(qty="0"),
    buy_line(qty="abc"),
    buy_line(executed="2026-02-30"),
    '2026-03-03,BUY,"no separator here",-1.00,0,CAD\n',
    '2026-03-03,BUY,"XEQT - Fund: Bought 1 shares at $1 per share (executed at 2026-03-02)",-1.00,0,cad\n',
    '2026-03-03,BUY,"XEQT - Fund: Bought 1 shares at $1 per share (executed at 2026-03-02)",NaN,0,CAD\n',
    '2026-03-03,SELL,"XEQT - Fund: Sold 1 shares at $1 per share (executed at 2026-03-02)",-1.00,0,CAD\n',
    '2026-03-03,DIV,"ZCB - Fund: Cash dividend distribution, x",-1.00,0,CAD\n',
    '2026-03-03,BUY,"too,few\n',
])
def test_row_errors_collected_not_raised(line):
    res = adapter.parse(HDR + line)
    assert len(res.errors) == 1 and not res.rows
    assert res.errors[0].line_no == 2


def test_inv9_wealthsimple_parser_yields_decimals_only(basic):
    assert basic.rows
    for r in basic.rows:
        assert isinstance(r.amount, D)
        for v in (r.quantity, r.price):
            assert v is None or isinstance(v, D)
        assert not any(isinstance(getattr(r, f.name), float) for f in dataclasses.fields(r))


def test_inv8_wealthsimple_rows_carry_no_account_number():
    names = {f.name for f in dataclasses.fields(ParsedRow)}
    assert not any("account" in n for n in names)
