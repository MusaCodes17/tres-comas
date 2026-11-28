"""FX API: reads, sync trigger, auth. INV-9: rates are strings. No network."""

from datetime import date
from decimal import Decimal

from app.connections import ProviderError
from app.models.models import FxRate

FRIDAY = date(2026, 1, 2)
SUNDAY = date(2026, 1, 4)


def _store(session, day, rate):
    session.add(FxRate(pair="USD_CAD", rate_date=day, rate=Decimal(rate), provider="boc_valet"))
    session.commit()


def test_latest_empty_returns_null_and_reason(authed_client):
    body = authed_client.get("/api/fx/latest").json()
    assert body["pair"] == "USD_CAD"
    assert body["rate"] is None and body["rate_date"] is None and body["provider"] is None
    assert body["reason"] == "no rate stored yet; switch on boc_valet in Connections"


def test_latest_and_on_return_friday_rate_for_sunday(authed_client, session):
    _store(session, FRIDAY, "1.3714")
    latest = authed_client.get("/api/fx/latest").json()
    assert latest == {
        "pair": "USD_CAD", "rate": "1.3714", "rate_date": "2026-01-02",
        "provider": "boc_valet", "reason": None,
    }
    on = authed_client.get("/api/fx/on", params={"date": SUNDAY.isoformat()}).json()
    assert on["rate"] == "1.3714" and on["rate_date"] == "2026-01-02"


def test_on_before_first_rate_is_null_with_reason(authed_client, session):
    _store(session, FRIDAY, "1.3714")
    body = authed_client.get("/api/fx/on", params={"date": "2025-12-01"}).json()
    assert body["rate"] is None and body["reason"]


def test_unknown_pair_is_400(authed_client):
    assert authed_client.get("/api/fx/latest", params={"pair": "EUR_CAD"}).status_code == 400
    assert authed_client.get(
        "/api/fx/on", params={"pair": "EUR_CAD", "date": "2026-01-02"}
    ).status_code == 400
    assert authed_client.post("/api/fx/sync", json={"pair": "EUR_CAD"}).status_code == 400


def test_sync_returns_409_when_disabled(authed_client):
    response = authed_client.post("/api/fx/sync", json={"pair": "USD_CAD"})
    assert response.status_code == 409
    assert response.json()["detail"] == "boc_valet is switched off or not configured"


def test_sync_returns_count_from_service(authed_client, monkeypatch):
    calls = []

    def fake(db, *, pair, today, client=None):
        calls.append((pair, today))
        return 4

    monkeypatch.setattr("app.services.fx.sync_rates", fake)
    response = authed_client.post("/api/fx/sync", json={"pair": "USD_CAD"})
    assert response.status_code == 200
    assert response.json() == {"pair": "USD_CAD", "inserted": 4}
    assert calls[0][0] == "USD_CAD"


def test_sync_provider_error_is_502(authed_client, monkeypatch):
    def boom(db, **kwargs):
        raise ProviderError("down")

    monkeypatch.setattr("app.services.fx.sync_rates", boom)
    assert authed_client.post("/api/fx/sync", json={"pair": "USD_CAD"}).status_code == 502


def test_sync_rejects_extra_fields(authed_client):
    assert authed_client.post("/api/fx/sync", json={"pair": "USD_CAD", "x": 1}).status_code == 422


def test_unauthenticated_requests_get_401(api_client):
    assert api_client.get("/api/fx/latest").status_code == 401
    assert api_client.get("/api/fx/on", params={"date": "2026-01-02"}).status_code == 401
    assert api_client.post("/api/fx/sync", json={"pair": "USD_CAD"}).status_code == 401


def test_inv9_fx_api_returns_decimal_strings(authed_client, session):
    _store(session, FRIDAY, "1.37140")
    for response in (
        authed_client.get("/api/fx/latest"),
        authed_client.get("/api/fx/on", params={"date": SUNDAY.isoformat()}),
    ):
        rate = response.json()["rate"]
        assert isinstance(rate, str)
        assert Decimal(rate) == Decimal("1.3714")
        assert "e" not in rate.lower()
