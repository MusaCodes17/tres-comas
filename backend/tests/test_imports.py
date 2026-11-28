"""Service-level tests for the import write path (T5, F2; INV-2, INV-8, INV-9).

Synthetic data only: made-up tickers' quantities and prices.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.importers.base import ImportFormatError
from app.importers.wealthsimple import WealthsimpleActivityAdapter
from app.models import Account, ImportBatch, Security, Transaction
from app.services import imports, ledger, positions

ADAPTER = WealthsimpleActivityAdapter()
HEADER = "date,transaction,description,amount,balance,currency\n"


def _buy(day, qty, price, ticker="XEQT", currency="CAD"):
    amount = format(Decimal(qty) * Decimal(price), "f")
    return (
        f'{day},BUY,"{ticker} - Example Fund: Bought {qty} shares at ${price} per share '
        f'(executed at {day})",-{amount},0.00,{currency}\n'
    )


def _sell(day, qty, price, ticker="XEQT", currency="CAD"):
    amount = format(Decimal(qty) * Decimal(price), "f")
    return (
        f'{day},SELL,"{ticker} - Example Fund: Sold {qty} shares at ${price} per share '
        f'(executed at {day})",{amount},0.00,{currency}\n'
    )


def _div(day, amount, ticker="ZCB", currency="CAD"):
    return (
        f'{day},DIV,"{ticker} - Example Bond: Cash dividend distribution, received on {day}, '
        f'record date of {day}",{amount},0.00,{currency}\n'
    )


def _file(*rows):
    return HEADER + "".join(rows)


@pytest.fixture
def world(session):
    tfsa = Account(nickname="TFSA", type="tfsa")
    rrsp = Account(nickname="RRSP", type="rrsp")
    xeqt = Security(ticker="XEQT", exchange="TSX", currency="CAD", kind="etf")
    zcb = Security(ticker="ZCB", exchange="TSX", currency="CAD", kind="etf")
    session.add_all([tfsa, rrsp, xeqt, zcb])
    session.commit()
    return session, tfsa.id, rrsp.id, xeqt.id, zcb.id


def _count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def _run(session, account_id, content):
    result = imports.run_import(session, account_id=account_id, adapter=ADAPTER, content=content)
    session.commit()
    return result


A_ROWS = (_buy("2026-03-02", "1.5000", "30.00"), _buy("2026-03-03", "2.0000", "31.00"))


def test_import_creates_batch_and_import_source_rows(world):
    session, tfsa, _rrsp, xeqt, _zcb = world
    result = _run(session, tfsa, _file(*A_ROWS))
    assert (result.rows_new, result.rows_duplicate, result.already_imported) == (2, 0, False)
    batch = session.get(ImportBatch, result.batch_id)
    assert (batch.status, batch.rows_parsed, batch.rows_new, batch.rows_duplicate) == (
        "imported", 2, 2, 0,
    )
    assert (batch.adapter, batch.file_kind, batch.rows_rejected) == ("wealthsimple", "activity", 0)
    txs = session.scalars(select(Transaction)).all()
    assert {t.source for t in txs} == {"import"}
    assert {t.import_batch_id for t in txs} == {batch.id}
    assert all(t.natural_key and len(t.natural_key) == 64 for t in txs)


def test_f2_reupload_same_file_adds_zero_rows(world):
    session, tfsa, *_ = world
    content = _file(*A_ROWS)
    first = _run(session, tfsa, content)
    second = _run(session, tfsa, content)
    assert second.already_imported is True
    assert second.batch_id == first.batch_id
    assert (second.rows_new, second.rows_duplicate) == (0, 0)
    assert _count(session, Transaction) == 2
    assert _count(session, ImportBatch) == 1


def test_f2_overlapping_file_adds_zero_rows(world):
    session, tfsa, *_ = world
    _run(session, tfsa, _file(A_ROWS[0], A_ROWS[1]))
    overlap = _file(A_ROWS[1], _buy("2026-03-04", "1.0000", "32.00"))
    preview = imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=overlap)
    assert [r.status for r in preview.rows] == ["duplicate", "new"]
    result = _run(session, tfsa, overlap)
    assert (result.rows_new, result.rows_duplicate, result.already_imported) == (1, 1, False)
    assert _count(session, Transaction) == 3
    batch = session.get(ImportBatch, result.batch_id)
    assert (batch.rows_parsed, batch.rows_new, batch.rows_duplicate) == (2, 1, 1)
    # A file made only of already-recorded rows (different bytes) adds nothing.
    only_dups = _file(A_ROWS[1], A_ROWS[0])
    result = _run(session, tfsa, only_dups)
    assert (result.rows_new, result.rows_duplicate) == (0, 2)
    assert _count(session, Transaction) == 3


def test_f2_identical_rows_in_file_both_import(world):
    session, tfsa, *_ = world
    same = _buy("2026-03-02", "1.0000", "30.00")
    result = _run(session, tfsa, _file(same, same))
    assert (result.rows_new, result.rows_duplicate) == (2, 0)
    assert _count(session, Transaction) == 2
    # A later file with three of them: the first two are known, only the third is new.
    result = _run(session, tfsa, _file(same, same, same))
    assert (result.rows_new, result.rows_duplicate) == (1, 2)
    assert _count(session, Transaction) == 3


def test_f2_import_reproduces_manual_positions(world):
    session, tfsa, rrsp, xeqt, zcb = world
    for day, kind, qty, price, amount in [
        (date(2026, 3, 2), "buy", "1.5000", "30.00", "45.00"),
        (date(2026, 3, 3), "buy", "2.2500", "31.20", "70.20"),
        (date(2026, 3, 5), "sell", "1.0000", "33.00", "33.00"),
    ]:
        ledger.record_transaction(
            session, account_id=tfsa, security_id=xeqt, type=kind, quantity=qty,
            price=price, amount=amount, currency="CAD", trade_date=day, source="manual",
        )
    ledger.record_transaction(
        session, account_id=tfsa, security_id=zcb, type="dividend", amount="4.25",
        currency="CAD", trade_date=date(2026, 3, 10), source="manual",
    )
    session.commit()
    content = _file(
        _buy("2026-03-02", "1.5000", "30.00"),
        _buy("2026-03-03", "2.2500", "31.20"),
        _sell("2026-03-05", "1.0000", "33.00"),
        _div("2026-03-10", "4.25"),
    )
    _run(session, rrsp, content)

    def derived(account_id):
        return [
            (p.security_id, p.currency, p.quantity, p.total_cost, p.realised_gain)
            for p in positions.get_positions(session, account_id=account_id, include_closed=True)
        ]

    assert derived(rrsp) == derived(tfsa)
    assert derived(rrsp)[0][2] == Decimal("2.7500")


def test_import_is_all_or_nothing(world):
    session, tfsa, *_ = world
    bad = _file(
        _buy("2026-03-02", "1.0000", "30.00"),
        _buy("2026-03-03", "1.0000", "30.00", ticker="NOPE"),
    )
    with pytest.raises(imports.ImportRejected) as exc:
        imports.run_import(session, account_id=tfsa, adapter=ADAPTER, content=bad)
    session.rollback()
    assert [e.line_no for e in exc.value.errors] == [3]
    assert _count(session, Transaction) == 0
    assert _count(session, ImportBatch) == 0


def test_import_is_all_or_nothing_when_ledger_refuses_midway(world):
    session, tfsa, *_ = world
    # Resolves fine, but the ledger refuses the oversell after the batch row and
    # the first buy were already flushed; the caller's rollback leaves nothing.
    content = _file(_buy("2026-03-02", "1.0000", "30.00"), _sell("2026-03-03", "2.0000", "30.00"))
    with pytest.raises(imports.ImportRejected) as exc:
        imports.run_import(session, account_id=tfsa, adapter=ADAPTER, content=content)
    session.rollback()
    assert [(e.line_no, e.code) for e in exc.value.errors] == [(3, "SELL")]
    assert _count(session, Transaction) == 0
    assert _count(session, ImportBatch) == 0


def test_parse_errors_reject_the_whole_file(world):
    session, tfsa, *_ = world
    content = _file(_buy("2026-03-02", "1.0000", "30.00"), "2026-03-03,WIRE,whatever,-5.00,0,CAD\n")
    with pytest.raises(imports.ImportRejected) as exc:
        imports.run_import(session, account_id=tfsa, adapter=ADAPTER, content=content)
    session.rollback()
    assert [e.line_no for e in exc.value.errors] == [3]
    assert _count(session, Transaction) == 0


def test_unknown_ticker_rejected_with_line_number(world):
    session, tfsa, *_ = world
    content = _file(_buy("2026-03-02", "1.0000", "30.00"), _buy("2026-03-03", "1.0000", "9.00", ticker="MISSING"))
    preview = imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=content)
    assert len(preview.errors) == 1
    err = preview.errors[0]
    assert (err.line_no, err.code) == (3, "BUY")
    assert err.message == "unknown security 'MISSING'; add it on the Securities screen first"
    assert [r.line_no for r in preview.rows] == [2]


def test_ambiguous_ticker_rejected_with_line_number(world):
    session, tfsa, *_ = world
    session.add_all([
        Security(ticker="DUAL", exchange="TSX", currency="CAD", kind="stock"),
        Security(ticker="DUAL", exchange="NEO", currency="CAD", kind="stock"),
    ])
    session.commit()
    content = _file(_buy("2026-03-02", "1.0000", "30.00"), _sell("2026-03-03", "1.0000", "9.00", ticker="DUAL"))
    preview = imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=content)
    assert [(e.line_no, e.code) for e in preview.errors] == [(3, "SELL")]
    assert preview.errors[0].message == (
        "ticker 'DUAL' matches 2 securities; cannot tell which exchange"
    )


def test_currency_mismatch_rejected_with_line_number(world):
    session, tfsa, *_ = world
    content = _file(
        _buy("2026-03-02", "1.0000", "30.00"),
        _buy("2026-03-03", "1.0000", "30.00", currency="USD"),
    )
    preview = imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=content)
    assert [(e.line_no, e.code) for e in preview.errors] == [(3, "BUY")]
    assert preview.errors[0].message == "currency USD does not match security XEQT (CAD)"


def test_ticker_match_is_case_insensitive(world):
    session, tfsa, *_ = world
    session.add(Security(ticker="mixd", exchange="TSX", currency="CAD", kind="stock"))
    session.commit()
    content = _file(_buy("2026-03-02", "1.0000", "30.00", ticker="MIXD"))
    preview = imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=content)
    assert preview.errors == () and len(preview.rows) == 1


def test_preview_writes_nothing(world):
    session, tfsa, *_ = world
    content = _file(*A_ROWS, "2026-03-01,RECALL,\"XEQT - X: Loan of 1.0000 shares terminated (executed at 2026-03-01)\",0.0,0,CAD\n")
    preview = imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=content)
    assert [r.status for r in preview.rows] == ["new", "new"]
    assert len(preview.skipped) == 1
    assert not session.new and not session.dirty
    session.rollback()
    assert _count(session, Transaction) == 0
    assert _count(session, ImportBatch) == 0
    assert preview.already_imported is False and preview.existing_batch_id is None


def test_preview_of_imported_file_flags_already_imported(world):
    session, tfsa, *_ = world
    content = _file(*A_ROWS)
    result = _run(session, tfsa, content)
    preview = imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=content)
    assert preview.already_imported is True
    assert preview.existing_batch_id == result.batch_id
    assert [r.status for r in preview.rows] == ["duplicate", "duplicate"]


def test_voided_imported_row_is_not_reimported(world):
    session, tfsa, _rrsp, xeqt, _zcb = world
    _run(session, tfsa, _file(*A_ROWS))
    first = session.scalars(select(Transaction).order_by(Transaction.id)).first()
    ledger.void_transaction(session, transaction_id=first.id)
    session.commit()
    result = _run(session, tfsa, _file(A_ROWS[0], A_ROWS[1], _buy("2026-03-04", "1.0000", "32.00")))
    assert (result.rows_new, result.rows_duplicate) == (1, 2)
    assert _count(session, Transaction) == 3
    live = positions.get_positions(session, account_id=tfsa)
    assert live[0].quantity == Decimal("3.0000")  # 2.0 + 1.0; the voided 1.5 stays void


def test_same_day_buy_and_sell_order(world):
    session, tfsa, *_ = world
    # Sell listed before the buy that funds it, same trade date, nothing held before.
    content = _file(_sell("2026-03-05", "1.0000", "31.00"), _buy("2026-03-05", "1.0000", "30.00"))
    result = _run(session, tfsa, content)
    assert result.rows_new == 2
    assert positions.get_positions(session, account_id=tfsa) == []
    closed = positions.get_positions(session, account_id=tfsa, include_closed=True)
    assert closed[0].realised_gain == Decimal("1.00")


def test_dividend_row_has_security_and_no_quantity(world):
    session, tfsa, _rrsp, _xeqt, zcb = world
    _run(session, tfsa, _file(_div("2026-03-10", "4.25")))
    tx = session.scalars(select(Transaction)).one()
    assert (tx.type, tx.security_id, tx.quantity, tx.price, tx.amount) == (
        "dividend", zcb, None, None, Decimal("4.25"),
    )


def test_natural_key_depends_on_account(world):
    session, tfsa, rrsp, *_ = world
    content = _file(*A_ROWS)
    _run(session, tfsa, content)
    # Same rows into another account are not duplicates (different file hash is
    # not needed to prove it: the file hash is global, so alter bytes harmlessly).
    preview = imports.preview_import(
        session, account_id=rrsp, adapter=ADAPTER, content=content + "\n"
    )
    assert [r.status for r in preview.rows] == ["new", "new"]


def test_content_cap(world):
    session, tfsa, *_ = world
    big = HEADER + "x" * imports.MAX_CONTENT_CHARS
    with pytest.raises(ValueError, match="too large"):
        imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=big)
    # Exactly at the cap is accepted by the size check (then fails on format or rows).
    filler = "\n" + "x" * 99
    at_cap = HEADER + filler * ((imports.MAX_CONTENT_CHARS - len(HEADER)) // len(filler))
    at_cap += "\n" * (imports.MAX_CONTENT_CHARS - len(at_cap))
    assert len(at_cap) == imports.MAX_CONTENT_CHARS
    preview = imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=at_cap)
    assert preview.rows == () and preview.errors  # past the size check, rows unparseable


def test_oversized_csv_field_is_a_value_error_not_a_crash(world):
    session, tfsa, *_ = world
    content = HEADER + "2026-03-02,BUY," + "x" * 200_000 + ",1,1,CAD\n"
    with pytest.raises(ValueError, match="not valid CSV"):
        imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content=content)


def test_wrong_format_and_missing_account(world):
    session, tfsa, *_ = world
    with pytest.raises(ImportFormatError):
        imports.preview_import(session, account_id=tfsa, adapter=ADAPTER, content="a,b\n1,2\n")
    with pytest.raises(LookupError):
        imports.preview_import(session, account_id=999, adapter=ADAPTER, content=_file())
    with pytest.raises(LookupError):
        imports.run_import(session, account_id=999, adapter=ADAPTER, content=_file())
    with pytest.raises(LookupError):
        imports.list_batches(session, account_id=999)


def test_list_batches_newest_first(world):
    session, tfsa, rrsp, *_ = world
    a = _run(session, tfsa, _file(A_ROWS[0]))
    b = _run(session, tfsa, _file(A_ROWS[1]))
    _run(session, rrsp, _file(A_ROWS[0], A_ROWS[1]))
    assert [x.id for x in imports.list_batches(session, account_id=tfsa)] == [b.batch_id, a.batch_id]


def test_inv9_natural_key_ignores_decimal_formatting(world):
    session, tfsa, *_ = world
    _run(session, tfsa, _file(_buy("2026-03-02", "1.0000", "30.00")))
    # 1 share at 30.0 is the same economic row as 1.0000 at 30.00.
    result = _run(session, tfsa, _file(_buy("2026-03-02", "1", "30.0")))
    assert (result.rows_new, result.rows_duplicate) == (0, 1)
