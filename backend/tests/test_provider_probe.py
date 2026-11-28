"""D-14 phase 2 probe (scripts/provider_probe.py): INV-3, INV-4, INV-7.

No network: every request is answered by an httpx.MockTransport with made-up payloads.
"""
import json
from datetime import date

import httpx
import pytest

from scripts import provider_probe as probe

EOD_KEY = "dummy-eodhd-key-9f3a"
FMP_KEY = "dummy-fmp-key-77c1"
TODAY = date(2026, 11, 27)

EODHD_HOLDINGS = {
    "VGRO.TO": {
        "ETF_Data": {
            "Holdings_Count": 3,
            "Top_10_Holdings": {"VUN.TO": {}, "VCN.TO": {}},
            "Holdings": {
                "VUN.TO": {"Code": "VUN", "Exchange": "TO", "Name": "Vanguard US Total Market ETF", "Assets_%": 40.5},
                "VCN.TO": {"Code": "VCN", "Exchange": "TO", "Name": "Vanguard FTSE Canada ETF", "Assets_%": 59.25},
                "XYZ.US": {"Code": "XYZ", "Exchange": "US", "Name": "Some Corp", "Assets_%": 0.25},
            },
        }
    },
    "VUN.TO": {
        "ETF_Data": {
            "Holdings": {
                "AAPL.US": {"Code": "AAPL", "Exchange": "US", "Name": "Apple", "Assets_%": 6.5},
                "NVDA.US": {"Code": "NVDA", "Exchange": "US", "Name": "Nvidia", "Assets_%": 5.5},
            }
        }
    },
}
FMP_HOLDINGS = {
    "VGRO.TO": [
        {"asset": "VUN.TO", "name": "Vanguard US Total ETF", "weightPercentage": 40.5},
        {"asset": "VCN.TO", "name": "Vanguard Canada ETF", "weightPercentage": 59.5},
    ],
    "VUN.TO": [{"asset": "AAPL", "name": "Apple", "weightPercentage": 7}],
}


class FakeProviders:
    """MockTransport handler: records requests, answers EODHD and FMP URLs."""

    def __init__(self, status=200, holdings=True):
        self.status, self.requests = status, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text="denied")
        path, host = request.url.path, request.url.host
        if host == "eodhd.com" and path.startswith("/api/eod/"):
            return httpx.Response(200, text=json.dumps([
                {"date": "2026-11-25", "close": 100.1},
                {"date": "2026-11-26", "close": 101.25},
            ]))
        if host == "eodhd.com" and path.startswith("/api/fundamentals/"):
            sym = path.rsplit("/", 1)[-1]
            if sym in EODHD_HOLDINGS:
                return httpx.Response(200, text=json.dumps(EODHD_HOLDINGS[sym]))
            return httpx.Response(200, text=json.dumps({"General": {}}))
        if host == "financialmodelingprep.com" and path.endswith("/historical-price-eod/light"):
            return httpx.Response(200, text=json.dumps([
                {"symbol": "X", "date": "2026-11-26", "price": 55.5},
                {"symbol": "X", "date": "2026-11-24", "price": 54},
            ]))
        if host == "financialmodelingprep.com" and path.endswith("/etf/holdings"):
            sym = request.url.params.get("symbol")
            return httpx.Response(200, text=json.dumps(FMP_HOLDINGS.get(sym, [])))
        return httpx.Response(404, text="nope")

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))

    def for_host(self, host):
        return [r for r in self.requests if r.url.host == host]


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("EODHD_API_KEY", EOD_KEY)
    monkeypatch.setenv("FMP_API_KEY", FMP_KEY)


def _run(fake, providers=("eodhd", "fmp"), **kw):
    return probe.run_probe(list(providers), client=fake.client(), today=TODAY, **kw)


def test_inv4_requests_carry_only_expected_query_names(keys):
    fake = FakeProviders()
    _run(fake)
    assert fake.for_host("eodhd.com") and fake.for_host("financialmodelingprep.com")
    for r in fake.for_host("eodhd.com"):
        names = set(r.url.params.keys())
        if "/api/eod/" in r.url.path:
            assert names == {"from", "to", "fmt", "api_token"}
            assert r.url.params["from"] == "2026-11-17" and r.url.params["to"] == "2026-11-27"
        else:
            assert names == {"fmt", "api_token"}
        assert r.url.params["fmt"] == "json"
    for r in fake.for_host("financialmodelingprep.com"):
        names = set(r.url.params.keys())
        if r.url.path.endswith("light"):
            assert names == {"symbol", "from", "to", "apikey"}
        else:
            assert names == {"symbol", "apikey"}


