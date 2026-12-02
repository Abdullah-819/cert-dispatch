"""FastAPI app factory."""

from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

from app.api import campaigns, recipients
from app.config import get_settings
from app.logging_config import setup_logging

STATIC_DIR = Path(__file__).parent / "static"


def create_app() -> FastAPI:
    setup_logging(get_settings())
    app = FastAPI(title="cert-dispatch", version="0.1.0")

    api = APIRouter(prefix="/api")
    api.include_router(campaigns.router)
    api.include_router(recipients.router)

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
