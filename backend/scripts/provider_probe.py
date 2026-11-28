"""D-14 / P-2 phase 2 price-provider probe (TEMPORARY spike code).

Delete this module and its test when P-2 is decided (docs/spikes/price_provider.md).

Job: ask EODHD and Financial Modeling Prep for daily closes of the nine tickers
and for ETF holdings (two levels) of VGRO, XEQT and XGRO, then print Markdown
coverage tables to paste back. Run on the owner's own machine:

    export EODHD_API_KEY=...   # free keys; they never leave this machine
    export FMP_API_KEY=...
    cd backend && venv/bin/python -m scripts.provider_probe \\
        [--providers eodhd,fmp] [--skip-holdings] [--max-calls 20]

A provider whose key variable is unset is reported as "not configured" and
skipped. EODHD's free tier allows 20 calls a day, so ``--max-calls`` defaults to
20 per provider; calls beyond it are marked "not tried (call budget)".

Invariants upheld:
- INV-7: a throwaway SQLite DB (temp dir, deleted afterwards, never the app DB)
  gets two registry rows, created disabled and then enabled here; this run is
  the owner's explicit switch-on. Every request goes through ``connections.call``
  and writes an outbound log row there.
- INV-4: requests carry tickers, dates and the fixed ``fmt=json`` only.
- INV-3: keys are read from the environment by ``call`` alone; this module never
  sees, prints, stores or writes them. Output never includes response bodies or
  URLs with query strings (payload problems report top-level key names only).
- INV-9: JSON is parsed with ``parse_float=Decimal``; no float is ever used.

This module must not import httpx or requests; only ``app/connections`` may.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, event, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import connections  # noqa: E402
from app.connections import registry  # noqa: E402
from app.connections.errors import (  # noqa: E402
    ConnectionNotConfigured,
    ProviderError,
    ScopeViolation,
)
from app.models.models import OutboundLog  # noqa: E402

logger = logging.getLogger(__name__)

US_TICKERS = ["AAPL", "GOOG", "NOK", "NVDA", "RKLB"]
TSX_TICKERS = ["MDA", "VGRO", "XEQT", "XGRO"]
FUNDS = ["VGRO", "XEQT", "XGRO"]
LOOKBACK_DAYS = 10
LEVEL2_MAX = 4
BUDGET_MSG = "not tried (call budget)"

EODHD_BASE = "https://eodhd.com/api"
FMP_BASE = "https://financialmodelingprep.com/stable"

PROVIDER_SPECS: dict[str, dict[str, Any]] = {
    "eodhd": {
        "env": "EODHD_API_KEY",
        "scope": {
            "hosts": ["eodhd.com"],
            "params": ["start_date", "end_date"],
            "rename": {"start_date": "from", "end_date": "to"},
            "fixed": {"fmt": "json"},
            "auth": {"param": "api_token"},
        },
    },
    "fmp": {
        "env": "FMP_API_KEY",
        "scope": {
            "hosts": ["financialmodelingprep.com"],
            "params": ["tickers", "start_date", "end_date"],
            "rename": {"tickers": "symbol", "start_date": "from", "end_date": "to"},
            "auth": {"param": "apikey"},
        },
    },
}


class ShapeError(ValueError):
    """A payload had an unexpected shape. The message holds key names only."""


@dataclass
class PriceResult:
    provider: str
    ticker: str
    symbol: str
    found: bool = False
    latest_date: str | None = None
    latest_close: str | None = None
    latency_ms: int | None = None
    error: str | None = None


@dataclass
class HoldingsResult:
    provider: str
    fund: str
    level: int
    parent: str | None = None
    found: bool = False
    count: int | None = None
    top10: int | None = None
    weight_sum: str | None = None
    etf_like: str | None = None
    latency_ms: int | None = None
    error: str | None = None


@dataclass
class ProbeReport:
    prices: list[PriceResult] = field(default_factory=list)
    holdings: list[HoldingsResult] = field(default_factory=list)
    not_configured: dict[str, str] = field(default_factory=dict)  # provider -> env var name
    calls_used: dict[str, int] = field(default_factory=dict)
    max_calls: int = 20
    log_counts: dict[str, int] = field(default_factory=dict)


@dataclass
class Holding:
    code: str
    exchange: str | None
    name: str
    weight: Decimal | None
    etf_like: bool


# --------------------------------------------------------------------- parsing

def _dec(value: Any) -> Decimal | None:
    """Decimal from a JSON number or numeric string; None otherwise. Never float."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except InvalidOperation:
            return None
    return None


