"""FX request and response schemas (INV-9: rates leave the API as strings)."""

from pydantic import BaseModel, ConfigDict

from app.services.fx import FxQuote
from app.schemas import dec_str


class FxRateOut(BaseModel):
    pair: str
    rate: str | None
    rate_date: str | None
    provider: str | None
    reason: str | None


def quote_out(pair: str, quote: FxQuote | None, empty_reason: str) -> FxRateOut:
    """Wrap a stored quote, or a null rate with a reason when there is none."""
    if quote is None:
        return FxRateOut(pair=pair, rate=None, rate_date=None, provider=None, reason=empty_reason)
    return FxRateOut(
        pair=pair,
        rate=dec_str(quote.rate),
        rate_date=quote.rate_date.isoformat(),
        provider=quote.provider,
        reason=None,
    )


class FxSyncIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair: str = "USD_CAD"


class FxSyncOut(BaseModel):
    pair: str
    inserted: int
