"""Dual-mode Kwork offer worker (Redis queue or SQLite/PostgreSQL fallback)."""
from __future__ import annotations

import logging
import os
import signal
import threading
import time
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.database import engine, utc_now
from app.offer_jobs import (
    QUEUE_KEY,
    claim_next_offer_job_sql,
    enqueue_offer_job,
    get_redis,
    process_offer_job,
    redis_configured,
)

logger = logging.getLogger("crm.offer_worker")


def _poll_interval_seconds() -> float:
    try:
        return max(0.2, float(os.getenv("KWORK_OFFER_POLL_SECONDS", "2")))
    except ValueError:
        return 2.0


def _recover_stale_running(session: Session) -> list[int]:
    """Reset jobs stuck in 'running' for >20 minutes back to 'retry'."""
    stale_before = utc_now() - timedelta(minutes=20)
    stale = list(
        session.scalars(
            select(models.OfferJob).where(
                models.OfferJob.status == "running",
                models.OfferJob.updated_at < stale_before,
            )
        )
    )
    for job in stale:
        job.status = "retry"
        job.last_error = (job.last_error or "Прервано: воркер перезапущен").strip()
        job.next_attempt_at = utc_now()
        job.updated_at = utc_now()
    if stale:
        session.commit()
    return [int(j.id) for j in stale]


def requeue_pending(db_or_engine=None) -> int:
    """Recover stale running jobs and, in Redis mode, re-push pending jobs."""
    if isinstance(db_or_engine, Session):
        _recover_stale_running(db_or_engine)
        ids = list(
            db_or_engine.scalars(
                select(models.OfferJob.id)
                .where(models.OfferJob.status.in_(("queued", "retry")))
                .order_by(models.OfferJob.id.asc())
            )
        )
    else:
        with Session(db_or_engine or engine) as session:
            _recover_stale_running(session)
            ids = list(
                session.scalars(
                    select(models.OfferJob.id)
                    .where(models.OfferJob.status.in_(("queued", "retry")))
                    .order_by(models.OfferJob.id.asc())
                )
            )
    if redis_configured():
        for job_id in ids:
            enqueue_offer_job(int(job_id))
    return len(ids)


def _run_once_with_session(session: Session, *, timeout: int = 5) -> str | None:
    if redis_configured():
        client = get_redis()
        item = client.brpop(QUEUE_KEY, timeout=timeout)
        if not item:
            return None
        _, raw = item
        try:
            job_id = int(raw)
        except (TypeError, ValueError):
            logger.warning("invalid queue payload=%r", raw)
            return None
        result = process_offer_job(session, job_id, already_claimed=False)
        logger.info("offer_job=%s status=%s", job_id, result.get("status") or result.get("ok"))
        return str(job_id)

    job_id = claim_next_offer_job_sql(session)
    if job_id is None:
        return None
    result = process_offer_job(session, job_id, already_claimed=True)
    logger.info("offer_job=%s status=%s", job_id, result.get("status") or result.get("ok"))
    return str(job_id)


def run_once(db_or_engine=None, *, timeout: int = 5) -> str | None:
    """Process a single offer job from Redis (if REDIS_URL is set) or SQL offer_jobs."""
    if isinstance(db_or_engine, Session):
        return _run_once_with_session(db_or_engine, timeout=timeout)
    with Session(db_or_engine or engine) as session:
        return _run_once_with_session(session, timeout=timeout)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    stopped = threading.Event()

    def _stop(*_args):
        stopped.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    mode = f"redis({QUEUE_KEY})" if redis_configured() else "sql"
    logger.info("Offer worker started; mode=%s warm_kwork_browser=1", mode)

    try:
        pending = requeue_pending()
        if pending:
            logger.info("requeued pending offer jobs=%s", pending)
    except Exception as exc:
        logger.error("requeue failed: %s", type(exc).__name__)

    poll_interval = _poll_interval_seconds()
    try:
        while not stopped.is_set():
            try:
                processed = run_once(timeout=5)
                if processed is None and not redis_configured():
                    stopped.wait(timeout=poll_interval)
            except Exception as exc:
                logger.error("cycle failed: %s", type(exc).__name__)
                stopped.wait(timeout=3)
    finally:
        try:
            from kwork_browser import shutdown_kwork_browser_session

            shutdown_kwork_browser_session()
            logger.info("kwork browser session closed")
        except Exception as exc:
            logger.debug("kwork browser shutdown failed: %s", type(exc).__name__)


if __name__ == "__main__":
    main()
