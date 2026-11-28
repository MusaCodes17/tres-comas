"""FX rates: store daily provider rates and look them up by date.

Job: keep one ``fx_rates`` row per (pair, date, provider), and answer "what was
the rate on or before this date", so values can be shown in CAD with the rate
and its date. Weekends and holidays have no rate, so the lookup takes the latest
one on or before the date and returns that date (AGENTS.md section 6).

Invariants upheld:
- INV-7: fetching goes through ``connections.call`` (via ``providers.boc_valet``).
- INV-9: rates are ``Decimal`` end to end.
- Direction: a pair ``BASE_QUOTE`` holds units of QUOTE per 1 BASE, so
  ``USD_CAD`` 1.37 means 1 USD = 1.37 CAD. Rates are stored as the provider
  gives them and are never inverted.

Only ``sync_rates`` commits. The lookups are read-only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.connections.providers import boc_valet
from app.models.models import FxRate

PROVIDER = boc_valet.CONNECTION_NAME
BACKFILL_DAYS = 30


@dataclass(frozen=True)
class FxQuote:
    """A stored rate: ``rate`` is units of the quote currency per 1 base, dated ``rate_date``."""

    pair: str
    rate: Decimal
    rate_date: date
    provider: str


def _check_pair(pair: str) -> None:
    """Raises ValueError if ``pair`` is not a supported pair."""
    if pair not in boc_valet.SERIES:
        raise ValueError(f"unknown FX pair {pair!r}; expected one of {sorted(boc_valet.SERIES)}")


def sync_rates(
    db: Session,
    *,
    pair: str,
    today: date,
    client: object | None = None,
) -> int:
    """Fetch and store rates from the last stored date (or 30 days back) up to ``today``.

    ``client`` is an optional httpx.Client, passed through to the provider for tests.

    Dates already stored for this pair and provider are skipped, so overlapping
    ranges add no duplicate rows. If the store is already current, no call is made.

    This function owns its commit. The caller must have no pending changes,
    because ``connections.call`` refuses to run with them.

    Returns:
        The number of rows inserted.

    Raises:
        ValueError: unknown pair, or the session has pending changes.
        ConnectionNotFound, ConnectionDisabled, ConnectionNotConfigured,
        ScopeViolation: raised by ``connections.call``; nothing is stored.
        ProviderError: the provider failed or returned a bad payload; nothing is stored.
    """
    _check_pair(pair)
    latest = db.scalar(
        select(func.max(FxRate.rate_date)).where(FxRate.pair == pair, FxRate.provider == PROVIDER)
    )
    start = latest + timedelta(days=1) if latest is not None else today - timedelta(days=BACKFILL_DAYS)
    if start > today:
        return 0

    fetched = boc_valet.fetch_rates(
        db, pair=pair, start_date=start, end_date=today, client=client
    )
    if not fetched:
        db.commit()
        return 0

    wanted = [day for day, _ in fetched]
    stored = set(
        db.scalars(
            select(FxRate.rate_date).where(
                FxRate.pair == pair,
                FxRate.provider == PROVIDER,
                FxRate.rate_date.in_(wanted),
            )
        )
    )
    inserted = 0
    for day, rate in fetched:
        if day in stored:
            continue
        db.add(FxRate(pair=pair, rate_date=day, rate=rate, provider=PROVIDER))
        stored.add(day)
        inserted += 1
    db.commit()
    return inserted


def _quote(db: Session, statement: Select) -> FxQuote | None:
    """Run a single-row FxRate select and wrap the row as an FxQuote, or return None."""
    row = db.scalar(statement.limit(1))
    if row is None:
        return None
    return FxQuote(pair=row.pair, rate=row.rate, rate_date=row.rate_date, provider=row.provider)


def rate_on_or_before(db: Session, *, pair: str, on_date: date) -> FxQuote | None:
    """The latest stored rate dated on or before ``on_date``, or None if there is none.

    On a weekend or holiday this is the last trading day's rate, and ``rate_date``
    says which day it is.

    Raises:
        ValueError: unknown pair.
    """
    _check_pair(pair)
    statement = (
        select(FxRate)
        .where(FxRate.pair == pair, FxRate.rate_date <= on_date)
        .order_by(FxRate.rate_date.desc(), FxRate.id.desc())
    )
    return _quote(db, statement)


def latest_rate(db: Session, *, pair: str) -> FxQuote | None:
    """The most recent stored rate for ``pair``, or None if none is stored.

    Raises:
        ValueError: unknown pair.
    """
    _check_pair(pair)
    statement = (
        select(FxRate)
        .where(FxRate.pair == pair)
        .order_by(FxRate.rate_date.desc(), FxRate.id.desc())
    )
    return _quote(db, statement)
