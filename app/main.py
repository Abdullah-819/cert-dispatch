"""FastAPI app factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session, sessionmaker

from app.api import campaigns, events, recipients
from app.config import get_settings
from app.db import SessionLocal
from app.logging_config import setup_logging
from app.services.events_bus import EventBus, make_publisher
from app.services.sender import WorkerRegistry, recover_interrupted

STATIC_DIR = Path(__file__).parent / "static"


def create_app(session_factory: sessionmaker[Session] | None = None) -> FastAPI:
    setup_logging(get_settings())
    factory = session_factory or SessionLocal
    bus = EventBus()
    registry = WorkerRegistry(publish=make_publisher(bus, factory))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        recover_interrupted(factory)  # `sending` -> `unknown`, `running` -> `paused`
        yield
        registry.shutdown()  # pause workers after their current send

    app = FastAPI(title="cert-dispatch", version="0.1.0", lifespan=lifespan)
    app.state.session_factory = factory
    app.state.registry = registry
    app.state.bus = bus
    app.state.heartbeat_seconds = 15.0

    api = APIRouter(prefix="/api")
    api.include_router(campaigns.router)
    api.include_router(recipients.router)
    api.include_router(events.router)

    @api.get("/health", tags=["health"])
    def health_api() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(api)

    @app.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    if (STATIC_DIR / "index.html").exists():
        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


app = create_app()