def test_symbol_conventions_and_price_parsing(keys):
    fake = FakeProviders()
    report = _run(fake)
    by = {(p.provider, p.ticker): p for p in report.prices}
    assert by[("eodhd", "AAPL")].symbol == "AAPL.US" and by[("eodhd", "MDA")].symbol == "MDA.TO"
    assert by[("fmp", "AAPL")].symbol == "AAPL" and by[("fmp", "MDA")].symbol == "MDA.TO"
    assert by[("eodhd", "AAPL")].latest_close == "101.25" and by[("eodhd", "AAPL")].latest_date == "2026-11-26"
    assert by[("fmp", "NOK")].latest_close == "55.5" and by[("fmp", "NOK")].found


def test_inv3_output_never_contains_key_values_or_query_strings(keys):
    text = probe.render(_run(FakeProviders()))
    assert EOD_KEY not in text and FMP_KEY not in text
    assert "api_token" not in text and "apikey" not in text and "?" not in text


def test_403_is_reported_not_raised(keys):
    report = _run(FakeProviders(status=403), include_holdings=False)
    assert report.prices and all(not p.found and p.error == "HTTP 403" for p in report.prices)
    text = probe.render(report)
    assert "HTTP 403" in text and EOD_KEY not in text


def test_missing_env_var_is_not_configured_and_makes_no_request(monkeypatch):
    monkeypatch.delenv("EODHD_API_KEY", raising=False)
    monkeypatch.setenv("FMP_API_KEY", FMP_KEY)
    fake = FakeProviders()
    report = _run(fake)
    assert report.not_configured == {"eodhd": "EODHD_API_KEY"}
    assert fake.for_host("eodhd.com") == []
    assert fake.for_host("financialmodelingprep.com")  # the other still ran
    assert "eodhd: not configured" in probe.render(report)
    assert report.log_counts["eodhd"] == 0


def test_call_budget_stops_calls(keys):
    fake = FakeProviders()
    report = _run(fake, providers=("eodhd",), max_calls=3)
    assert len(fake.requests) == 3
    prices = [p for p in report.prices if p.provider == "eodhd"]
    assert [p.error for p in prices[:3]] == [None] * 3
    assert all(p.error == probe.BUDGET_MSG for p in prices[3:])
    assert all(h.error == probe.BUDGET_MSG for h in report.holdings)
    assert report.log_counts["eodhd"] == 3


def test_eodhd_holdings_weight_sum_and_level_two(keys):
    fake = FakeProviders()
    report = _run(fake, providers=("eodhd",))
    vgro = next(h for h in report.holdings if h.fund == "VGRO.TO")
    assert (vgro.level, vgro.count, vgro.top10, vgro.weight_sum) == (1, 3, 2, "100.00")
    assert vgro.etf_like == "2/3"
    xeqt = next(h for h in report.holdings if h.fund == "XEQT.TO")
    assert not xeqt.found and xeqt.error == "unexpected payload: top-level keys ['General']"
    level2 = [h for h in report.holdings if h.level == 2]
    assert {h.fund for h in level2} >= {"VUN.TO", "VCN.TO"}
    vun = next(h for h in level2 if h.fund == "VUN.TO")
    assert vun.parent == "VGRO" and vun.count == 2 and vun.weight_sum == "12.0"
    assert len(level2) <= probe.LEVEL2_MAX


def test_fmp_holdings_weight_sum_and_level_two(keys):
    report = _run(FakeProviders(), providers=("fmp",))
    vgro = next(h for h in report.holdings if h.fund == "VGRO.TO")
    assert vgro.count == 2 and vgro.weight_sum == "100.0" and vgro.top10 is None
    vun = next(h for h in report.holdings if h.fund == "VUN.TO" and h.level == 2)
    assert vun.weight_sum == "7" and vun.count == 1
    empty = next(h for h in report.holdings if h.fund == "XEQT.TO")
    assert not empty.found and empty.error == "no holdings returned"


def test_skip_holdings(keys):
    report = _run(FakeProviders(), include_holdings=False)
    assert report.holdings == [] and len(report.prices) == 18


def test_inv7_every_request_has_an_outbound_log_row(keys):
    fake = FakeProviders()
    report = _run(fake)
    assert report.log_counts["eodhd"] == len(fake.for_host("eodhd.com"))
    assert report.log_counts["fmp"] == len(fake.for_host("financialmodelingprep.com"))
    assert report.log_counts["eodhd"] > 0 and report.log_counts["fmp"] > 0
    assert report.calls_used == report.log_counts


def test_unknown_provider_rejected():
    with pytest.raises(ValueError):
        probe.run_probe(["nope"])


def test_script_does_not_import_http_libraries():
    import ast

    tree = ast.parse(open(probe.__file__).read())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert not mods & {"httpx", "requests", "urllib3"}
