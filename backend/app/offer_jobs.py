"""Kwork offer submit jobs: dual-mode queue (Redis + SQL fallback) and global throttling."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from . import models, ws
from .ai_service import load_ai_config
from .crypto import CryptoConfigError, CryptoDecryptError, decrypt_secret, encrypt_secret
from .database import utc_now
from .order_ops import parse_analysis, serialize_order

logger = logging.getLogger("crm.offer_jobs")

OfferJob = models.OfferJob

KWORK_SETTINGS_ID = 3
OFFER_THROTTLE_SETTINGS_ID = 4

QUEUE_KEY = "crm:kwork:offer:queue"
THROTTLE_KEY = "crm:kwork:offer:throttle"
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_THROTTLE_SECONDS = 45
DEFAULT_RETRY_DELAY_SECONDS = 30
MIN_OFFER_TEXT_LEN = 150

# Form/validation errors that will not succeed on retry with the same payload.
PERMANENT_ERROR_MARKERS = (
    "не менее 150",
    "минимум 150",
    "должно быть написано не менее",
    "поле описания",
    "некорректн",
    "сессия истекла",
    "войдите",
    "авторизац",
    # Price/cap validation — retrying the same amount never helps.
    "не более",
    "предельной суммы",
    "достигла предельной",
)


def _naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def load_kwork_settings(db: Session) -> dict[str, Any]:
    """Load Kwork auto-offer settings from IntegrationSettings(id=3)."""
    row = db.get(models.IntegrationSettings, KWORK_SETTINGS_ID)
    data = _parse_json_dict(row.data_json if row else None)
    return {"auto_offer": bool(data.get("auto_offer", False))}


def save_kwork_settings(db: Session, auto_offer: bool) -> dict[str, Any]:
    """Persist Kwork auto-offer settings in IntegrationSettings(id=3)."""
    row = db.get(models.IntegrationSettings, KWORK_SETTINGS_ID)
    if row is None:
        row = models.IntegrationSettings(id=KWORK_SETTINGS_ID, data_json="{}")
        db.add(row)
    row.data_json = json.dumps({"auto_offer": bool(auto_offer)}, ensure_ascii=False)
    db.commit()
    return load_kwork_settings(db)


def redis_url() -> str:
    return (os.getenv("REDIS_URL", "") or "").strip()


def redis_configured() -> bool:
    """Return True when REDIS_URL is configured; otherwise SQL fallback mode is used."""
    return bool(redis_url())


def throttle_seconds() -> int:
    try:
        return max(
            0,
            int(os.getenv("KWORK_OFFER_THROTTLE_SECONDS", str(DEFAULT_THROTTLE_SECONDS))),
        )
    except ValueError:
        return DEFAULT_THROTTLE_SECONDS


def retry_delay_seconds() -> int:
    try:
        return max(
            1,
            int(
                os.getenv(
                    "KWORK_OFFER_RETRY_DELAY_SECONDS", str(DEFAULT_RETRY_DELAY_SECONDS)
                )
            ),
        )
    except ValueError:
        return DEFAULT_RETRY_DELAY_SECONDS


def get_redis():
    url = redis_url()
    if not url:
        raise RuntimeError("REDIS_URL не задан")
    import redis

    return redis.Redis.from_url(url, decode_responses=True)


def enqueue_offer_job(job_id: int) -> None:
    """Push job_id to Redis when REDIS_URL is set; no-op in SQL fallback mode."""
    if not redis_configured():
        return
    client = get_redis()
    client.lpush(QUEUE_KEY, str(job_id))


def wait_for_throttle_redis(client) -> None:
    """Block until global Redis Kwork submit throttle window allows another attempt."""
    window = throttle_seconds()
    if window <= 0:
        return
    while True:
        ok = client.set(THROTTLE_KEY, str(time.time()), nx=True, ex=window)
        if ok:
            return
        ttl = client.ttl(THROTTLE_KEY)
        sleep_for = ttl if isinstance(ttl, int) and ttl > 0 else window
        logger.info("redis throttle wait_seconds=%s", sleep_for)
        time.sleep(min(sleep_for, window))


def wait_for_throttle_sql(db: Session) -> None:
    """Respect KWORK_OFFER_THROTTLE_SECONDS using IntegrationSettings(id=4)."""
    window = throttle_seconds()
    row = db.get(models.IntegrationSettings, OFFER_THROTTLE_SETTINGS_ID)
    data = _parse_json_dict(row.data_json if row else None)
    last_sent_at = data.get("last_sent_at")
    if window > 0 and isinstance(last_sent_at, (int, float)):
        elapsed = time.time() - float(last_sent_at)
        if elapsed < window:
            sleep_for = window - elapsed
            logger.info("sql throttle wait_seconds=%.2f", sleep_for)
            time.sleep(sleep_for)

    if row is None:
        row = models.IntegrationSettings(id=OFFER_THROTTLE_SETTINGS_ID, data_json="{}")
        db.add(row)
    row.data_json = json.dumps({"last_sent_at": time.time()}, ensure_ascii=False)
    db.commit()


def acquire_throttle_slot(db: Session) -> None:
    """Acquire global Kwork offer throttle slot (Redis when configured, else SQL)."""
    if redis_configured():
        wait_for_throttle_redis(get_redis())
    else:
        wait_for_throttle_sql(db)


def claim_next_offer_job_sql(db: Session) -> int | None:
    """Atomically claim the oldest due queued/retry OfferJob in SQL fallback mode."""
    for _ in range(5):
        now_dt = utc_now()
        candidate_id = db.scalar(
            select(models.OfferJob.id)
            .where(
                models.OfferJob.status.in_(("queued", "retry")),
                models.OfferJob.next_attempt_at <= now_dt,
            )
            .order_by(models.OfferJob.next_attempt_at.asc(), models.OfferJob.id.asc())
            .limit(1)
        )
        if candidate_id is None:
            return None
        res = db.execute(
            update(models.OfferJob)
            .where(
                models.OfferJob.id == candidate_id,
                models.OfferJob.status.in_(("queued", "retry")),
            )
            .values(
                status="running",
                attempts=models.OfferJob.attempts + 1,
                last_error="",
                updated_at=now_dt,
            )
        )
        db.commit()
        if res.rowcount == 1:
            return int(candidate_id)
    return None


def order_source_kind(db: Session, order: models.Order) -> str:
    if order.source_id:
        source = db.get(models.Source, order.source_id)
        if source and source.kind:
            return source.kind
    host = (urlsplit(order.url or "").hostname or "").lower()
    if host.endswith("kwork.ru"):
        return "kwork"
    if host.endswith("fl.ru") or host.endswith("freelance.ru"):
        return "fl"
    return "manual"


def kwork_project_id(url: str | None) -> str | None:
    match = re.search(r"kwork\.ru/projects/(\d+)", url or "", re.I)
    return match.group(1) if match else None


def kwork_connection(db: Session) -> models.ChannelConnection | None:
    return db.scalar(
        select(models.ChannelConnection)
        .where(
            models.ChannelConnection.provider == "kwork",
            models.ChannelConnection.enabled.is_(True),
        )
        .order_by(models.ChannelConnection.id.asc())
        .limit(1)
    )


def kwork_offer_text(order: models.Order) -> str:
    analysis = parse_analysis(order)
    draft = (analysis or {}).get("response_draft") if analysis else None
    if isinstance(draft, str) and draft.strip():
        return draft.strip()
    template_path = Path(__file__).resolve().parent.parent / "kwork_response_template.txt"
    template = (
        template_path.read_text(encoding="utf-8").strip()
        if template_path.is_file()
        else "Здравствуйте!\n\nМогу выполнить проект «{project_name}».\n\nС уважением,\nКоманда FlowTeam"
    )
    try:
        return template.format(
            project_name=order.title or "", details="", about="Команда FlowTeam"
        )
    except (KeyError, ValueError):
        return template


def kwork_suggested_price(order: models.Order) -> int:
    text = f"{order.title or ''}\n{order.description or ''}"
    nums = [
        int(m.group(0).replace(" ", ""))
        for m in re.finditer(r"\d[\d\s]{2,}", text.replace("\xa0", " "))
    ]
    nums = [n for n in nums if 500 <= n <= 500_000]
    if not nums:
        return 3000
    return max(500, (min(nums) + max(nums)) // 2)


def kwork_max_order_price(order: models.Order) -> int:
    """Best-effort maximum price from Kwork order text (fallback 15000; refined on live form)."""
    from kwork_offer import _price_numbers

    text = f"{order.title or ''}\n{order.description or ''}".replace("\xa0", " ")
    for pattern in (r"Допустимый бюджет до:\s*([^\n]+)", r"Бюджет источника:\s*([^\n]+)"):
        match = re.search(pattern, text, re.I)
        if match:
            nums = [n for n in _price_numbers(match.group(1)) if 500 <= n <= 1_000_000]
            if nums:
                return max(nums)
    nums = [n for n in _price_numbers(text) if 500 <= n <= 1_000_000]
    return max(nums) if nums else 15000


def job_payload(job: models.OfferJob, order: models.Order | None = None) -> dict[str, Any]:
    return {
        "id": job.id,
        "order_id": job.order_id,
        "status": job.status,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "price": job.price,
        "days": job.days,
        "use_max_price": bool(job.use_max_price),
        "last_error": job.last_error or None,
        "next_attempt_at": job.next_attempt_at.isoformat() if job.next_attempt_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        "order": serialize_order(order) if order is not None else None,
    }


def is_permanent_offer_error(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in PERMANENT_ERROR_MARKERS)


def create_offer_job(
    db: Session,
    order: models.Order,
    *,
    text: str,
    price: int,
    days: int,
    use_max_price: bool = False,
) -> models.OfferJob:
    cleaned = (text or "").strip()
    if len(cleaned) < MIN_OFFER_TEXT_LEN:
        raise ValueError(
            f"Текст отклика слишком короткий для Kwork: нужно минимум {MIN_OFFER_TEXT_LEN} символов "
            f"(сейчас {len(cleaned)})."
        )
    active = db.scalar(
        select(models.OfferJob)
        .where(
            models.OfferJob.order_id == order.id,
            models.OfferJob.status.in_(("queued", "running", "retry")),
        )
        .order_by(models.OfferJob.id.desc())
        .limit(1)
    )
    if active:
        raise ValueError(f"Уже есть активная отправка #{active.id} ({active.status})")

    now_dt = utc_now()
    job = models.OfferJob(
        order_id=order.id,
        status="queued",
        text=cleaned,
        price=int(price),
        days=int(days),
        use_max_price=bool(use_max_price),
        max_attempts=DEFAULT_MAX_ATTEMPTS,
        next_attempt_at=now_dt,
        created_at=now_dt,
        updated_at=now_dt,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    enqueue_offer_job(job.id)
    return job


def _mark(db: Session, job: models.OfferJob, **fields: Any) -> models.OfferJob:
    for key, value in fields.items():
        setattr(job, key, value)
    job.updated_at = utc_now()
    db.commit()
    db.refresh(job)
    return job


def _notify_offer_result(
    db: Session,
    order: models.Order,
    *,
    ok: bool,
    error: str = "",
    price: int | None = None,
    days: int | None = None,
) -> None:
    """Broadcast realtime kwork_offer_result notification to active ADMIN/CREATOR users."""
    try:
        rows = (
            db.query(models.User.id)
            .filter(
                models.User.active.is_(True),
                or_(
                    models.User.is_admin.is_(True),
                    models.User.role == models.UserRole.CREATOR,
                ),
            )
            .all()
        )
        user_ids = [int(r[0]) for r in rows]
        if not user_ids or not ws.manager.active:
            return

        message = {
            "type": "kwork_offer_result",
            "ok": bool(ok),
            "order_id": order.id,
            "title": order.title or f"Заявка #{order.id}",
            "price": price,
            "days": days,
            "error": (error or "").strip()[:500] or None,
        }

        async def _broadcast() -> None:
            for uid in user_ids:
                if uid in ws.manager.active:
                    await ws.manager.send_to_user(uid, message)

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_broadcast())
        except RuntimeError:
            asyncio.run(_broadcast())
    except Exception as exc:
        logger.debug("kwork_offer_result broadcast skipped: %s", type(exc).__name__)


def process_offer_job(
    db: Session, job_id: int, *, already_claimed: bool = False
) -> dict[str, Any]:
    """Execute one OfferJob attempt with throttling, credential refresh, and retry/fail transitions."""
    from kwork_offer import submit_offer as kwork_submit_offer

    job = db.get(models.OfferJob, job_id)
    if job is None:
        return {"ok": False, "error": "job not found"}
    if job.status in ("succeeded", "failed", "cancelled"):
        return {"ok": job.status == "succeeded", "status": job.status}

    order = db.get(models.Order, job.order_id)
    if order is None:
        return job_payload(
            _mark(db, job, status="failed", last_error="Заявка не найдена")
        )

    if not already_claimed:
        next_at = _naive_utc(job.next_attempt_at)
        now_dt = utc_now()
        if next_at and next_at > now_dt:
            delay = max(1, int((next_at - now_dt).total_seconds()))
            if not redis_configured():
                return {"ok": False, "status": "deferred", "delay": delay}
            logger.info("offer_job=%s deferred sleep_seconds=%s", job.id, delay)
            time.sleep(min(delay, 120))
            if next_at > utc_now():
                enqueue_offer_job(job.id)
                return {"ok": False, "status": "deferred", "delay": delay}

    def fail_permanent(message: str) -> dict[str, Any]:
        _mark(db, job, status="failed", last_error=message)
        _notify_offer_result(db, order, ok=False, error=message)
        return job_payload(job, order)

    if len((job.text or "").strip()) < MIN_OFFER_TEXT_LEN:
        return fail_permanent(
            f"Текст отклика слишком короткий для Kwork: нужно минимум {MIN_OFFER_TEXT_LEN} символов "
            f"(сейчас {len((job.text or '').strip())})."
        )

    if order_source_kind(db, order) != "kwork":
        return fail_permanent("Не Kwork-заказ")

    project_id = kwork_project_id(order.url)
    if not project_id:
        return fail_permanent("Нет project id в URL")

    connection = kwork_connection(db)
    if not connection or not connection.credentials:
        return fail_permanent("Kwork не подключён")

    try:
        secret = decrypt_secret(connection.credentials, as_http=False)
    except (CryptoConfigError, CryptoDecryptError) as exc:
        return fail_permanent(str(exc))

    if not secret:
        return fail_permanent("Нет учётных данных Kwork")

    if not already_claimed:
        _mark(db, job, status="running", attempts=int(job.attempts or 0) + 1, last_error="")

    acquire_throttle_slot(db)

    result = kwork_submit_offer(
        project_id,
        job.text,
        job.price,
        job.days,
        order_name=order.title or "",
        storage_state=(
            secret.get("storage_state")
            if isinstance(secret.get("storage_state"), dict)
            else None
        ),
        login=str(secret.get("login") or ""),
        password=str(secret.get("password") or ""),
        use_max_price=bool(job.use_max_price),
    )

    new_state = result.pop("storage_state", None) if isinstance(result, dict) else None
    if isinstance(new_state, dict) and new_state.get("cookies"):
        try:
            refreshed = {**secret, "storage_state": new_state}
            connection.credentials = encrypt_secret(refreshed, as_http=False)
            db.commit()
        except Exception:
            db.rollback()

    job = db.get(models.OfferJob, job_id)
    order = db.get(models.Order, job.order_id) if job else None
    if not job or not order:
        return {"ok": False, "error": "job disappeared"}

    if isinstance(result, dict) and result.get("ok"):
        final_price = int(result.get("price") or job.price)
        order.offer_sent_at = utc_now()
        order.offer_price = final_price
        order.offer_days = job.days
        order.rejected_at = None
        safe_result = {k: v for k, v in result.items() if k != "storage_state"}
        _mark(
            db,
            job,
            price=final_price,
            status="succeeded",
            last_error="",
            result=json.dumps(safe_result, ensure_ascii=False)[:4000],
        )
        _notify_offer_result(db, order, ok=True, price=final_price, days=job.days)
        return job_payload(job, order)

    error = str(
        (result.get("error") if isinstance(result, dict) else None)
        or "Не удалось отправить отклик"
    )[:1000]
    if is_permanent_offer_error(error) or int(job.attempts or 0) >= int(
        job.max_attempts or DEFAULT_MAX_ATTEMPTS
    ):
        _mark(db, job, status="failed", last_error=error)
        _notify_offer_result(db, order, ok=False, error=error)
        return job_payload(job, order)

    delay = retry_delay_seconds() * max(1, int(job.attempts or 1))
    next_at = utc_now() + timedelta(seconds=delay)
    _mark(db, job, status="retry", last_error=error, next_attempt_at=next_at)
    enqueue_offer_job(job.id)
    logger.warning(
        "offer_job=%s retry attempts=%s/%s error=%s",
        job.id,
        job.attempts,
        job.max_attempts,
        error[:200],
    )
    return job_payload(job, order)


def maybe_enqueue_kwork_auto_offer(db: Session, order: models.Order) -> dict[str, Any]:
    """Evaluate a Kwork order via AI and queue an auto-offer with max price and AI deadline."""
    from kwork_offer_ai import evaluate_kwork_auto_offer, generate_offer_description

    if not load_kwork_settings(db).get("auto_offer"):
        return {"queued": False, "reason": "disabled"}
    if order.offer_sent_at is not None or order.rejected_at is not None:
        return {"queued": False, "reason": "already_handled"}
    if not kwork_project_id(order.url):
        return {"queued": False, "reason": "no_project_id"}
    if not load_ai_config(db).get("configured"):
        return {"queued": False, "reason": "ai_not_configured"}

    active = db.scalar(
        select(models.OfferJob)
        .where(
            models.OfferJob.order_id == order.id,
            models.OfferJob.status.in_(("queued", "running", "retry", "succeeded")),
        )
        .limit(1)
    )
    if active:
        return {"queued": False, "reason": "already_queued"}

    eval_res = evaluate_kwork_auto_offer(
        db, order.title or "", order.description or ""
    )
    if not eval_res.get("ok"):
        return {"queued": False, "reason": str(eval_res.get("error") or "eval_failed")}
    if not eval_res.get("relevant"):
        return {"queued": False, "reason": str(eval_res.get("reason") or "irrelevant")}

    days = max(1, min(60, int(eval_res.get("days") or 3)))
    max_price = kwork_max_order_price(order)
    gen_res = generate_offer_description(
        db,
        order.title or "Проект",
        order.description or "",
        price=max_price,
        days=days,
    )
    if not gen_res.get("ok") or not gen_res.get("text"):
        return {
            "queued": False,
            "reason": str(gen_res.get("error") or "generate_failed"),
        }

    job = create_offer_job(
        db,
        order,
        text=str(gen_res["text"]),
        price=max_price,
        days=days,
        use_max_price=True,
    )
    return {"queued": True, "job_id": job.id, "price": max_price, "days": days}
