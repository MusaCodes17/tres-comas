"""Bank of Canada FX provider and FX service: INV-4, INV-7, INV-9.

No test touches the network: the provider is called through httpx.MockTransport.
"""

import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.connections import ConnectionDisabled, ProviderError
from app.connections import registry
from app.connections.providers import boc_valet
from app.models.models import Connection, FxRate, OutboundLog
from app.services import fx

VALET_ENDPOINT = "https://www.bankofcanada.ca/valet/observations/FXUSDCAD/json"
FRIDAY = date(2026, 1, 2)
MONDAY = date(2026, 1, 5)


class Valet:
    """A MockTransport handler that serves Valet-shaped JSON.

    ``rates`` maps a date to its value string. The response is filtered to the
    requested range, unless ``ignore_range`` is set, which simulates a provider
    that sends extra dates. ``raw`` replaces the body with fixed text.
    """

    def __init__(self, rates=None, *, ignore_range=False, raw=None):
        self.rates = rates or {}
        self.ignore_range = ignore_range
        self.raw = raw
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.raw is not None:
            return httpx.Response(200, text=self.raw)
        start = date.fromisoformat(request.url.params["start_date"])
        end = date.fromisoformat(request.url.params["end_date"])
        series = request.url.path.split("/")[-2]
        observations = [
            {"d": day.isoformat(), series: {"v": value}}
            for day, value in sorted(self.rates.items())
            if self.ignore_range or start <= day <= end
        ]
        return httpx.Response(
            200,
            json={"seriesDetail": {series: {"label": series}}, "observations": observations},
        )

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


@pytest.fixture
def fx_session(session):
    """The migrated session with the seeded boc_valet row switched on and committed."""
    row = session.query(Connection).filter_by(name="boc_valet").one()
    registry.set_enabled(session, connection_id=row.id, enabled=True)
    session.commit()
    return session


def _store(session, day, rate, pair="USD_CAD", provider="boc_valet"):
    session.add(FxRate(pair=pair, rate_date=day, rate=Decimal(rate), provider=provider))
    session.commit()


# ---------------------------------------------------------------- provider

def test_parse_sorts_and_skips_missing_or_empty_values(fx_session):
    raw = json.dumps(
        {
            "observations": [
                {"d": "2026-01-05", "FXUSDCAD": {"v": "1.3690"}},
                {"d": "2026-01-06"},
                {"d": "2026-01-07", "FXUSDCAD": {"v": ""}},
                {"d": "2026-01-08", "FXUSDCAD": {}},
                {"d": "2026-01-02", "FXUSDCAD": {"v": "1.3714"}},
            ]
        }
    )
    valet = Valet(raw=raw)
    rates = boc_valet.fetch_rates(
        fx_session, pair="USD_CAD", start_date=FRIDAY, end_date=MONDAY, client=valet.client()
    )
    assert rates == [(FRIDAY, Decimal("1.3714")), (MONDAY, Decimal("1.3690"))]


@pytest.mark.parametrize(("pair", "series"), [("USD_CAD", "FXUSDCAD"), ("ZAR_CAD", "FXZARCAD")])
def test_fetch_uses_the_series_for_the_pair(fx_session, pair, series):
    valet = Valet({MONDAY: "1.0000"})
    boc_valet.fetch_rates(
        fx_session, pair=pair, start_date=FRIDAY, end_date=MONDAY, client=valet.client()
    )
    assert valet.requests[0].url.path == f"/valet/observations/{series}/json"


def test_sync_inserts_rows_and_logs_one_call(fx_session):
    valet = Valet({date(2025, 12, 10): "1.3800", FRIDAY: "1.3714", MONDAY: "1.3690"})
    inserted = fx.sync_rates(fx_session, pair="USD_CAD", today=MONDAY, client=valet.client())

    assert inserted == 3
    assert len(valet.requests) == 1
    assert fx_session.query(FxRate).count() == 3
    logs = fx_session.query(OutboundLog).all()
    assert len(logs) == 1
    assert logs[0].endpoint == VALET_ENDPOINT
    assert logs[0].succeeded is True
    assert json.loads(logs[0].tickers_sent) == []


def test_second_sync_same_day_makes_no_call(fx_session):
    valet = Valet({FRIDAY: "1.3714", MONDAY: "1.3690"})
    fx.sync_rates(fx_session, pair="USD_CAD", today=MONDAY, client=valet.client())

    again = Valet({FRIDAY: "1.3714", MONDAY: "1.3690"})
    assert fx.sync_rates(fx_session, pair="USD_CAD", today=MONDAY, client=again.client()) == 0
    assert again.requests == []
    assert fx_session.query(FxRate).count() == 2


def test_overlapping_range_inserts_no_duplicates_and_keeps_stored_value(fx_session):
    _store(fx_session, FRIDAY, "1.3600")
    # The provider ignores the requested range, so the response repeats FRIDAY.
    valet = Valet({FRIDAY: "1.3714", MONDAY: "1.3690"}, ignore_range=True)

    inserted = fx.sync_rates(fx_session, pair="USD_CAD", today=MONDAY, client=valet.client())

    assert inserted == 1
    assert fx_session.query(FxRate).filter_by(rate_date=FRIDAY).count() == 1
    assert fx.rate_on_or_before(fx_session, pair="USD_CAD", on_date=FRIDAY).rate == Decimal("1.3600")
    assert fx.latest_rate(fx_session, pair="USD_CAD").rate_date == MONDAY


def test_disabled_connection_stores_nothing(session):
    valet = Valet({MONDAY: "1.3690"})
    with pytest.raises(ConnectionDisabled):
        fx.sync_rates(session, pair="USD_CAD", today=MONDAY, client=valet.client())
    assert valet.requests == []
    assert session.query(FxRate).count() == 0
    assert session.query(OutboundLog).count() == 0


