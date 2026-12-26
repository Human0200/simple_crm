"""Sequential source polling worker. Run with: python worker.py.

Uses the same sync_source service as the API. Run one worker instance; each
source completes before the next starts.

Kwork sources are owned by channel-worker (Phase 4).
Non-Kwork sources honor Source.sync_interval_seconds.
"""
from __future__ import annotations

import logging
import os
import signal
import threading
from datetime import timedelta
from typing import Callable

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.database import SessionLocal, utc_now
from app.migrate import migrate
from app.routers.sources import sync_source

logger = logging.getLogger("crm.sources")


def _due(source: models.Source) -> bool:
    interval = max(30, min(3600, int(source.sync_interval_seconds or 300)))
    if source.last_synced_at is None:
        return True
    return utc_now() - source.last_synced_at >= timedelta(seconds=interval)


def run_cycle(
    db: Session | None = None,
    *,
    sync_fn: Callable[[int, Session], dict] = sync_source,
    stop_event: threading.Event | None = None,
) -> dict[str, int]:
    """Poll enabled non-Kwork sources due for sync, isolating failures per source."""
    counts = {"succeeded": 0, "failed": 0, "skipped": 0}
    own_session = db is None
    session = SessionLocal() if own_session else db
    try:
        rows = list(
            session.scalars(
                select(models.Source)
                .where(
                    models.Source.enabled.is_(True),
                    models.Source.kind != "kwork",
                )
                .order_by(models.Source.id)
            )
        )
        kwork_count = len(
            list(
                session.scalars(
                    select(models.Source.id).where(
                        models.Source.enabled.is_(True),
                        models.Source.kind == "kwork",
                    )
                )
            )
        )
        due_ids = [row.id for row in rows if _due(row)]
        counts["skipped"] = kwork_count + (len(rows) - len(due_ids))
    finally:
        if own_session:
            session.close()

    for source_id in due_ids:
        if stop_event is not None and stop_event.is_set():
            break
        work_session = SessionLocal() if own_session else db
        try:
            sync_fn(source_id, work_session)
            counts["succeeded"] += 1
            logger.info("source_id=%s status=ok", source_id)
        except Exception as exc:
            counts["failed"] += 1
            try:
                work_session.rollback()
                source = work_session.get(models.Source, source_id)
                if source is not None and not source.last_error:
                    source.last_error = (
                        str(exc.detail)[:1000]
                        if isinstance(exc, HTTPException)
                        else "Источник не удалось синхронизировать. Повторите позже."
                    )
                    work_session.commit()
            except Exception:
                logger.error("source_id=%s status=error_persistence_failed", source_id)
            logger.warning(
                "source_id=%s status=failed error_type=%s",
                source_id,
                type(exc).__name__,
            )
        finally:
            if own_session:
                work_session.close()

    return counts


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    migrate()
    try:
        interval = int(os.getenv("SOURCE_SYNC_INTERVAL_SECONDS", "30"))
        if interval < 15:
            raise ValueError()
    except ValueError:
        raise SystemExit(
            "SOURCE_SYNC_INTERVAL_SECONDS must be an integer >= 15"
        ) from None

    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    logger.info("Source worker started; tick_seconds=%s", interval)
    while not stopped.is_set():
        try:
            counts = run_cycle(stop_event=stopped)
            logger.info(
                "Cycle completed: succeeded=%s failed=%s skipped=%s",
                counts["succeeded"],
                counts["failed"],
                counts["skipped"],
            )
        except Exception as exc:
            logger.error("Cycle failed: error_type=%s", type(exc).__name__)
        stopped.wait(interval)


if __name__ == "__main__":
    main()
