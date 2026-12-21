import asyncio
import threading
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from fastapi import FastAPI

from app.api.routes.auth import router as auth_router
from app.api.routes.analytics import router as analytics_router
from app.api.routes.content import router as content_router
from app.api.routes.dashboard import router as dashboard_router
from app.api.routes.health import router as health_router
from app.api.routes.topics import router as topics_router
from app.core.config import get_settings
from app.worker import PublishingWorker


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if not settings.run_worker_in_process:
        yield
        return

    stop_event = threading.Event()
    thread = threading.Thread(
        target=PublishingWorker(settings).run_forever,
        args=(stop_event,),
        name="pilgrim-publishing-worker",
        daemon=True,
    )
    thread.start()
    try:
        yield
    finally:
        stop_event.set()
        await asyncio.to_thread(
            thread.join,
            settings.publish_timeout_seconds + settings.worker_poll_seconds + 30,
        )


app = FastAPI(title="Pilgrim Marketing Autopilot", lifespan=lifespan)
app.include_router(health_router)
app.include_router(auth_router)
app.include_router(analytics_router)
app.include_router(topics_router)
app.include_router(content_router)
app.include_router(dashboard_router)
