from fastapi import FastAPI

from app.api.routes.auth import router as auth_router
from app.api.routes.content import router as content_router
from app.api.routes.dashboard import router as dashboard_router
from app.api.routes.health import router as health_router
from app.api.routes.topics import router as topics_router

app = FastAPI(title="Pilgrim Marketing Autopilot")
app.include_router(health_router)
app.include_router(auth_router)
app.include_router(topics_router)
app.include_router(content_router)
app.include_router(dashboard_router)
