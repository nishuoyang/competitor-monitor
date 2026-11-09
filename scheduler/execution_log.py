"""P2-3: scheduler execution bookkeeping.

APScheduler's MemoryJobStore forgets everything on restart. These helpers
write started / finished / failed / misfired / catch_up events to the
``scheduler_runs`` table so a missed trigger leaves an auditable trace.
"""

from __future__ import annotations

from tools.helpers import get_db


def _record(job_id: str, product_id: str | None, status: str,
            detail: str | None = None) -> None:
    try:
        get_db().insert_scheduler_run(
            job_id=job_id, product_id=product_id, status=status, detail=detail
        )
    except Exception:  # noqa: BLE001 — bookkeeping must never kill the job
        import logging

        logging.getLogger(__name__).warning(
            "scheduler_runs write failed (%s/%s)", job_id, status, exc_info=True
        )


def record_started(job_id: str, product_id: str | None = None) -> None:
    _record(job_id, product_id, "started")


def record_finished(job_id: str, product_id: str | None = None,
                    detail: str | None = None) -> None:
    _record(job_id, product_id, "finished", detail)


def record_failed(job_id: str, product_id: str | None = None,
                  error: str | None = None) -> None:
    _record(job_id, product_id, "failed", error)


def record_missed(job_id: str, product_id: str | None = None,
                  detail: str | None = None) -> None:
    """Called by the APScheduler EVENT_JOB_MISSED listener and by catch-up."""
    _record(job_id, product_id, "misfired", detail)


def record_catch_up(job_id: str, product_id: str | None = None,
                    detail: str | None = None) -> None:
    """A run submitted to compensate for a missed trigger."""
    _record(job_id, product_id, "catch_up", detail)