def _keys(payload: Any) -> str:
    if isinstance(payload, dict):
        return "top-level keys " + str(sorted(str(k) for k in payload))
    return "top-level type " + type(payload).__name__


def _latest(payload: Any) -> tuple[str, Decimal]:
    """(date, close) of the newest entry in a price list. Raises ShapeError."""
    if not isinstance(payload, list):
        raise ShapeError(f"unexpected payload: {_keys(payload)}")
    best: tuple[str, Decimal] | None = None
    for entry in payload:
        if not isinstance(entry, dict) or not isinstance(entry.get("date"), str):
            continue
        close = _dec(entry.get("close"))
        if close is None:
            close = _dec(entry.get("price"))
        if close is None:
            continue
        if best is None or entry["date"] > best[0]:
            best = (entry["date"], close)
    if best is None:
        if payload:
            raise ShapeError("unexpected payload: list entries lack date and close/price")
        raise ShapeError("no data in range")
    return best


_WEIGHT_KEYS = ("Assets_%", "Assets %", "assets_%", "weightPercentage", "Weight", "weight")


def _etf_hint(*texts: Any) -> bool:
    joined = " ".join(t for t in texts if isinstance(t, str)).lower()
    return any(w in joined for w in ("etf", "index fund", "ishares", "vanguard"))


def _entries(raw: Any) -> list[dict]:
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list):
        return []
    return [e for e in raw if isinstance(e, dict)]


def _weight(entry: dict) -> Decimal | None:
    for key in _WEIGHT_KEYS:
        if key in entry:
            return _dec(entry[key])
    return None


def _parse_eodhd_holdings(payload: Any) -> tuple[list[Holding], int | None]:
    """(holdings, top10 count) from an EODHD fundamentals payload."""
    etf = payload.get("ETF_Data") if isinstance(payload, dict) else None
    if not isinstance(etf, dict):
        raise ShapeError(f"unexpected payload: {_keys(payload)}")
    raw_holdings, raw_top = etf.get("Holdings"), etf.get("Top_10_Holdings")
    if raw_holdings is None and raw_top is None:
        raise ShapeError("unexpected payload: ETF_Data keys " + str(sorted(str(k) for k in etf)))
    out: list[Holding] = []
    for e in _entries(raw_holdings):
        code = e.get("Code")
        if not isinstance(code, str) or not code:
            continue
        exch = e.get("Exchange")
        out.append(
            Holding(
                code=code,
                exchange=exch if isinstance(exch, str) else None,
                name=str(e.get("Name", "")),
                weight=_weight(e),
                etf_like=_etf_hint(e.get("Name"), e.get("Type"), e.get("Category")),
            )
        )
    top10 = len(_entries(raw_top)) if raw_top is not None else None
    return out, top10


def _parse_fmp_holdings(payload: Any) -> tuple[list[Holding], int | None]:
    if not isinstance(payload, list):
        raise ShapeError(f"unexpected payload: {_keys(payload)}")
    out: list[Holding] = []
    for e in _entries(payload):
        asset = e.get("asset")
        if not isinstance(asset, str) or not asset:
            continue
        out.append(
            Holding(
                code=asset,
                exchange=None,
                name=str(e.get("name", "")),
                weight=_weight(e),
                etf_like=_etf_hint(e.get("name"), asset),
            )
        )
    if payload and not out:
        raise ShapeError("unexpected payload: list entries lack asset")
    return out, None


# ------------------------------------------------------------------- providers

_EODHD_EXCH = {"TO": "TO", "TSX": "TO", "US": "US", "NYSE": "US", "NASDAQ": "US",
               "NYSE ARCA": "US", "NYSE MKT": "US", "BATS": "US"}


def _price_request(provider: str, ticker: str, start: date, end: date) -> tuple[str, str, dict]:
    """(symbol, url, call params) for a price probe."""
    suffix = "US" if ticker in US_TICKERS else "TO"
    if provider == "eodhd":
        symbol = f"{ticker}.{suffix}"
        return symbol, f"{EODHD_BASE}/eod/{symbol}", {"start_date": start, "end_date": end}
    symbol = ticker if suffix == "US" else f"{ticker}.TO"
    return (
        symbol,
        f"{FMP_BASE}/historical-price-eod/light",
        {"tickers": [symbol], "start_date": start, "end_date": end},
    )


def _holdings_request(provider: str, symbol: str) -> tuple[str, dict | None]:
    if provider == "eodhd":
        return f"{EODHD_BASE}/fundamentals/{symbol}", None
    return f"{FMP_BASE}/etf/holdings", {"tickers": [symbol]}


