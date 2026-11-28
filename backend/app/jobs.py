"""Scheduled jobs: the daily FX poll and the scheduler that runs it.

Job: call ``fx.sync_rates`` once a weekday after the Bank of Canada publishes,
and build the in-process scheduler. The job never raises: a switched-off or
failing connection degrades to a logged outcome (AGENTS.md section 4.5).

Invariants upheld:
- INV-7: the poll goes through ``fx.sync_rates`` and so ``connections.call``;
  a disabled connection means no call is made.
- INV-9 / logging rules: rates are never logged.

One process, one scheduler (AGENTS.md section 4.6): run uvicorn with
``--workers 1``. Each pair gets its own session, which the job closes.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from datetime import date, datetime
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy.orm import Session

from app.connections import ConnectionDisabled, ConnectionNotConfigured, ProviderError
from app.database import SessionLocal
from app.services import fx

logger = logging.getLogger(__name__)

FX_PAIRS = ("USD_CAD",)
TORONTO = "America/Toronto"
FX_JOB_ID = "fx_sync"


def toronto_today() -> date:
    """Today's calendar date in America/Toronto."""
    return datetime.now(ZoneInfo(TORONTO)).date()


def sync_fx_job(
    session_factory: Callable[[], Session] = SessionLocal,
    today: date | None = None,
) -> dict[str, int | str]:
    """Sync every pair in ``FX_PAIRS``; return per-pair outcome (rows inserted, "skipped" or "failed").

    Each pair uses a fresh session that is always closed; ``sync_rates`` owns
    the commit. Never raises.
    """
    outcomes: dict[str, int | str] = {}
    for pair in FX_PAIRS:
        try:
            day = today if today is not None else toronto_today()
            db = session_factory()
            try:
                outcomes[pair] = fx.sync_rates(db, pair=pair, today=day)
                logger.info("fx sync done: %s", pair)
            finally:
                db.close()
        except (ConnectionDisabled, ConnectionNotConfigured):
            logger.info("fx sync skipped: %s connection off", pair)
            outcomes[pair] = "skipped"
        except ProviderError:
            logger.warning("fx sync failed: %s provider error", pair)
            outcomes[pair] = "failed"
        except Exception:
            logger.exception("fx sync failed: %s unexpected error", pair)
            outcomes[pair] = "failed"
    return outcomes


def build_scheduler() -> BackgroundScheduler:
    """Build (not start) the scheduler with the weekday FX job at 17:15 Toronto time.

    No startup run, so a restart never makes a surprise outbound call.
    """
    scheduler = BackgroundScheduler(timezone=TORONTO)
    scheduler.add_job(
        sync_fx_job,
        trigger="cron",
        day_of_week="mon-fri",
        hour=17,
        minute=15,
        id=FX_JOB_ID,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    return scheduler


def scheduler_enabled() -> bool:
    """True unless ``TRES_COMAS_SCHEDULER`` is "0" (read at call time)."""
    return os.environ.get("TRES_COMAS_SCHEDULER") != "0"
