"""Durable scheduled workflow rules & inbound email polling worker.

Run with: python integration_worker.py
"""
from __future__ import annotations

import logging
import os
import signal
import threading

from sqlalchemy.orm import Session

from app import email_service
from app.automation import scheduled_cycle
from app.database import SessionLocal
from app.migrate import migrate

logger = logging.getLogger("crm.integration_worker")


def run_cycle(db: Session | None = None) -> dict[str, int]:
    """Run one cycle of scheduled WorkflowRule evaluation and IMAP inbound mail sync."""
    own_session = db is None
    session = SessionLocal() if own_session else db
    fired = 0
    mails = 0
    try:
        try:
            fired = int(scheduled_cycle(session) or 0)
        except Exception:
            session.rollback()
            logger.exception("scheduled_cycle failed")
        try:
            saved = email_service.fetch_inbound_emails(session)
            mails = len(saved)
        except Exception:
            session.rollback()
            logger.exception("fetch_inbound_emails failed")
    finally:
        if own_session:
            session.close()
    return {"workflow_fired": fired, "inbound_mails": mails}


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    migrate()
    try:
        interval = max(5, int(os.getenv("INTEGRATION_SYNC_INTERVAL_SECONDS", "30")))
    except ValueError:
        interval = 30

    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    logger.info("Integration worker started; interval_seconds=%s", interval)
    while not stopped.is_set():
        try:
            counts = run_cycle()
            if counts["workflow_fired"] or counts["inbound_mails"]:
                logger.info(
                    "Integration cycle: workflow_fired=%s inbound_mails=%s",
                    counts["workflow_fired"],
                    counts["inbound_mails"],
                )
        except Exception:
            logger.exception("Integration cycle failed")
        stopped.wait(interval)


if __name__ == "__main__":
    main()