def _holding_symbol(provider: str, h: Holding, parent_symbol: str) -> str | None:
    """Provider symbol for a level-1 holding, or None if it is not a plain ticker."""
    code = h.code.strip().upper()
    if provider == "eodhd":
        exch = _EODHD_EXCH.get((h.exchange or "").upper()) or parent_symbol.rsplit(".", 1)[-1]
        symbol = f"{code.split('.')[0]}.{exch}"
    else:
        symbol = code if "." in code else f"{code}.{parent_symbol.rsplit('.', 1)[-1]}"
    return symbol if connections.client.TICKER_RE.match(symbol) else None


# ------------------------------------------------------------------------ run

class _Prober:
    """Makes budgeted calls for one provider through connections.call."""

    def __init__(self, db: Session, name: str, client: Any, max_calls: int) -> None:
        self.db, self.name, self.client, self.max_calls = db, name, client, max_calls
        self.calls = 0

    def fetch(self, url: str, params: dict | None) -> tuple[Any, int | None, str | None]:
        """(parsed JSON, latency ms, error). Exactly one of JSON and error is set."""
        if self.calls >= self.max_calls:
            return None, None, BUDGET_MSG
        self.calls += 1
        started = time.perf_counter()
        try:
            resp = connections.call(self.db, self.name, url=url, params=params, client=self.client)
        except ProviderError as exc:
            ms = int((time.perf_counter() - started) * 1000)
            text = str(exc)
            return None, ms, text.split("call failed: ", 1)[-1]
        except ConnectionNotConfigured:
            self.calls -= 1
            return None, None, "not configured"
        except ScopeViolation as exc:
            self.calls -= 1
            return None, None, f"scope violation: {exc}"
        ms = int((time.perf_counter() - started) * 1000)
        try:
            return json.loads(resp.text, parse_float=Decimal), ms, None
        except ValueError:
            return None, ms, "unexpected payload: not JSON"

    def probe_price(self, ticker: str, start: date, end: date) -> PriceResult:
        symbol, url, params = _price_request(self.name, ticker, start, end)
        result = PriceResult(self.name, ticker, symbol)
        payload, result.latency_ms, result.error = self.fetch(url, params)
        if result.error:
            return result
        try:
            result.latest_date, close = _latest(payload)
            result.latest_close, result.found = str(close), True
        except ShapeError as exc:
            result.error = str(exc)
        return result

    def probe_holdings(
        self, symbol: str, level: int, parent: str | None
    ) -> tuple[HoldingsResult, list[Holding]]:
        result = HoldingsResult(self.name, symbol, level, parent)
        url, params = _holdings_request(self.name, symbol)
        payload, result.latency_ms, result.error = self.fetch(url, params)
        if result.error:
            return result, []
        parser = _parse_eodhd_holdings if self.name == "eodhd" else _parse_fmp_holdings
        try:
            holdings, result.top10 = parser(payload)
        except ShapeError as exc:
            result.error = str(exc)
            return result, []
        result.found = bool(holdings) or bool(result.top10)
        result.count = len(holdings)
        weights = [h.weight for h in holdings if h.weight is not None]
        if weights:
            result.weight_sum = str(sum(weights, Decimal(0)))
        if holdings:
            result.etf_like = f"{sum(h.etf_like for h in holdings)}/{len(holdings)}"
        if not result.found:
            result.error = "no holdings returned"
        return result, holdings


def _migrated_session(tmp: Path) -> Session:
    url = "sqlite:///" + str(tmp / "probe.db")
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["url"] = url
    command.upgrade(cfg, "head")
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_connection, record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    return Session(engine)


