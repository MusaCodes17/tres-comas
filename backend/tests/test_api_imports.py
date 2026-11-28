"""API tests for broker file import (T5, F2; INV-1, INV-2, INV-8, INV-9)."""

import pytest

from tests.test_imports import A_ROWS, HEADER, _buy, _div, _file, _sell


@pytest.fixture
def setup(authed_client):
    c = authed_client
    aid = c.post("/api/accounts", json={"nickname": "TFSA", "type": "tfsa"}).json()["id"]
    for ticker in ("XEQT", "ZCB"):
        r = c.post(
            "/api/securities",
            json={"ticker": ticker, "exchange": "TSX", "currency": "CAD", "kind": "etf"},
        )
        assert r.status_code == 201, r.text
    return c, aid


def _post(c, aid, content, path="imports"):
    return c.post(f"/api/accounts/{aid}/{path}", json={"content": content})


def _txs(c, aid):
    return c.get(f"/api/accounts/{aid}/transactions").json()


def test_preview_then_import_then_reupload(setup):
    c, aid = setup
    content = _file(*A_ROWS, _div("2026-03-10", "4.25"))
    p = _post(c, aid, content, "imports/preview")
    assert p.status_code == 200
    body = p.json()
    assert body["counts"] == {"new": 3, "duplicate": 0, "skipped": 0, "rejected": 0}
    assert body["already_imported"] is False and body["existing_batch_id"] is None
    assert _txs(c, aid) == []  # preview wrote nothing
    assert c.get(f"/api/accounts/{aid}/imports").json() == []

    r = _post(c, aid, content)
    assert r.status_code == 201
    assert r.json()["rows_new"] == 3 and r.json()["already_imported"] is False
    batch_id = r.json()["batch_id"]
    txs = _txs(c, aid)
    assert len(txs) == 3 and {t["source"] for t in txs} == {"import"}
    assert {t["import_batch_id"] for t in txs} == {batch_id}

    again = _post(c, aid, content)
    assert again.status_code == 200
    assert again.json() == {
        "batch_id": batch_id, "already_imported": True,
        "rows_new": 0, "rows_duplicate": 0, "rows_skipped": 0,
    }
    assert len(_txs(c, aid)) == 3

    pv = _post(c, aid, content, "imports/preview").json()
    assert pv["already_imported"] is True and pv["existing_batch_id"] == batch_id
    assert pv["counts"]["duplicate"] == 3

    batches = c.get(f"/api/accounts/{aid}/imports").json()
    assert len(batches) == 1
    assert batches[0]["id"] == batch_id and batches[0]["status"] == "imported"
    assert batches[0]["rows_new"] == 3 and batches[0]["file_kind"] == "activity"


def test_overlapping_file_counts_duplicates(setup):
    c, aid = setup
    _post(c, aid, _file(*A_ROWS))
    r = _post(c, aid, _file(A_ROWS[1], _buy("2026-03-04", "1.0000", "32.00")))
    assert r.status_code == 201
    assert (r.json()["rows_new"], r.json()["rows_duplicate"]) == (1, 1)


def test_rejected_import_is_422_with_row_errors_and_writes_nothing(setup):
    c, aid = setup
    content = _file(
        _buy("2026-03-02", "1.0000", "30.00"),
        _buy("2026-03-03", "1.0000", "9.00", ticker="MISSING"),
    )
    r = _post(c, aid, content)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["message"] == "1 rows rejected; nothing imported"
    assert detail["errors"] == [{
        "line_no": 3, "code": "BUY",
        "message": "unknown security 'MISSING'; add it on the Securities screen first",
    }]
    assert _txs(c, aid) == []
    assert c.get(f"/api/accounts/{aid}/imports").json() == []
    pv = _post(c, aid, content, "imports/preview")
    assert pv.status_code == 200
    assert pv.json()["counts"]["rejected"] == 1 and pv.json()["errors"][0]["line_no"] == 3


def test_ledger_refusal_rolls_back_the_batch(setup):
    c, aid = setup
    r = _post(c, aid, _file(_buy("2026-03-02", "1.0000", "30.00"), _sell("2026-03-03", "2.0000", "30.00")))
    assert r.status_code == 422
    assert r.json()["detail"]["errors"][0]["line_no"] == 3
    assert _txs(c, aid) == []
    assert c.get(f"/api/accounts/{aid}/imports").json() == []


def test_wrong_file_and_oversize_are_400(setup):
    c, aid = setup
    assert _post(c, aid, "a,b\n1,2\n").status_code == 400
    assert _post(c, aid, "a,b\n1,2\n", "imports/preview").status_code == 400
    big = HEADER + "x" * 2_000_000
    assert _post(c, aid, big).status_code == 400
    assert _post(c, aid, big, "imports/preview").status_code == 400
    assert _txs(c, aid) == []


def test_unknown_adapter_is_422(setup):
    c, aid = setup
    r = c.post(f"/api/accounts/{aid}/imports", json={"adapter": "other", "content": HEADER})
    assert r.status_code == 422


def test_missing_account_is_404(setup):
    c, _aid = setup
    assert _post(c, 999, _file(*A_ROWS)).status_code == 404
    assert _post(c, 999, _file(*A_ROWS), "imports/preview").status_code == 404
    assert c.get("/api/accounts/999/imports").status_code == 404


def test_requires_login(api_client):
    body = {"content": HEADER}
    assert api_client.post("/api/accounts/1/imports", json=body).status_code == 401
    assert api_client.post("/api/accounts/1/imports/preview", json=body).status_code == 401
    assert api_client.get("/api/accounts/1/imports").status_code == 401


@pytest.mark.parametrize(
    "field,value",
    [("account_number", "123456789"), ("source", "manual"), ("natural_key", "k"), ("account_id", 1)],
)
def test_inv8_import_api_has_no_account_number_field(setup, field, value):
    c, aid = setup
    for path in ("imports", "imports/preview"):
        r = c.post(f"/api/accounts/{aid}/{path}", json={"content": HEADER, field: value})
        assert r.status_code == 422
    assert c.get(f"/api/accounts/{aid}/imports").json() == []


def test_inv9_import_api_returns_decimal_strings(setup):
    c, aid = setup
    content = _file(_buy("2026-03-02", "0.00000001", "30.00"), _div("2026-03-10", "4.25"))
    rows = _post(c, aid, content, "imports/preview").json()["rows"]
    assert rows[0]["quantity"] == "0.00000001"  # no scientific notation
    assert rows[0]["price"] == "30.00"
    assert rows[0]["amount"] == "0.0000003000"
    assert rows[1]["quantity"] is None and rows[1]["price"] is None
    assert rows[1]["amount"] == "4.25"
    assert all(isinstance(r[k], str) for r in rows for k in ("amount",))
    assert "natural_key" not in rows[0]
    assert _post(c, aid, content).status_code == 201
    tx = _txs(c, aid)[0]
    assert isinstance(tx["amount"], str)
