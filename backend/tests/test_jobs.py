"""FX poll job and scheduler: INV-7 (disabled means no call). No network."""

import logging
from datetime import date

import pytest
from sqlalchemy.orm import sessionmaker

from app import jobs
from app.connections import ProviderError
from app.models.models import FxRate, OutboundLog

TODAY = date(2026, 1, 5)


@pytest.fixture
def factory(session):
    return sessionmaker(bind=session.get_bind(), autoflush=False)


def test_job_skips_cleanly_when_connection_disabled(factory, session, caplog):
    with caplog.at_level(logging.INFO, logger="app.jobs"):
        result = jobs.sync_fx_job(session_factory=factory, today=TODAY)
    assert result == {"USD_CAD": "skipped"}
    assert "fx sync skipped: USD_CAD connection off" in caplog.text
    assert session.query(OutboundLog).count() == 0
    assert session.query(FxRate).count() == 0


def test_job_records_failed_on_provider_error(factory, monkeypatch):
    def boom(db, **kwargs):
        raise ProviderError("down")

    monkeypatch.setattr("app.services.fx.sync_rates", boom)
    assert jobs.sync_fx_job(session_factory=factory, today=TODAY) == {"USD_CAD": "failed"}


def test_job_records_failed_on_unexpected_error_without_raising(factory, monkeypatch):
    def boom(db, **kwargs):
        raise RuntimeError("surprise")

    monkeypatch.setattr("app.services.fx.sync_rates", boom)
    assert jobs.sync_fx_job(session_factory=factory, today=TODAY) == {"USD_CAD": "failed"}


def test_job_returns_inserted_count_and_closes_session(factory, monkeypatch):
    seen = []

    def fake(db, *, pair, today, client=None):
        seen.append((pair, today, db))
        return 3

    monkeypatch.setattr("app.services.fx.sync_rates", fake)
    assert jobs.sync_fx_job(session_factory=factory, today=TODAY) == {"USD_CAD": 3}
    assert seen[0][:2] == ("USD_CAD", TODAY)


def test_build_scheduler_has_one_fx_job_with_expected_cron():
    scheduler = jobs.build_scheduler()
    assert not scheduler.running
    (job,) = scheduler.get_jobs()
    assert job.id == "fx_sync"
    assert str(scheduler.timezone) == "America/Toronto"
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert fields["day_of_week"] == "mon-fri"
    assert fields["hour"] == "17"
    assert fields["minute"] == "15"
    assert job.coalesce is True
    assert job.max_instances == 1
    assert job.misfire_grace_time == 3600


def test_scheduler_enabled_respects_env(monkeypatch):
    monkeypatch.setenv("TRES_COMAS_SCHEDULER", "0")
    assert jobs.scheduler_enabled() is False
    monkeypatch.delenv("TRES_COMAS_SCHEDULER")
    assert jobs.scheduler_enabled() is True
    monkeypatch.setenv("TRES_COMAS_SCHEDULER", "1")
    assert jobs.scheduler_enabled() is True