def run_probe(
    providers: list[str],
    *,
    client: Any = None,
    today: date | None = None,
    include_holdings: bool = True,
    max_calls: int = 20,
) -> ProbeReport:
    """Run the probe against a throwaway migrated DB and return the report.

    ``client`` is passed straight to ``connections.call`` (None means a real
    client made inside the registry module; tests inject a faked transport).

    Raises:
        ValueError: an unknown provider name.
    """
    unknown = [p for p in providers if p not in PROVIDER_SPECS]
    if unknown:
        raise ValueError(f"unknown provider(s): {unknown}; choose from {sorted(PROVIDER_SPECS)}")
    end = today or date.today()
    start = end - timedelta(days=LOOKBACK_DAYS)
    report = ProbeReport(max_calls=max_calls)

    with tempfile.TemporaryDirectory(prefix="tres-comas-probe-") as tmp:
        db = _migrated_session(Path(tmp))
        try:
            rows = {}
            for name in providers:
                spec = PROVIDER_SPECS[name]
                rows[name] = registry.create_connection(
                    db, name=name, kind="market_data", scope=spec["scope"],
                    secret_env_key=spec["env"],
                )
            db.commit()
            for name, row in rows.items():
                if not os.environ.get(PROVIDER_SPECS[name]["env"]):
                    report.not_configured[name] = PROVIDER_SPECS[name]["env"]
                    continue
                # Running the probe is the owner's explicit switch-on (INV-7).
                registry.set_enabled(db, connection_id=row.id, enabled=True)
            db.commit()

            for name in providers:
                if name in report.not_configured:
                    continue
                prober = _Prober(db, name, client, max_calls)
                for ticker in US_TICKERS + TSX_TICKERS:
                    report.prices.append(prober.probe_price(ticker, start, end))
                if include_holdings:
                    _probe_holdings(prober, report)
                report.calls_used[name] = prober.calls

            for name, row in rows.items():
                report.log_counts[name] = db.scalar(
                    select(func.count()).select_from(OutboundLog).where(OutboundLog.connection_id == row.id)
                ) or 0
        finally:
            engine = db.get_bind()
            db.close()
            engine.dispose()
    return report


def _probe_holdings(prober: _Prober, report: ProbeReport) -> None:
    """Level 1 for each fund, then up to LEVEL2_MAX distinct level-1 codes (shared)."""
    candidates: list[tuple[str, Holding, str]] = []  # (symbol, holding, parent ticker)
    seen: set[str] = set()
    for fund in FUNDS:
        symbol = f"{fund}.TO"
        result, holdings = prober.probe_holdings(symbol, 1, None)
        report.holdings.append(result)
        ranked = sorted(holdings, key=lambda h: (not h.etf_like, -(h.weight or Decimal(0))))
        for h in ranked:
            sym = _holding_symbol(prober.name, h, symbol)
            if sym and sym not in seen and sym != symbol:
                seen.add(sym)
                candidates.append((sym, h, fund))
    for sym, _h, parent in candidates[:LEVEL2_MAX]:
        result, _ = prober.probe_holdings(sym, 2, parent)
        report.holdings.append(result)


# ---------------------------------------------------------------------- output

def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "/").replace("\n", " ")


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def render(report: ProbeReport) -> str:
    """Markdown for the report. Contains no key values, bodies or query strings."""
    out = ["## Providers", ""]
    for name, env in report.not_configured.items():
        out.append(f"- {name}: not configured ({env} is not set); skipped")
    for name, used in report.calls_used.items():
        out.append(f"- {name}: {used} call(s) made (budget {report.max_calls})")
    out += ["", "## Prices (daily close, last 10 days)", ""]
    out.append(_table(
        ["Provider", "Ticker", "Symbol", "Found", "Latest date", "Latest close", "Latency ms", "Error"],
        [[p.provider, p.ticker, p.symbol, "yes" if p.found else "no", p.latest_date,
          p.latest_close, p.latency_ms, p.error] for p in report.prices],
    ) if report.prices else "(no price probes ran)")
    out += ["", "## Holdings", ""]
    out.append(_table(
        ["Provider", "Level", "Fund", "Parent", "Found", "Holdings", "Top-10", "Weight sum %",
         "ETF-like", "Latency ms", "Error"],
        [[h.provider, h.level, h.fund, h.parent, "yes" if h.found else "no", h.count, h.top10,
          h.weight_sum, h.etf_like, h.latency_ms, h.error] for h in report.holdings],
    ) if report.holdings else "(no holdings probes ran)")
    out += ["", "## Outbound log rows (temporary DB)", ""]
    out += [f"- {name}: {count}" for name, count in report.log_counts.items()]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="D-14 price-provider probe (temporary spike code).")
    parser.add_argument("--providers", default="eodhd,fmp", help="comma list from: eodhd, fmp")
    parser.add_argument("--skip-holdings", action="store_true")
    parser.add_argument("--max-calls", type=int, default=20, help="per provider (EODHD free: 20/day)")
    args = parser.parse_args(argv)
    names = [p.strip() for p in args.providers.split(",") if p.strip()]
    if args.max_calls < 1:
        parser.error("--max-calls must be at least 1")
    try:
        report = run_probe(
            names, include_holdings=not args.skip_holdings, max_calls=args.max_calls
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
