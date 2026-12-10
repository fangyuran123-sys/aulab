"""FastAPI entry point and application lifecycle."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from aulab.api.routes import router
from aulab.config import Settings, get_settings
from aulab.data.macro_calendar import macro_calendar_sync_loop
from aulab.db.state import StateStore, init_state_store, recover_interrupted_runs
from aulab.engine.telegram_notifier import telegram_monitor_loop
from aulab.engine.worker import shutdown_worker_processes

logger = logging.getLogger(__name__)


async def _recover_expired_runs_loop(store: StateStore) -> None:
    while True:
        await asyncio.sleep(30)
        try:
            await asyncio.to_thread(recover_interrupted_runs, store)
        except Exception as exc:
            logger.warning("Expired run recovery failed: %s", type(exc).__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = cfg
        app.state.store = init_state_store(cfg)
        app.state.tasks = set()
        monitor_task = asyncio.create_task(telegram_monitor_loop(app.state.store, cfg))
        macro_sync_task = asyncio.create_task(macro_calendar_sync_loop())
        recovery_task = asyncio.create_task(_recover_expired_runs_loop(app.state.store))
        try:
            yield
        finally:
            runs = tuple(app.state.tasks)
            for task in runs:
                task.cancel()
            await asyncio.gather(*runs, return_exceptions=True)
            await shutdown_worker_processes()
            monitor_task.cancel()
            macro_sync_task.cancel()
            recovery_task.cancel()
            with suppress(asyncio.CancelledError):
                await monitor_task
            with suppress(asyncio.CancelledError):
                await macro_sync_task
            with suppress(asyncio.CancelledError):
                await recovery_task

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
