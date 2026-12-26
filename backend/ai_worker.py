"""Bounded background AI analysis of imported orders. Run with: python ai_worker.py."""
from __future__ import annotations

import logging
import os
import signal
import threading
from typing import Callable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import models
from app.ai_service import load_ai_config
from app.database import SessionLocal
from app.migrate import migrate
from app.order_ops import analyze_order

log = logging.getLogger("crm.ai")


def _clamped_batch_size(explicit_limit: int | None = None) -> int:
    if explicit_limit is not None:
        raw = int(explicit_limit)
    else:
        try:
            raw = int(os.getenv("AI_BATCH_SIZE", "3"))
        except ValueError:
            raw = 3
    return max(1, min(20, raw))


def _default_analyze(order_id: int, db: Session) -> None:
    order = db.get(models.Order, order_id)
    if order is not None:
        analyze_order(db, order)


def run_cycle(
    db: Session | None = None,
    *,
    analyze_fn: Callable[[int, Session], object] = _default_analyze,
    limit: int | None = None,
) -> dict[str, int]:
    """Analyze up to `limit` (clamped 1..20) unanalyzed, non-rejected orders with < 3 attempts."""
    batch_limit = _clamped_batch_size(limit)
    own_session = db is None
    session = SessionLocal() if own_session else db
    try:
        cfg = load_ai_config(session)
        if not (cfg.get("configured") and cfg.get("api_key")):
            return {"analyzed": 0, "failed": 0}
        ids = list(
            session.scalars(
                select(models.Order.id)
                .where(
                    or_(
                        models.Order.analysis_json.is_(None),
                        models.Order.analysis_json == "",
                        models.Order.analysis_json == "null",
                    ),
                    models.Order.rejected_at.is_(None),
                    models.Order.analysis_attempts < 3,
                )
                .order_by(models.Order.id)
                .limit(batch_limit)
            )
        )
    finally:
        if own_session:
            session.close()

    result = {"analyzed": 0, "failed": 0}
    for order_id in ids:
        work_session = SessionLocal() if own_session else db
        try:
            analyze_fn(order_id, work_session)
            result["analyzed"] += 1
        except Exception:
            # Provider details and credentials must not enter logs.
            result["failed"] += 1
            log.warning("Analysis failed order_id=%s", order_id)
        finally:
            if own_session:
                work_session.close()
    return result


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    migrate()
    if os.getenv("AI_AUTO_ANALYZE", "false").lower() != "true":
        log.info("Automatic analysis disabled; set AI_AUTO_ANALYZE=true to enable")
        return
    try:
        limit = int(os.getenv("AI_BATCH_SIZE", "3"))
        interval = int(os.getenv("AI_INTERVAL_SECONDS", "300"))
        if not 1 <= limit <= 20 or interval < 30:
            raise ValueError()
    except ValueError:
        raise SystemExit(
            "AI_BATCH_SIZE must be 1..20; AI_INTERVAL_SECONDS >= 30"
        ) from None

    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    log.info("AI worker started; batch_size=%s interval=%s", limit, interval)
    while not stopped.is_set():
        try:
            log.info("Analysis cycle: %s", run_cycle(limit=limit))
        except Exception:
            log.error("Analysis cycle failed; retrying after interval")
        stopped.wait(interval)


if __name__ == "__main__":
    main()
