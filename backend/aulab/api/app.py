"""FastAPI entry point and application lifecycle."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from aulab.api.routes import router
from aulab.config import Settings, get_settings
from aulab.data.macro_calendar import macro_calendar_sync_loop
from aulab.db.state import init_state_store
from aulab.engine.telegram_notifier import telegram_monitor_loop


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = cfg
        app.state.store = init_state_store(cfg)
        app.state.tasks = {}
        monitor_task = asyncio.create_task(telegram_monitor_loop(app.state.store, cfg))
        macro_sync_task = asyncio.create_task(macro_calendar_sync_loop())
        try:
            yield
        finally:
            monitor_task.cancel()
            macro_sync_task.cancel()
            with suppress(asyncio.CancelledError):
                await monitor_task
            with suppress(asyncio.CancelledError):
                await macro_sync_task

    app = FastAPI(title="AuLab API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router, prefix="/api")
    return app


app = create_app()
