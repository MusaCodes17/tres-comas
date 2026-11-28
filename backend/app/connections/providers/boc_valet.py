"""Bank of Canada Valet FX rates: the v1 FX provider (D-13).

Job: fetch daily observations for a currency pair through the registry
(``connections.call``) and parse them into ``(date, Decimal)`` pairs. This module
never writes to the database; ``services.fx`` stores what it returns.

Invariants upheld:
- INV-4: the only things sent are the Valet series id (in the URL path) and two
  ISO dates. No tickers, amounts or account data.
- INV-7: the request goes through ``connections.call``, so the registry row must
  be enabled, and the call is logged.
- INV-9: every rate is built as ``Decimal`` from its string. No float is created.

Direction: Valet ``FXUSDCAD`` is quoted as CAD per 1 USD, so pair ``USD_CAD``
carries the value unchanged. It is never inverted here.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, InvalidOperation

import httpx
from sqlalchemy.orm import Session

from app.connections import call
from app.connections.errors import ProviderError

CONNECTION_NAME = "boc_valet"
SERIES = {"USD_CAD": "FXUSDCAD", "ZAR_CAD": "FXZARCAD"}
_URL_TEMPLATE = "https://www.bankofcanada.ca/valet/observations/{series}/json"


def fetch_rates(
    db: Session,
    *,
    pair: str,
    start_date: date,
    end_date: date,
    client: httpx.Client | None = None,
) -> list[tuple[date, Decimal]]:
    """Return ``(rate_date, rate)`` for each observation in the range, sorted by date.

    Days with no observation (weekends, holidays) are simply absent.
    The rate is units of the quote currency per 1 unit of the base currency.

    Raises:
        ValueError: ``pair`` is not in ``SERIES``; no request is made.
        ConnectionNotFound, ConnectionDisabled, ConnectionNotConfigured,
        ScopeViolation: raised by ``connections.call``; no request is made.
        ProviderError: transport or HTTP failure, or a payload that does not parse.
    """
    series = SERIES.get(pair)
    if series is None:
        raise ValueError(f"unknown FX pair {pair!r}; expected one of {sorted(SERIES)}")
    response = call(
        db,
        CONNECTION_NAME,
        url=_URL_TEMPLATE.format(series=series),
        params={"start_date": start_date, "end_date": end_date},
        client=client,
    )
    return _parse(response.text, series=series)


def _parse(text: str, *, series: str) -> list[tuple[date, Decimal]]:
    """Parse a Valet observations payload for one series.

    Raises:
        ProviderError: not JSON, no observations list, a malformed observation,
            a bad date, or a rate that is not a positive finite number.
    """
    try:
        payload = json.loads(text, parse_float=Decimal)
    except ValueError as exc:
        raise ProviderError("Bank of Canada response is not JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("observations"), list):
        raise ProviderError("Bank of Canada response has no observations list")

    rates: list[tuple[date, Decimal]] = []
    for obs in payload["observations"]:
        if not isinstance(obs, dict):
            raise ProviderError("Bank of Canada observation is not an object")
        cell = obs.get(series)
        if cell is None:
            continue
        if not isinstance(cell, dict):
            raise ProviderError(f"Bank of Canada observation for {series} is malformed")
        raw = cell.get("v")
        if raw is None or raw == "":
            continue
        try:
            day = date.fromisoformat(obs.get("d"))
        except (TypeError, ValueError) as exc:
            raise ProviderError("Bank of Canada observation has a bad date") from exc
        try:
            rate = Decimal(str(raw))
        except InvalidOperation as exc:
            raise ProviderError(f"Bank of Canada rate for {day} is not a number") from exc
        if not rate.is_finite() or rate <= 0:
            raise ProviderError(f"Bank of Canada rate for {day} is not positive")
        rates.append((day, rate))
    return sorted(rates, key=lambda item: item[0])