@pytest.mark.parametrize(
    "raw",
    [
        "{not json",
        "[]",
        json.dumps({"seriesDetail": {}}),
        json.dumps({"observations": "x"}),
        json.dumps({"observations": ["x"]}),
        json.dumps({"observations": [{"d": "2026-13-01", "FXUSDCAD": {"v": "1.37"}}]}),
        json.dumps({"observations": [{"d": "2026-01-02", "FXUSDCAD": {"v": "0"}}]}),
        json.dumps({"observations": [{"d": "2026-01-02", "FXUSDCAD": {"v": "-1.37"}}]}),
        json.dumps({"observations": [{"d": "2026-01-02", "FXUSDCAD": {"v": "n/a"}}]}),
    ],
)
def test_bad_payload_raises_provider_error_and_stores_nothing(fx_session, raw):
    with pytest.raises(ProviderError):
        fx.sync_rates(fx_session, pair="USD_CAD", today=MONDAY, client=Valet(raw=raw).client())
    assert fx_session.query(FxRate).count() == 0


def test_provider_http_error_raises_provider_error(fx_session):
    def handler(request):
        return httpx.Response(503)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError):
        fx.sync_rates(fx_session, pair="USD_CAD", today=MONDAY, client=client)
    assert fx_session.query(FxRate).count() == 0


@pytest.mark.parametrize(
    "call",
    [
        lambda s: boc_valet.fetch_rates(s, pair="EUR_CAD", start_date=FRIDAY, end_date=MONDAY),
        lambda s: fx.sync_rates(s, pair="EUR_CAD", today=MONDAY),
        lambda s: fx.rate_on_or_before(s, pair="EUR_CAD", on_date=MONDAY),
        lambda s: fx.latest_rate(s, pair="EUR_CAD"),
    ],
)
def test_unknown_pair_raises_value_error(fx_session, call):
    with pytest.raises(ValueError):
        call(fx_session)
    assert fx_session.query(OutboundLog).count() == 0


# ---------------------------------------------------------------- service lookups

def test_weekend_lookup_returns_the_friday_rate_and_date(session):
    assert FRIDAY.weekday() == 4 and date(2026, 1, 3).weekday() == 5
    _store(session, FRIDAY, "1.3714")
    _store(session, MONDAY, "1.3690")

    saturday = fx.rate_on_or_before(session, pair="USD_CAD", on_date=date(2026, 1, 3))
    assert saturday == fx.FxQuote(
        pair="USD_CAD", rate=Decimal("1.3714"), rate_date=FRIDAY, provider="boc_valet"
    )
    assert fx.rate_on_or_before(session, pair="USD_CAD", on_date=MONDAY).rate_date == MONDAY


def test_lookup_returns_none_before_the_first_stored_rate(session):
    assert fx.latest_rate(session, pair="USD_CAD") is None
    _store(session, FRIDAY, "1.3714")
    assert fx.rate_on_or_before(session, pair="USD_CAD", on_date=date(2026, 1, 1)) is None


def test_inv9_fx_rates_are_decimal(fx_session):
    # A bare JSON number (not a string) must still parse as Decimal with its scale,
    # so the literal is written by hand: json.dumps would turn 1.3690 into 1.369.
    raw = (
        '{"observations": ['
        '{"d": "2026-01-02", "FXUSDCAD": {"v": "1.3714"}},'
        '{"d": "2026-01-05", "FXUSDCAD": {"v": 1.3690}}]}'
    )
    fetched = boc_valet.fetch_rates(
        fx_session, pair="USD_CAD", start_date=FRIDAY, end_date=MONDAY, client=Valet(raw=raw).client()
    )
    assert all(isinstance(rate, Decimal) for _, rate in fetched)
    assert [str(rate) for _, rate in fetched] == ["1.3714", "1.3690"]

    fx.sync_rates(fx_session, pair="USD_CAD", today=MONDAY, client=Valet(raw=raw).client())
    stored = fx_session.scalars(select(FxRate)).all()
    assert stored and all(isinstance(row.rate, Decimal) for row in stored)
    quote = fx.latest_rate(fx_session, pair="USD_CAD")
    assert isinstance(quote.rate, Decimal) and str(quote.rate) == "1.3690"


def test_fx_direction_usd_cad_is_cad_per_usd(fx_session):
    valet = Valet({MONDAY: "1.3690"})
    fx.sync_rates(fx_session, pair="USD_CAD", today=MONDAY, client=valet.client())

    row = fx_session.scalars(select(FxRate)).one()
    assert row.pair == "USD_CAD"
    # The Valet value is stored unchanged. Inverting it would give about 0.73.
    assert row.rate == Decimal("1.3690")
    assert row.rate > 1
    assert fx.latest_rate(fx_session, pair="USD_CAD").rate == Decimal("1.3690")
    assert valet.requests[0].url.path.endswith("/FXUSDCAD/json")


def test_inv4_fx_fetch_sends_only_series_and_dates(fx_session):
    valet = Valet({MONDAY: "1.3690"})
    boc_valet.fetch_rates(
        fx_session,
        pair="USD_CAD",
        start_date=date(2026, 1, 1),
        end_date=MONDAY,
        client=valet.client(),
    )

    (request,) = valet.requests
    assert request.method == "GET"
    assert request.url.host == "www.bankofcanada.ca"
    assert request.url.path == "/valet/observations/FXUSDCAD/json"
    assert dict(request.url.params) == {"start_date": "2026-01-01", "end_date": "2026-01-05"}
    assert request.content == b""
    assert "authorization" not in request.headers
