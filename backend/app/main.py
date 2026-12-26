import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .routers import (
    admin,
    auth,
    channels,
    clients,
    email_status,
    external,
    funnels,
    integrations,
    orders,
    sources,
    stages,
    tasks,
    users,
)
from .seed import seed
from . import ws
from .automation import automation_loop

logger = logging.getLogger("crm.main")

seed()

STATIC_DIR = Path(os.getenv("STATIC_DIR", Path(__file__).resolve().parent.parent / "static"))
STATIC_DIR.mkdir(parents=True, exist_ok=True)
(STATIC_DIR / "avatars").mkdir(parents=True, exist_ok=True)

_stop_event: asyncio.Event | None = None
_scheduler_task: asyncio.Task | None = None
_embedded_task: asyncio.Task | None = None


def _embedded_workers_enabled() -> bool:
    return os.getenv("EMBEDDED_WORKERS", "").strip().lower() in ("1", "true", "yes", "on")


async def _embedded_workers_loop(stop_event: asyncio.Event) -> None:
    """Lightweight background source/offer worker loop for single-command local runs."""
    try:
        import worker as source_worker
        import offer_worker
        from .offer_jobs import redis_configured
    except Exception as exc:
        logger.warning("Embedded workers unavailable: %s", type(exc).__name__)
        return

    tick_seconds = max(10, int(os.getenv("EMBEDDED_WORKER_INTERVAL_SECONDS", "30") or "30"))
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(source_worker.run_cycle)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Embedded source cycle error: %s", type(exc).__name__)

        if not redis_configured():
            try:
                await asyncio.to_thread(offer_worker.run_once, timeout=1)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Embedded offer cycle error: %s", type(exc).__name__)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=tick_seconds)
        except asyncio.TimeoutError:
            continue


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _stop_event, _scheduler_task, _embedded_task
    _stop_event = asyncio.Event()
    _scheduler_task = asyncio.create_task(automation_loop(_stop_event))
    if _embedded_workers_enabled():
        _embedded_task = asyncio.create_task(_embedded_workers_loop(_stop_event))
    yield
    _stop_event.set()
    for bg_task in (_scheduler_task, _embedded_task):
        if bg_task:
            bg_task.cancel()
            try:
                await bg_task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="Simple CRM", lifespan=lifespan)

cors_origins = [
    o.strip()
    for o in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5173,http://localhost:8080,http://localhost",
    ).split(",")
    if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(tasks.router)
app.include_router(clients.router)
app.include_router(stages.router)
app.include_router(funnels.router)
app.include_router(admin.router)
app.include_router(external.router)
app.include_router(email_status.router)
app.include_router(sources.router)
app.include_router(orders.router)
app.include_router(channels.router)
app.include_router(integrations.router)
app.include_router(ws.router)


@app.get("/api/health")
def health():
    return {"status": "ok"}
