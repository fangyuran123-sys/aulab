"""REST and SSE API routes for instruments, datasources, strategies, and backtests."""

from __future__ import annotations

import asyncio
import html
import inspect
import json
import math
import re
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import cast, func, select, true, update
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.orm import Session, defer, load_only

from aulab.config import Settings
from aulab.data.macro_calendar import build_macro_calendar_timeline, sync_live_macro_calendar
from aulab.data.session import is_monday_open_blackout, validate_timeframe_order
from aulab.db.market_pg import inspect_columns, inspect_tables, load_bars_df, preview_datasource
from aulab.db.state import (
    BAR_CHUNK_SIZE,
    RUN_LEASE_DURATION,
    ArenaRunRow,
    BacktestBarChunkRow,
    BacktestRunRow,
    DataSourceConfigRow,
    StateStore,
    StrategyDraftRow,
    SweepRunRow,
    TelegramAlertConfigRow,
)
from aulab.domain import (
    INSTRUMENT_PRESETS,
    ArenaRequest,
    ArenaRunDetail,
    BacktestRequest,
    DataSourceMapping,
    EquityPoint,
    InstrumentCode,
    JournalAnalysisResponse,
    JournalAnalyzeRequest,
    LeaderboardEntry,
    LiveChartRequest,
    LiveChartResponse,
    MacroCalendarResponse,
    MonitorAiReviewResponse,
    MonitorBoardResponse,
    MultiStartReport,
    MultiStartRequest,
    ParamSpec,
    PerformanceMetrics,
    PortfolioAnalysisResponse,
    PortfolioAnalyzeRequest,
    PortfolioSimulateRequest,
    SignalAiReviewResponse,
    StrategySummary,
    SweepAiAuditRequest,
    SweepAiAuditResponse,
    SweepRequest,
    SweepTrialResult,
    TelegramConfigUpdate,
    TelegramConfigView,
    TelegramTestRequest,
    TelegramWatchTarget,
    TradingCostModel,
)
from aulab.engine.arena import build_arena_candidates
from aulab.engine.decision_ai import audit_sweep_trials, review_live_signal, review_monitor_board
from aulab.engine.live_signal import build_live_chart_snapshot
from aulab.engine.monitor_board import build_monitor_board
from aulab.engine.portfolio import PortfolioLegInput, analyze_portfolio_legs
from aulab.engine.runner import StrategyValidationError, extract_strategy_meta
from aulab.engine.sweep import expand_param_combinations
from aulab.engine.telegram_notifier import (
    _PENDING_BOOTSTRAP_PREFIX,
    TELEGRAM_DEDUP_RETENTION,
    format_telegram_macro_alert,
    mask_bot_token,
    parse_macro_alert_config,
    scoped_telegram_seen_ids,
    send_telegram_message,
)
from aulab.engine.trade_journal import analyze_mt5_statement, build_sample_journal_report
from aulab.engine.worker import (
    cancel_run_subprocess,
    run_job_in_subprocess,
    worker_version_metadata,
)
from aulab.strategies.builtin import BUILTIN_STRATEGIES

router = APIRouter()
PersistedRun = BacktestRunRow | SweepRunRow | ArenaRunRow


def _store(request: Request) -> StateStore:
    return request.app.state.store


def _settings(request: Request) -> Settings:
    return request.app.state.settings


_PUBLIC_DSN_OPTIONS = {"application_name", "connect_timeout", "sslmode", "target_session_attrs"}


def _mask_dsn(dsn: str | None) -> str | None:
    """Expose connection location and non-secret options only."""
    if not dsn:
        return dsn
    try:
        parts = urlsplit(dsn)
        if not parts.scheme.startswith("postgres"):
            return "***"
        netloc = parts.netloc
        if parts.password is not None:
            userinfo, _, host = netloc.rpartition("@")
            netloc = f"{userinfo.split(':', 1)[0]}:***@{host}"
        query = urlencode([
            (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() in _PUBLIC_DSN_OPTIONS
        ])
        return urlunsplit((parts.scheme, netloc, parts.path, query, ""))
    except ValueError:
        return "***"


def _mask_dsn_error(message: str, *dsns: str | None) -> str:
    secrets: set[str] = set()
    for dsn in filter(None, dsns):
        message = message.replace(dsn, _mask_dsn(dsn) or "***")
        try:
            parts = urlsplit(dsn)
        except ValueError:
            continue
        if parts.password:
            secrets.update((parts.password, unquote(parts.password)))
        for key, value in parse_qsl(parts.query):
            if key.lower() not in _PUBLIC_DSN_OPTIONS:
                secrets.update((value, quote(value, safe=""), quote_plus(value)))
    for secret in sorted(secrets, key=len, reverse=True):
        message = message.replace(secret, "***")
    return message


def _mask_worker_error(exc: Exception, job_payload: dict[str, Any]) -> str:
    return _mask_dsn_error(
        str(exc), job_payload["datasource"]["dsn"], job_payload["default_pg_dsn"]
    )


def _row_to_mapping(row: DataSourceConfigRow, *, mask_secret: bool = False) -> DataSourceMapping:
    return DataSourceMapping(
        id=row.id,
        name=row.name,
        instrument=row.instrument,  # type: ignore[arg-type]
        dsn=_mask_dsn(row.dsn) if mask_secret else row.dsn,
        schema_name=row.schema_name,
        table_name=row.table_name,
        symbol_pattern=row.symbol_pattern,
        source_timeframe=row.source_timeframe,
        source_timezone=row.source_timezone,
        ts_col=row.ts_col,
        symbol_col=row.symbol_col,
        open_col=row.open_col,
        high_col=row.high_col,
        low_col=row.low_col,
        close_col=row.close_col,
        volume_col=row.volume_col,
        oi_col=row.oi_col,
    )


def _builtin_to_summary(strategy_id: str) -> StrategySummary:
    cls = BUILTIN_STRATEGIES[strategy_id]
    mod = inspect.getmodule(cls)
    source = inspect.getsource(mod) if mod is not None else inspect.getsource(cls)
    return StrategySummary(
        id=cls.strategy_id,
        name=cls.strategy_name,
        category=cls.category,
        description=cls.description,
        source_type="builtin",
        readonly=True,
        supported_instruments=list(cls.supported_instruments),
        default_timeframe=cls.default_timeframe,
        params=list(cls.param_specs),
        code=source,
    )


def _draft_to_summary(row: StrategyDraftRow, meta: dict[str, Any] | None = None) -> StrategySummary:
    if meta is None:
        try:
            meta = extract_strategy_meta(row.code)
        except StrategyValidationError:
            meta = {}
    return StrategySummary(
        id=row.id,
        name=row.name,
        category=meta.get("category", "自定义"),
        description=row.description,
        source_type="web",
        readonly=False,
        supported_instruments=json.loads(row.supported_instruments_json),
        default_timeframe=row.default_timeframe,
        params=meta.get("params", []),
        code=row.code,
        updated_at=row.updated_at,
    )


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    store = _store(request)
    return {"status": "ok", "state_backend": "sqlite" if store.is_sqlite else "postgres"}


@router.get("/instruments")
def list_instruments() -> list[dict[str, Any]]:
    return [spec.model_dump(mode="json") for spec in INSTRUMENT_PRESETS.values()]


# --- DataSources (PG Read-Only Adapter) -------------------------------------


class InspectTablesBody(BaseModel):
    dsn: str | None = None
    schema_name: str = "public"
    table_name: str | None = None


@router.get("/datasources")
def list_datasources(request: Request) -> list[DataSourceMapping]:
    with _store(request).session() as db:
        rows = db.query(DataSourceConfigRow).order_by(DataSourceConfigRow.instrument, DataSourceConfigRow.name).all()
        return [_row_to_mapping(r, mask_secret=True) for r in rows]


@router.post("/datasources")
def create_datasource(payload: DataSourceMapping, request: Request) -> DataSourceMapping:
    with _store(request).session() as db:
        row = DataSourceConfigRow(
            id=payload.id or uuid4().hex,
            name=payload.name,
            instrument=payload.instrument,
            dsn=payload.dsn,
            schema_name=payload.schema_name,
            table_name=payload.table_name,
            symbol_pattern=payload.symbol_pattern,
            source_timeframe=payload.source_timeframe,
            source_timezone=payload.source_timezone,
            ts_col=payload.ts_col,
            symbol_col=payload.symbol_col,
            open_col=payload.open_col,
            high_col=payload.high_col,
            low_col=payload.low_col,
            close_col=payload.close_col,
            volume_col=payload.volume_col,
            oi_col=payload.oi_col,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _row_to_mapping(row, mask_secret=True)


@router.delete("/datasources/{datasource_id}")
def delete_datasource(datasource_id: str, request: Request) -> dict[str, str]:
    with _store(request).session() as db:
        row = db.get(DataSourceConfigRow, datasource_id)
        if not row:
            raise HTTPException(status_code=404, detail="Datasource not found")
        db.delete(row)
        db.commit()
        return {"deleted": datasource_id}


@router.post("/datasources/inspect")
def inspect_pg_schema(body: InspectTablesBody, request: Request) -> dict[str, Any]:
    dsn = body.dsn or _settings(request).market_pg_dsn
    try:
        tables = inspect_tables(dsn, body.schema_name)
        columns = inspect_columns(dsn, body.schema_name, body.table_name) if body.table_name else []
        return {"tables": tables, "columns": columns}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"PG inspection failed: {_mask_dsn_error(str(exc), dsn)}") from exc


@router.post("/datasources/{datasource_id}/preview")
def preview_saved_datasource(datasource_id: str, request: Request) -> dict[str, Any]:
    with _store(request).session() as db:
        row = db.get(DataSourceConfigRow, datasource_id)
        if not row:
            raise HTTPException(status_code=404, detail="Datasource not found")
        mapping = _row_to_mapping(row)
    try:
        return preview_datasource(mapping, _settings(request).market_pg_dsn)
    except Exception as exc:
        detail = _mask_dsn_error(str(exc), mapping.dsn or _settings(request).market_pg_dsn)
        raise HTTPException(status_code=400, detail=f"Datasource preview failed: {detail}") from exc


# --- Strategies (Built-in + Web-Edited) -------------------------------------


class StrategyUpsertBody(BaseModel):
    name: str
    description: str = ""
    supported_instruments: list[InstrumentCode] = ["AU", "GC", "XAU"]
    default_timeframe: str = "15m"
    code: str


class ValidateStrategyBody(BaseModel):
    code: str


@router.get("/strategies")
def list_strategies(request: Request) -> list[StrategySummary]:
    items = [_builtin_to_summary(sid) for sid in BUILTIN_STRATEGIES]
    with _store(request).session() as db:
        drafts = db.query(StrategyDraftRow).order_by(StrategyDraftRow.updated_at.desc()).all()
        items.extend(_draft_to_summary(d) for d in drafts)
    return items


@router.post("/strategies/validate")
def validate_strategy(body: ValidateStrategyBody) -> dict[str, Any]:
    try:
        meta = extract_strategy_meta(body.code)
        return {"valid": True, "meta": meta}
    except StrategyValidationError as exc:
        return {"valid": False, "error": str(exc)}
    except Exception as exc:
        return {"valid": False, "error": f"Failed to load strategy: {exc}"}


@router.post("/strategies")
def create_strategy(body: StrategyUpsertBody, request: Request) -> StrategySummary:
    try:
        meta = extract_strategy_meta(body.code)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    with _store(request).session() as db:
        row = StrategyDraftRow(
            id=f"web_{uuid4().hex[:12]}",
            name=body.name,
            description=body.description,
            supported_instruments_json=json.dumps(body.supported_instruments),
            default_timeframe=body.default_timeframe,
            code=body.code,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _draft_to_summary(row, meta)


@router.put("/strategies/{strategy_id}")
def update_strategy(strategy_id: str, body: StrategyUpsertBody, request: Request) -> StrategySummary:
    if strategy_id in BUILTIN_STRATEGIES:
        raise HTTPException(status_code=403, detail="Built-in strategies are read-only")
    try:
        meta = extract_strategy_meta(body.code)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    with _store(request).session() as db:
        row = db.get(StrategyDraftRow, strategy_id)
        if not row:
            raise HTTPException(status_code=404, detail="Strategy not found")
        row.name = body.name
        row.description = body.description
        row.supported_instruments_json = json.dumps(body.supported_instruments)
        row.default_timeframe = body.default_timeframe
        row.code = body.code
        row.updated_at = datetime.now(UTC)
        db.commit()
        db.refresh(row)
        return _draft_to_summary(row, meta)


@router.delete("/strategies/{strategy_id}")
def delete_strategy(strategy_id: str, request: Request) -> dict[str, str]:
    if strategy_id in BUILTIN_STRATEGIES:
        raise HTTPException(status_code=403, detail="Built-in strategies cannot be deleted")
    with _store(request).session() as db:
        row = db.get(StrategyDraftRow, strategy_id)
        if not row:
            raise HTTPException(status_code=404, detail="Strategy not found")
        db.delete(row)
        db.commit()
        return {"deleted": strategy_id}


# --- Backtest Runs (Async Subprocess Execution) -----------------------------


async def _start_background_run(
    request: Request,
    execute: Callable[..., Coroutine[Any, Any, None]],
    run_id: str,
    job_payload: dict[str, Any],
    store: StateStore,
    timeout_sec: int,
) -> None:
    tasks = request.app.state.tasks
    task = asyncio.create_task(execute(run_id, job_payload, store, timeout_sec))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def _update_run(
    db: Session,
    model: type[PersistedRun],
    run_id: str,
    expected: tuple[str, ...],
    **values: Any,
) -> bool:
    return db.execute(update(model).where(
        model.id == run_id, model.status.in_(expected),
    ).values(**values)).rowcount == 1


async def _run_with_lease(
    store: StateStore,
    model: type[PersistedRun],
    run_id: str,
    job: Coroutine[Any, Any, dict[str, Any]],
) -> dict[str, Any]:
    worker = asyncio.create_task(job)
    try:
        while True:
            done, _ = await asyncio.wait({worker}, timeout=1)
            if done:
                return worker.result()
            with store.session() as db:
                running = _update_run(
                    db, model, run_id, ("running",),
                    lease_expires_at=datetime.now(UTC) + RUN_LEASE_DURATION,
                )
                db.commit()
            if not running:
                raise asyncio.CancelledError
    finally:
        if not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


def _finish_run(
    db: Session,
    model: type[PersistedRun],
    run_id: str,
    status: str,
    expected: tuple[str, ...] = ("running",),
    **values: Any,
) -> bool:
    return _update_run(
        db, model, run_id, expected, status=status, lease_expires_at=None,
        finished_at=datetime.now(UTC), **values,
    )


async def _execute_backtest_task(
    run_id: str,
    job_payload: dict[str, Any],
    store: StateStore,
    timeout_sec: int,
) -> None:
    with store.session() as db:
        started = datetime.now(UTC)
        if not _update_run(
            db, BacktestRunRow, run_id, ("pending",), status="running", started_at=started,
            lease_expires_at=started + RUN_LEASE_DURATION,
            logs="[system] Launching isolated Backtrader subprocess...\n",
        ):
            return
        db.commit()

    try:
        output = await _run_with_lease(
            store, BacktestRunRow, run_id, run_job_in_subprocess(run_id, job_payload, timeout_sec),
        )
        result, bars = output["result"], output["bars"]
        with store.session() as db:
            if _finish_run(
                db, BacktestRunRow, run_id, "succeeded", result_json=json.dumps(result),
                summary_json=json.dumps(result.get("metrics")), bars_count=len(bars),
                multi_start_json=json.dumps(result["multi_start"]) if result.get("multi_start") else None,
                logs=BacktestRunRow.logs + "\n".join(output.get("logs", [])) + "\n[system] Backtest completed.",
            ):
                db.add_all([
                    BacktestBarChunkRow(
                        run_id=run_id, chunk_index=start // BAR_CHUNK_SIZE,
                        bars_json=json.dumps(bars[start : start + BAR_CHUNK_SIZE]),
                    )
                    for start in range(0, len(bars), BAR_CHUNK_SIZE)
                ])
                db.commit()
    except asyncio.CancelledError:
        with store.session() as db:
            _finish_run(db, BacktestRunRow, run_id, "cancelled",
                        logs=BacktestRunRow.logs + "[system] Backtest cancelled.\n")
            db.commit()
    except Exception as exc:
        detail = _mask_worker_error(exc, job_payload)
        with store.session() as db:
            _finish_run(db, BacktestRunRow, run_id, "failed", error_message=detail,
                        logs=BacktestRunRow.logs + f"[error] {detail}\n")
            db.commit()


@router.post("/backtests")
def submit_backtest(
    payload: BacktestRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> dict[str, str]:
    store = _store(request)
    settings = _settings(request)

    summary, ds_mapping = _resolve_strategy_and_ds(
        payload.strategy_id, payload.datasource_id, payload.timeframe, store,
        instrument=payload.instrument, params=payload.params,
    )

    cost = payload.cost_override or INSTRUMENT_PRESETS[payload.instrument].default_cost
    run_id = uuid4().hex
    mapping = ds_mapping.model_dump(mode="json")
    mapping_digest = sha256(json.dumps(
        {**mapping, "dsn": _mask_dsn(ds_mapping.dsn or settings.market_pg_dsn)}, sort_keys=True,
    ).encode()).hexdigest()
    snapshot_metadata = {
        "warmup_bars": payload.warmup_bars,
        "close_on_end": payload.close_on_end,
        "datasource_mapping_sha256": mapping_digest,
        **worker_version_metadata(),
    }
    with store.session() as db:
        run_row = BacktestRunRow(
            id=run_id,
            status="pending",
            strategy_id=summary.id,
            strategy_name=summary.name,
            strategy_source=summary.source_type,
            strategy_code_snapshot=summary.code,
            snapshot_metadata_json=json.dumps(snapshot_metadata),
            lease_expires_at=datetime.now(UTC) + RUN_LEASE_DURATION,
            params_json=json.dumps(payload.params),
            instrument=payload.instrument,
            datasource_id=payload.datasource_id,
            contract_mode=payload.contract_mode,
            contract=payload.contract,
            roll_adjust=payload.roll_adjust,
            timeframe=payload.timeframe,
            start_time=payload.start_time,
            end_time=payload.end_time,
            cost_json=cost.model_dump_json(),
        )
        db.add(run_row)
        db.commit()

    job_payload = {
        "default_pg_dsn": settings.market_pg_dsn,
        "datasource": mapping,
        "cost": cost.model_dump(mode="json"),
        "instrument": payload.instrument,
        "contract_mode": payload.contract_mode,
        "contract": payload.contract,
        "roll_adjust": payload.roll_adjust,
        "timeframe": payload.timeframe,
        "start_time": payload.start_time.isoformat(),
        "end_time": payload.end_time.isoformat(),
        "code": summary.code,
        "params": payload.params,
        "close_on_end": payload.close_on_end,
        "warmup_bars": payload.warmup_bars,
    }
    background_tasks.add_task(
        _start_background_run, request, _execute_backtest_task,
        run_id, job_payload, store, settings.backtest_timeout_sec,
    )
    return {"run_id": run_id, "status": "pending"}


@router.get("/backtests")
def list_backtests(request: Request, limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
    with _store(request).session() as db:
        rows = (
            db.query(BacktestRunRow)
            .options(
                defer(BacktestRunRow.bars_json),
                defer(BacktestRunRow.result_json),
                defer(BacktestRunRow.logs),
                defer(BacktestRunRow.strategy_code_snapshot),
                defer(BacktestRunRow.snapshot_metadata_json),
                defer(BacktestRunRow.multi_start_json),
            )
            .order_by(BacktestRunRow.created_at.desc())
            .limit(limit)
            .all()
        )
        items: list[dict[str, Any]] = []
        for r in rows:
            metrics = _backtest_summary(r)[0]
            items.append(
                {
                    "id": r.id,
                    "status": r.status,
                    "strategy_id": r.strategy_id,
                    "strategy_name": r.strategy_name,
                    "strategy_source": r.strategy_source,
                    "instrument": r.instrument,
                    "contract_mode": r.contract_mode,
                    "contract": r.contract,
                    "timeframe": r.timeframe,
                    "start_time": r.start_time.isoformat(),
                    "end_time": r.end_time.isoformat(),
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                    "metrics": metrics,
                    "error_message": r.error_message,
                }
            )
        return items


def _backtest_summary(row: BacktestRunRow, *, include_multi_start: bool = False) -> tuple[Any, Any]:
    if row.summary_json is not None:
        multi_start = json.loads(row.multi_start_json) if include_multi_start and row.multi_start_json else None
        return json.loads(row.summary_json), multi_start
    if row.status != "succeeded":
        return None, None
    legacy = json.loads(row.result_json) if row.result_json else {}
    return legacy.get("metrics"), legacy.get("multi_start")


@router.get("/backtests/{run_id}")
def get_backtest_detail(run_id: str, request: Request) -> dict[str, Any]:
    with _store(request).session() as db:
        r = db.get(BacktestRunRow, run_id, options=[defer(BacktestRunRow.bars_json)])
        if not r:
            raise HTTPException(status_code=404, detail="Backtest run not found")
        return {
            "id": r.id,
            "status": r.status,
            "strategy_id": r.strategy_id,
            "strategy_name": r.strategy_name,
            "strategy_source": r.strategy_source,
            "strategy_code_snapshot": r.strategy_code_snapshot,
            "params": json.loads(r.params_json),
            "instrument": r.instrument,
            "datasource_id": r.datasource_id,
            "contract_mode": r.contract_mode,
            "contract": r.contract,
            "roll_adjust": r.roll_adjust,
            "timeframe": r.timeframe,
            "start_time": r.start_time.isoformat(),
            "end_time": r.end_time.isoformat(),
            "cost": json.loads(r.cost_json),
            "logs": r.logs,
            "error_message": r.error_message,
            "result": json.loads(r.result_json) if r.result_json else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        }


@router.get("/backtests/{run_id}/bars")
def get_backtest_bars(
    run_id: str,
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(2000, ge=1, le=10000),
) -> dict[str, Any]:
    """Paginated OHLCV bar slice so the frontend never renders unbounded datasets at once."""
    store = _store(request)
    with store.session() as db:
        run = BacktestRunRow
        count = db.execute(select(run.bars_count).where(run.id == run_id)).one_or_none()
        if count is None:
            raise HTTPException(status_code=404, detail="Backtest run not found")
        total = count.bars_count
        if total is None:
            total, bars = _legacy_bar_page(db, store.is_sqlite, run_id, offset, limit)
        elif offset >= total:
            bars = []
        else:
            first, start = divmod(offset, BAR_CHUNK_SIZE)
            last = (min(total, offset + limit) - 1) // BAR_CHUNK_SIZE
            chunk = BacktestBarChunkRow
            pages = db.scalars(select(chunk.bars_json).where(
                chunk.run_id == run_id, chunk.chunk_index.between(first, last),
            ).order_by(chunk.chunk_index))
            bars = [bar for page in pages for bar in json.loads(page)][start : start + limit]
        return {"total": total, "offset": offset, "bars": bars}


def _legacy_bar_page(
    db: Session, is_sqlite: bool, run_id: str, offset: int, limit: int,
) -> tuple[int, list[Any]]:
    run = BacktestRunRow
    if is_sqlite:
        total = db.scalar(select(func.json_array_length(run.bars_json)).where(run.id == run_id)) or 0
        if offset >= total:
            return total, []
        bar = func.json_each(run.bars_json).table_valued("key", "value")
        values = db.scalars(select(bar.c.value).select_from(run).join(bar, true()).where(
            run.id == run_id, bar.c.key.between(offset, offset + limit - 1),
        ).order_by(bar.c.key))
        return total, [json.loads(value) for value in values]

    payload = cast(run.bars_json, JSONB)
    total = db.scalar(select(func.jsonb_array_length(payload)).where(run.id == run_id)) or 0
    if offset >= total:
        return total, []
    path = cast(f"$[{offset} to {min(total, offset + limit) - 1}]", JSONPATH)
    bars = db.scalar(select(func.jsonb_path_query_array(payload, path)).where(run.id == run_id))
    return total, bars


@router.post("/backtests/{run_id}/cancel")
async def cancel_backtest(run_id: str, request: Request) -> dict[str, Any]:
    with _store(request).session() as db:
        changed = _finish_run(
            db, BacktestRunRow, run_id, "cancelled", expected=("pending", "running"),
            logs=BacktestRunRow.logs + "[system] Cancellation requested.\n",
        )
        db.commit()
        status = db.scalar(select(BacktestRunRow.status).where(BacktestRunRow.id == run_id))
        if status is None:
            raise HTTPException(status_code=404, detail="Backtest run not found")
    killed = changed and await cancel_run_subprocess(run_id)
    return {"id": run_id, "status": status, "terminated_process": killed}


@router.get("/backtests/{run_id}/stream")
async def stream_backtest_status(run_id: str, request: Request) -> StreamingResponse:
    """SSE stream pushing status and logs until the Backtest Run reaches a terminal state."""
    store = _store(request)

    async def event_gen():
        last_payload = ""
        while True:
            if await request.is_disconnected():
                break
            with store.session() as db:
                r = db.get(BacktestRunRow, run_id, options=[load_only(
                    BacktestRunRow.status, BacktestRunRow.logs, BacktestRunRow.error_message,
                )])
                if not r:
                    yield f"data: {json.dumps({'error': 'Not found'})}\n\n"
                    break
                payload = json.dumps(
                    {
                        "id": r.id,
                        "status": r.status,
                        "logs": r.logs,
                        "error_message": r.error_message,
                    }
                )
                status = r.status
            if payload != last_payload:
                last_payload = payload
                yield f"data: {payload}\n\n"
            if status in ("succeeded", "failed", "cancelled"):
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@router.post("/backtests/{run_id}/multi-start")
async def run_backtest_multi_start(
    run_id: str,
    body: MultiStartRequest,
    request: Request,
) -> dict[str, Any]:
    """Run Multi-Start robustness analysis on a completed Backtest Run and persist the summary."""
    store = _store(request)
    settings = _settings(request)
    with store.session() as db:
        r = db.get(BacktestRunRow, run_id, options=[defer(BacktestRunRow.bars_json)])
        if not r:
            raise HTTPException(status_code=404, detail="Backtest run not found")
        if r.status != "succeeded" or not r.result_json:
            raise HTTPException(status_code=400, detail="Multi-Start requires a succeeded backtest run")
        ds_row = db.get(DataSourceConfigRow, r.datasource_id)
        if not ds_row:
            raise HTTPException(status_code=404, detail="Datasource not found")
        ds_mapping = _row_to_mapping(ds_row)
        job_payload = {
            "mode": "multi_start",
            "default_pg_dsn": settings.market_pg_dsn,
            "datasource": ds_mapping.model_dump(mode="json"),
            "cost": json.loads(r.cost_json),
            "instrument": r.instrument,
            "contract_mode": r.contract_mode,
            "contract": r.contract,
            "roll_adjust": r.roll_adjust,
            "timeframe": r.timeframe,
            "start_time": r.start_time.isoformat(),
            "end_time": r.end_time.isoformat(),
            "code": r.strategy_code_snapshot,
            "params": json.loads(r.params_json),
            "start_count": body.start_count,
            "warmup_bars": body.warmup_bars,
            "close_on_end": body.close_on_end,
        }

    try:
        output = await run_job_in_subprocess(
            f"{run_id}_ms_{uuid4().hex[:8]}", job_payload, max(settings.backtest_timeout_sec, 180)
        )
    except Exception as exc:
        detail = _mask_worker_error(exc, job_payload)
        raise HTTPException(status_code=400, detail=f"Multi-Start failed: {detail}") from exc

    multi_start = output["multi_start"]
    with store.session() as db:
        r = db.get(BacktestRunRow, run_id, options=[defer(BacktestRunRow.bars_json)])
        if r and r.result_json:
            parsed = json.loads(r.result_json)
            parsed["multi_start"] = multi_start
            r.result_json = json.dumps(parsed)
            r.multi_start_json = json.dumps(multi_start)
            db.commit()
    return multi_start


# --- Parameter Sweeps (Grid / Random + IS/OOS) ------------------------------


def _resolve_strategy_and_ds(
    strategy_id: str,
    datasource_id: str,
    timeframe: str,
    store: StateStore,
    *,
    instrument: InstrumentCode | None = None,
    params: dict[str, Any] | None = None,
) -> tuple[StrategySummary, DataSourceMapping]:
    declared_instruments: list[InstrumentCode] = []
    if strategy_id in BUILTIN_STRATEGIES:
        summary = _builtin_to_summary(strategy_id)
    else:
        with store.session() as db:
            draft = db.get(StrategyDraftRow, strategy_id)
            if not draft:
                raise HTTPException(status_code=404, detail="Strategy not found")
            try:
                meta = extract_strategy_meta(draft.code)
            except StrategyValidationError as exc:
                raise HTTPException(status_code=422, detail=f"Strategy validation failed: {exc}") from exc
            summary = _draft_to_summary(draft, meta)
            declared_instruments = meta["supported_instruments"]

    with store.session() as db:
        ds_row = db.get(DataSourceConfigRow, datasource_id)
        if not ds_row:
            raise HTTPException(status_code=404, detail="Datasource not found")
        ds_mapping = _row_to_mapping(ds_row)

    if instrument is not None and ds_mapping.instrument != instrument:
        raise HTTPException(
            status_code=422,
            detail=f"Datasource instrument {ds_mapping.instrument} does not match requested instrument {instrument}",
        )
    instrument = instrument or ds_mapping.instrument
    for supported in (summary.supported_instruments, declared_instruments):
        if supported and instrument not in supported:
            raise HTTPException(status_code=422, detail=f"Strategy does not support {instrument}")

    try:
        validate_timeframe_order(ds_mapping.source_timeframe, timeframe)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if params:
        _validate_strategy_params(params, summary.params)
    return summary, ds_mapping


def _validate_strategy_params(params: dict[str, Any], specs: list[ParamSpec]) -> None:
    by_name = {spec.name: spec for spec in specs}
    allowed_types = {
        "int": (int,), "float": (int, float), "bool": (bool,), "str": (str,), "enum": (str,),
    }
    for name, value in params.items():
        spec = by_name.get(name)
        if spec is None:
            raise HTTPException(status_code=422, detail=f"Unknown strategy parameter '{name}'")
        if type(value) not in allowed_types[spec.type]:
            raise HTTPException(status_code=422, detail=f"Parameter '{name}' must be of type {spec.type}")
        if spec.type in ("int", "float"):
            if type(value) is float and not math.isfinite(value):
                raise HTTPException(status_code=422, detail=f"Parameter '{name}' must be finite")
            if spec.min is not None and value < spec.min:
                raise HTTPException(status_code=422, detail=f"Parameter '{name}' must be at least {spec.min}")
            if spec.max is not None and value > spec.max:
                raise HTTPException(status_code=422, detail=f"Parameter '{name}' must be at most {spec.max}")
        if spec.options is not None and value not in spec.options:
            raise HTTPException(status_code=422, detail=f"Parameter '{name}' must be one of {spec.options}")


async def _execute_ranked_task(
    run_id: str,
    job_payload: dict[str, Any],
    store: StateStore,
    timeout_sec: int,
) -> None:
    is_arena = job_payload.get("mode") == "arena"
    model = ArenaRunRow if is_arena else SweepRunRow
    with store.session() as db:
        if not _update_run(
            db, model, run_id, ("pending",), status="running",
            lease_expires_at=datetime.now(UTC) + RUN_LEASE_DURATION,
        ):
            return
        db.commit()

    def on_progress(done: int, total: int) -> None:
        with store.session() as db:
            _update_run(db, model, run_id, ("running",), progress_done=done, progress_total=total)
            db.commit()

    try:
        output = await _run_with_lease(
            store, model, run_id,
            run_job_in_subprocess(run_id, job_payload, max(timeout_sec, 300), on_progress=on_progress),
        )
        with store.session() as db:
            _finish_run(
                db, model, run_id, "succeeded", progress_done=model.progress_total,
                results_json=json.dumps(output["entries" if is_arena else "sweep"]),
            )
            db.commit()
    except asyncio.CancelledError:
        with store.session() as db:
            _finish_run(db, model, run_id, "cancelled")
            db.commit()
    except Exception as exc:
        with store.session() as db:
            _finish_run(db, model, run_id, "failed", error_message=_mask_worker_error(exc, job_payload))
            db.commit()


@router.post("/sweeps")
def submit_sweep(
    payload: SweepRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> dict[str, Any]:
    store = _store(request)
    settings = _settings(request)
    summary, ds_mapping = _resolve_strategy_and_ds(
        payload.strategy_id, payload.datasource_id, payload.timeframe, store, instrument=payload.instrument
    )

    try:
        combos = expand_param_combinations(
            summary.params, payload.axes, payload.method, payload.max_trials
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if payload.walk_forward_folds >= 2 and len(combos) * payload.walk_forward_folds > 750:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Walk-Forward budget ({len(combos)} combos × {payload.walk_forward_folds} folds = "
                f"{len(combos) * payload.walk_forward_folds}) exceeds 750; narrow parameters or folds"
            ),
        )

    cost = payload.cost_override or INSTRUMENT_PRESETS[payload.instrument].default_cost
    sweep_id = uuid4().hex
    with store.session() as db:
        row = SweepRunRow(
            id=sweep_id,
            lease_expires_at=datetime.now(UTC) + RUN_LEASE_DURATION,
            status="pending",
            strategy_id=summary.id,
            strategy_name=summary.name,
            strategy_code_snapshot=summary.code,
            instrument=payload.instrument,
            datasource_id=payload.datasource_id,
            timeframe=payload.timeframe,
            config_json=payload.model_dump_json(),
            progress_done=0,
            progress_total=len(combos),
        )
        db.add(row)
        db.commit()

    job_payload = {
        "mode": "sweep",
        "default_pg_dsn": settings.market_pg_dsn,
        "datasource": ds_mapping.model_dump(mode="json"),
        "cost": cost.model_dump(mode="json"),
        "instrument": payload.instrument,
        "contract_mode": payload.contract_mode,
        "contract": payload.contract,
        "roll_adjust": payload.roll_adjust,
        "timeframe": payload.timeframe,
        "start_time": payload.start_time.isoformat(),
        "end_time": payload.end_time.isoformat(),
        "code": summary.code,
        "combos": combos,
        "objective": payload.objective,
        "min_trades": payload.min_trades,
        "oos_ratio": payload.oos_ratio,
        "top_oos_count": payload.top_oos_count,
        "multi_start_count": payload.multi_start_count,
        "warmup_bars": payload.warmup_bars,
        "walk_forward_folds": payload.walk_forward_folds,
        "close_on_end": payload.close_on_end,
    }
    background_tasks.add_task(
        _start_background_run, request, _execute_ranked_task, sweep_id,
        job_payload, store, settings.backtest_timeout_sec
    )
    return {"sweep_id": sweep_id, "status": "pending", "total_trials": len(combos)}


@router.get("/sweeps")
def list_sweeps(request: Request, limit: int = Query(30, ge=1, le=100)) -> list[dict[str, Any]]:
    with _store(request).session() as db:
        rows = db.query(SweepRunRow).order_by(SweepRunRow.created_at.desc()).limit(limit).all()
        return [
            {
                "id": r.id,
                "status": r.status,
                "strategy_id": r.strategy_id,
                "strategy_name": r.strategy_name,
                "instrument": r.instrument,
                "timeframe": r.timeframe,
                "progress_done": r.progress_done,
                "progress_total": r.progress_total,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "error_message": r.error_message,
            }
            for r in rows
        ]


@router.get("/sweeps/{sweep_id}")
def get_sweep_detail(sweep_id: str, request: Request) -> dict[str, Any]:
    with _store(request).session() as db:
        r = db.get(SweepRunRow, sweep_id)
        if not r:
            raise HTTPException(status_code=404, detail="Sweep run not found")
        return {
            "id": r.id,
            "status": r.status,
            "strategy_id": r.strategy_id,
            "strategy_name": r.strategy_name,
            "instrument": r.instrument,
            "datasource_id": r.datasource_id,
            "timeframe": r.timeframe,
            "config": json.loads(r.config_json),
            "progress_done": r.progress_done,
            "progress_total": r.progress_total,
            "result": json.loads(r.results_json) if r.results_json else None,
            "error_message": r.error_message,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        }


@router.post("/sweeps/{sweep_id}/cancel")
async def cancel_sweep(sweep_id: str, request: Request) -> dict[str, Any]:
    with _store(request).session() as db:
        changed = _finish_run(db, SweepRunRow, sweep_id, "cancelled", expected=("pending", "running"))
        db.commit()
        status = db.scalar(select(SweepRunRow.status).where(SweepRunRow.id == sweep_id))
        if status is None:
            raise HTTPException(status_code=404, detail="Sweep run not found")
    killed = changed and await cancel_run_subprocess(sweep_id)
    return {"id": sweep_id, "status": status, "terminated_process": killed}



@router.post("/sweeps/{sweep_id}/ai-audit", response_model=SweepAiAuditResponse)
async def ai_audit_sweep(
    sweep_id: str,
    body: SweepAiAuditRequest,
    request: Request,
) -> SweepAiAuditResponse:
    """Audit top sweep trials for IS/OOS overfitting via StartLux-Decision."""
    store = _store(request)
    settings = _settings(request)
    if not settings.decision_enabled:
        raise HTTPException(status_code=503, detail="StartLux Decision integration is disabled")
    with store.session() as db:
        r = db.get(SweepRunRow, sweep_id)
        if not r:
            raise HTTPException(status_code=404, detail="Sweep run not found")
        if r.status != "succeeded" or not r.results_json:
            raise HTTPException(status_code=400, detail="AI audit requires a succeeded sweep run")
        parsed = json.loads(r.results_json)
        trials = [SweepTrialResult(**t) for t in (parsed.get("trials") or [])]
        strategy_name = r.strategy_name
        instrument = r.instrument
        timeframe = r.timeframe

    try:
        return await asyncio.to_thread(
            audit_sweep_trials,
            strategy_name,
            instrument,
            timeframe,
            trials,
            settings,
            body.top_n,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"StartLux AI audit failed: {exc}") from exc


# --- Live Chart & Manual Signal Assistant -----------------------------------


def _build_live_snapshot_sync(
    payload: LiveChartRequest,
    summary: StrategySummary,
    ds_mapping: DataSourceMapping,
    settings: Settings,
) -> LiveChartResponse:
    now_utc = datetime.now(UTC)
    if payload.timeframe == "1m":
        fetch_days = 3
    elif payload.timeframe == "5m":
        fetch_days = 6
    elif payload.timeframe == "1h":
        fetch_days = max(payload.lookback_days, 18)
    else:
        fetch_days = max(payload.lookback_days, 10)
    start_utc = now_utc - timedelta(days=fetch_days)
    end_utc = now_utc + timedelta(minutes=5)
    raw_df = load_bars_df(
        mapping=ds_mapping,
        default_dsn=settings.market_pg_dsn,
        start_time=start_utc,
        end_time=end_utc,
        contract=payload.contract,
    )
    return build_live_chart_snapshot(
        raw_df=raw_df,
        strategy_code=summary.code,
        instrument=payload.instrument,
        contract=payload.contract or ds_mapping.symbol_pattern,
        timeframe=payload.timeframe,
        source_timeframe=ds_mapping.source_timeframe,
        user_params=payload.params,
        manual_lots=payload.manual_lots,
        lot_oz=payload.lot_oz,
        now_utc=now_utc,
        trade_start_time=payload.trade_start_time,
    )


@router.post("/live-chart", response_model=LiveChartResponse)
async def get_live_chart(payload: LiveChartRequest, request: Request) -> LiveChartResponse:
    """Return latest OHLCV bars, strategy overlay lines, and closed-bar manual signals."""
    store = _store(request)
    settings = _settings(request)
    summary, ds_mapping = _resolve_strategy_and_ds(
        payload.strategy_id, payload.datasource_id, payload.timeframe, store,
        instrument=payload.instrument, params=payload.params,
    )
    try:
        return await asyncio.to_thread(_build_live_snapshot_sync, payload, summary, ds_mapping, settings)
    except ValueError as exc:
        detail = _mask_dsn_error(str(exc), ds_mapping.dsn, settings.market_pg_dsn)
        raise HTTPException(status_code=400, detail=detail) from exc
    except Exception as exc:
        detail = _mask_dsn_error(str(exc), ds_mapping.dsn, settings.market_pg_dsn)
        raise HTTPException(status_code=500, detail=f"Live chart computation failed: {detail}") from exc


@router.post("/live-chart/ai-review", response_model=SignalAiReviewResponse)
async def ai_review_live_chart(payload: LiveChartRequest, request: Request) -> SignalAiReviewResponse:
    """Evaluate latest live chart signal & market setup via StartLux-Decision."""
    store = _store(request)
    settings = _settings(request)
    if not settings.decision_enabled:
        raise HTTPException(status_code=503, detail="StartLux Decision integration is disabled")
    summary, ds_mapping = _resolve_strategy_and_ds(
        payload.strategy_id, payload.datasource_id, payload.timeframe, store,
        instrument=payload.instrument, params=payload.params,
    )
    try:
        snapshot = await asyncio.to_thread(
            _build_live_snapshot_sync, payload, summary, ds_mapping, settings
        )
        return await asyncio.to_thread(review_live_signal, snapshot, snapshot.latest_signal, settings)
    except ValueError as exc:
        detail = _mask_dsn_error(str(exc), ds_mapping.dsn, settings.market_pg_dsn)
        raise HTTPException(status_code=400, detail=detail) from exc
    except Exception as exc:
        detail = _mask_dsn_error(str(exc), ds_mapping.dsn, settings.market_pg_dsn)
        raise HTTPException(status_code=502, detail=f"StartLux AI review failed: {detail}") from exc


# --- Telegram Signal Push Configuration -------------------------------------


def _tg_row_to_view(row: TelegramAlertConfigRow | None) -> TelegramConfigView:
    if row is None:
        return TelegramConfigView(
            enabled=False,
            has_bot_token=False,
            bot_token_masked="",
            chat_id="",
            datasource_id="xau-market-1m",
            contract="XAUUSD.OTC",
            manual_lots=0.04,
            lot_oz=100.0,
            poll_interval_sec=20,
            watches=[
                TelegramWatchTarget(
                    id="default_intraday",
                    name="日内突破主力",
                    enabled=True,
                    strategy_id="builtin_intraday_breakout_atr",
                    datasource_id="xau-market-1m",
                    contract="XAUUSD.OTC",
                    timeframe="15m",
                    chat_id="",
                    manual_lots=0.04,
                    lot_oz=100.0,
                    params={
                        "lookback": 12,
                        "max_trades_per_day": 1,
                        "close_before_min": 15,
                        "atr_period": 14,
                        "atr_stop_mult": 2.5,
                        "breakeven_atr": 0.0,
                        "trail_atr": 0.0,
                        "lots": 1,
                    },
                )
            ],
        )
    raw_watches = json.loads(row.watches_json or "[]")
    macro_cfg = parse_macro_alert_config(getattr(row, "macro_config_json", "{}"))
    return TelegramConfigView(
        enabled=bool(row.enabled),
        has_bot_token=bool(row.bot_token.strip()),
        bot_token_masked=mask_bot_token(row.bot_token),
        chat_id=row.chat_id,
        datasource_id=row.datasource_id,
        contract=row.contract,
        manual_lots=float(row.manual_lots),
        lot_oz=float(row.lot_oz),
        poll_interval_sec=int(row.poll_interval_sec),
        watches=[TelegramWatchTarget(**w) for w in raw_watches],
        macro_alerts_enabled=bool(macro_cfg["macro_alerts_enabled"]),
        macro_chat_id=str(macro_cfg["macro_chat_id"]),
        macro_yellow_enabled=bool(macro_cfg["macro_yellow_enabled"]),
        macro_red_enabled=bool(macro_cfg["macro_red_enabled"]),
        last_checked_at=row.last_checked_at,
        last_sent_at=row.last_sent_at,
        last_error=row.last_error,
    )


@router.get("/telegram", response_model=TelegramConfigView)
def get_telegram_config(request: Request) -> TelegramConfigView:
    """Read current Telegram alert settings with Bot Token masked."""
    with _store(request).session() as db:
        row = db.get(TelegramAlertConfigRow, "default")
        return _tg_row_to_view(row)


@router.put("/telegram", response_model=TelegramConfigView)
def update_telegram_config(body: TelegramConfigUpdate, request: Request) -> TelegramConfigView:
    """Save Telegram credentials and watched strategy list in the state database."""
    store = _store(request)
    for w in body.watches:
        _resolve_strategy_and_ds(w.strategy_id, w.datasource_id, w.timeframe, store, params=w.params)
    with store.edit_telegram_config() as (db, row):
        if row is None:
            row = TelegramAlertConfigRow(id="default")
            db.add(row)
        seen_ids = scoped_telegram_seen_ids(row)
        old_watches = json.loads(row.watches_json or "[]")
        old_watch_ids = {str(w.get("id")) for w in old_watches if isinstance(w, dict) and w.get("id")}

        if body.clear_bot_token:
            row.bot_token = ""
        elif body.bot_token is not None and body.bot_token.strip():
            row.bot_token = body.bot_token.strip()
        row.enabled = body.enabled
        row.chat_id = body.chat_id.strip()
        row.datasource_id = body.datasource_id
        row.contract = body.contract.strip() or "XAUUSD.OTC"
        row.manual_lots = float(body.manual_lots)
        row.lot_oz = float(body.lot_oz)
        row.poll_interval_sec = int(body.poll_interval_sec)
        row.watches_json = json.dumps([w.model_dump(mode="json") for w in body.watches])
        row.macro_config_json = json.dumps(
            {
                "macro_alerts_enabled": body.macro_alerts_enabled,
                "macro_chat_id": body.macro_chat_id.strip(),
                "macro_yellow_enabled": body.macro_yellow_enabled,
                "macro_red_enabled": body.macro_red_enabled,
            }
        )

        # Only bootstrap newly added watches without resetting last_checked_at for existing active watches.
        if row.last_checked_at is not None:
            new_watch_ids = [w.id for w in body.watches if w.id not in old_watch_ids]
            if new_watch_ids:
                seen_set = set(seen_ids)
                for wid in new_watch_ids:
                    marker = f"{_PENDING_BOOTSTRAP_PREFIX}{wid}"
                    if marker not in seen_set:
                        seen_ids.append(marker)
                        seen_set.add(marker)
        row.sent_signal_ids_json = json.dumps(seen_ids[-TELEGRAM_DEDUP_RETENTION:])
        row.last_error = None
        db.commit()
        db.refresh(row)
        return _tg_row_to_view(row)


@router.post("/telegram/test")
async def test_telegram_push(body: TelegramTestRequest, request: Request) -> dict[str, Any]:
    """Send a test notification to verify Bot Token and Chat ID connectivity."""
    with _store(request).session() as db:
        row = db.get(TelegramAlertConfigRow, "default")
        saved_token = row.bot_token if row else ""
        saved_chat = row.chat_id if row else ""

    token = (body.bot_token or "").strip() or saved_token.strip()
    chat_id = (body.chat_id or "").strip() or saved_chat.strip()
    if not token or not chat_id:
        raise HTTPException(status_code=422, detail="请先保存/填写 Bot Token 和目标 Chat ID")

    target_label = html.escape((body.label or "黄金 XAUUSD.OTC 全局默认").strip())
    if body.macro_test:
        cal = build_macro_calendar_timeline(now_utc=datetime.now(UTC), instrument="XAU", days_past=0, days_ahead=30)
        next_ev = next((e for e in cal.events if e.impact == "CRITICAL"), cal.events[0] if cal.events else None)
        if next_ev is not None:
            from aulab.domain import MonitorMacroEvent

            preview = MonitorMacroEvent(
                code=next_ev.code,
                impact=next_ev.impact,
                title=next_ev.title,
                release_time_utc=next_ev.release_time_utc,
                minutes_until=next_ev.minutes_until,
                guard_level="YELLOW",
                guidance=next_ev.guidance,
                forecast=next_ev.forecast,
                previous=next_ev.previous,
                source=next_ev.source,
            )
            msg = format_telegram_macro_alert(preview, is_test=True)
        else:
            msg = "⚠️ 【测试预览】<b>AuLab 黄金宏观核弹群组预警连通成功</b>"
    else:
        msg = (
            "✅ <b>AuLab Telegram 信号推送连通测试成功</b>\n\n"
            f"📌 <b>监控规则</b>：{target_label}\n"
            f"💬 <b>目标 Chat</b>：<code>{html.escape(chat_id)}</code>\n"
            "⏰ 开启后台推送后，K线收盘确认信号将实时发送到此对话。"
        )
    try:
        await asyncio.to_thread(send_telegram_message, token, chat_id, msg)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --- Strategy + Parameter Leaderboard & Arena -------------------------------


_STORED_COST_CONTEXT = {"stored_cost": True}


def _arena_row_to_detail(row: ArenaRunRow) -> ArenaRunDetail:
    cfg = ArenaRequest.model_validate_json(row.config_json, context=_STORED_COST_CONTEXT)
    raw_entries = json.loads(row.results_json) if row.results_json else []
    entries = [LeaderboardEntry.model_validate(item, context=_STORED_COST_CONTEXT) for item in raw_entries]
    return ArenaRunDetail(
        id=row.id,
        status=row.status,  # type: ignore[arg-type]
        instrument=row.instrument,  # type: ignore[arg-type]
        datasource_id=row.datasource_id,
        config=cfg,
        progress_done=row.progress_done,
        progress_total=row.progress_total,
        entries=entries,
        error_message=row.error_message,
        created_at=row.created_at,
        finished_at=row.finished_at,
    )




@router.get("/leaderboard", response_model=list[LeaderboardEntry])
def get_leaderboard(
    request: Request,
    instrument: str | None = None,
    source_type: str | None = None,
    min_trades: int = 0,
) -> list[LeaderboardEntry]:
    """Aggregate ranked strategy+parameter outcomes from Arena, Backtest, and Sweep runs."""
    entries: list[LeaderboardEntry] = []
    with _store(request).session() as db:
        latest_arena = (
            db.query(ArenaRunRow)
            .filter(ArenaRunRow.status == "succeeded")
            .order_by(ArenaRunRow.created_at.desc())
            .first()
        )
        if latest_arena and latest_arena.results_json:
            for item in json.loads(latest_arena.results_json):
                entry = LeaderboardEntry.model_validate(item, context=_STORED_COST_CONTEXT)
                entry.created_at = latest_arena.finished_at or latest_arena.created_at
                entries.append(entry)

        bt_rows = (
            db.query(BacktestRunRow)
            .options(
                defer(BacktestRunRow.bars_json), defer(BacktestRunRow.result_json),
                defer(BacktestRunRow.logs), defer(BacktestRunRow.strategy_code_snapshot),
                defer(BacktestRunRow.snapshot_metadata_json),
            )
            .filter(BacktestRunRow.status == "succeeded", BacktestRunRow.result_json.is_not(None))
            .order_by(BacktestRunRow.created_at.desc())
            .limit(60)
            .all()
        )
        for r in bt_rows:
            metrics, multi_start = _backtest_summary(r, include_multi_start=True)
            if metrics is None:
                continue
            entries.append(
                LeaderboardEntry(
                    entry_id=f"bt_{r.id}",
                    source_type="backtest",
                    label=r.strategy_name,
                    run_id=r.id,
                    strategy_id=r.strategy_id,
                    strategy_name=r.strategy_name,
                    instrument=r.instrument,  # type: ignore[arg-type]
                    datasource_id=r.datasource_id,
                    contract_mode=r.contract_mode,  # type: ignore[arg-type]
                    contract=r.contract,
                    roll_adjust=r.roll_adjust,  # type: ignore[arg-type]
                    timeframe=r.timeframe,
                    start_time=r.start_time,
                    end_time=r.end_time,
                    params=json.loads(r.params_json or "{}"),
                    cost=TradingCostModel.model_validate_json(r.cost_json, context=_STORED_COST_CONTEXT),
                    metrics=PerformanceMetrics(**metrics),
                    multi_start=MultiStartReport(**multi_start) if multi_start else None,
                    created_at=r.finished_at or r.created_at,
                )
            )

        sweep_rows = (
            db.query(SweepRunRow)
            .filter(SweepRunRow.status == "succeeded", SweepRunRow.results_json.is_not(None))
            .order_by(SweepRunRow.created_at.desc())
            .limit(20)
            .all()
        )
        for sr in sweep_rows:
            cfg = json.loads(sr.config_json)
            res = json.loads(sr.results_json or "{}")
            trials = [t for t in res.get("trials", []) if t.get("passed_min_trades")]
            if not trials:
                trials = res.get("trials", [])
            preset_cost = INSTRUMENT_PRESETS[sr.instrument].default_cost  # type: ignore[index]
            cost = (
                TradingCostModel.model_validate(cfg["cost_override"], context=_STORED_COST_CONTEXT)
                if cfg.get("cost_override")
                else preset_cost
            )
            for t in trials[:3]:
                # Use OOS metrics if available? Keep IS metrics as main metrics and note Top rank.
                entries.append(
                    LeaderboardEntry(
                        entry_id=f"sw_{sr.id}_{t['trial_index']}",
                        source_type="sweep",
                        label=f"{sr.strategy_name} (寻优Top)",
                        sweep_id=sr.id,
                        strategy_id=sr.strategy_id,
                        strategy_name=sr.strategy_name,
                        instrument=sr.instrument,  # type: ignore[arg-type]
                        datasource_id=sr.datasource_id,
                        contract_mode=cfg.get("contract_mode", "single"),
                        contract=cfg.get("contract"),
                        roll_adjust=cfg.get("roll_adjust", "backward_additive"),
                        timeframe=sr.timeframe,
                        start_time=datetime.fromisoformat(cfg["start_time"]),
                        end_time=datetime.fromisoformat(cfg["end_time"]),
                        params=t.get("params", {}),
                        cost=cost,
                        metrics=PerformanceMetrics(**t["is_metrics"]),
                        multi_start=(
                            MultiStartReport(**t["multi_start"])
                            if t.get("multi_start")
                            else None
                        ),
                        created_at=sr.finished_at or sr.created_at,
                    )
                )

    if instrument is not None:
        entries = [e for e in entries if e.instrument == instrument]
    if source_type is not None:
        entries = [e for e in entries if e.source_type == source_type]
    if min_trades > 0:
        entries = [e for e in entries if e.metrics.total_trades >= min_trades]

    entries.sort(
        key=lambda e: (
            e.metrics.sharpe_ratio if e.metrics.sharpe_ratio is not None else -1e9,
            e.metrics.total_return_pct,
        ),
        reverse=True,
    )
    return entries


@router.post("/leaderboard/arena")
def submit_arena(
    payload: ArenaRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> dict[str, Any]:
    """Launch an async multi-strategy Arena benchmark across all built-in + custom strategies."""
    store = _store(request)
    settings = _settings(request)
    with store.session() as db:
        ds_row = db.get(DataSourceConfigRow, payload.datasource_id)
        if not ds_row:
            raise HTTPException(status_code=404, detail="Datasource not found")
        ds_mapping = _row_to_mapping(ds_row)
        drafts = [
            {"id": d.id, "name": d.name, "default_timeframe": d.default_timeframe, "code": d.code}
            for d in db.query(StrategyDraftRow).all()
        ]

    if payload.timeframe_mode != "auto":
        try:
            validate_timeframe_order(ds_mapping.source_timeframe, payload.timeframe_mode)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    candidates = build_arena_candidates(drafts)
    cost = payload.cost_override or INSTRUMENT_PRESETS[payload.instrument].default_cost
    arena_id = uuid4().hex

    with store.session() as db:
        row = ArenaRunRow(
            id=arena_id,
            lease_expires_at=datetime.now(UTC) + RUN_LEASE_DURATION,
            status="pending",
            instrument=payload.instrument,
            datasource_id=payload.datasource_id,
            config_json=payload.model_dump_json(),
            progress_done=0,
            progress_total=len(candidates),
        )
        db.add(row)
        db.commit()

    job_payload = {
        "mode": "arena",
        "default_pg_dsn": settings.market_pg_dsn,
        "datasource": ds_mapping.model_dump(mode="json"),
        "cost": cost.model_dump(mode="json"),
        "instrument": payload.instrument,
        "contract_mode": payload.contract_mode,
        "contract": payload.contract,
        "roll_adjust": payload.roll_adjust,
        "timeframe_mode": payload.timeframe_mode,
        "start_time": payload.start_time.isoformat(),
        "end_time": payload.end_time.isoformat(),
        "warmup_bars": payload.warmup_bars,
        "multi_start_count": payload.multi_start_count,
        "close_on_end": payload.close_on_end,
        "candidates": candidates,
    }
    background_tasks.add_task(
        _start_background_run, request, _execute_ranked_task, arena_id,
        job_payload, store, settings.backtest_timeout_sec
    )
    return {"arena_id": arena_id, "status": "pending", "total_candidates": len(candidates)}


@router.get("/leaderboard/arena/latest", response_model=ArenaRunDetail | None)
def get_latest_arena(request: Request) -> ArenaRunDetail | None:
    """Fetch the most recent Arena benchmark run (if any)."""
    with _store(request).session() as db:
        row = db.query(ArenaRunRow).order_by(ArenaRunRow.created_at.desc()).first()
        return _arena_row_to_detail(row) if row else None


@router.get("/leaderboard/arena/{arena_id}", response_model=ArenaRunDetail)
def get_arena_detail(arena_id: str, request: Request) -> ArenaRunDetail:
    """Fetch status and ranked results for a specific Arena benchmark run."""
    with _store(request).session() as db:
        row = db.get(ArenaRunRow, arena_id)
        if not row:
            raise HTTPException(status_code=404, detail="Arena run not found")
        return _arena_row_to_detail(row)


# --- MT5 EA Source Download & Dual-Mode Catalog -------------------------------
_EA_MT5_DIR = (Path(__file__).resolve().parents[3] / "ea" / "mt5").resolve()

_EA_METADATA: dict[str, dict[str, Any]] = {
    "AuLab_RSRS_Keltner_Dual_XAU_1h.mq5": {
        "strategy_id": "builtin_rsrs_keltner_dual",
        "title": "RSRS + Keltner 双引擎净持仓组合",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202601,
        "recommended": True,
        "summary": "总榜第 1 · 7/7 年全正收益 · RSRS 宏观斜率 + Keltner 通道双引擎内部轧差，锁仓版按 Magic 隔离，净持仓版直接统管净仓。",
    },
    "AuLab_SmcSweep_XAU_1h.mq5": {
        "strategy_id": "builtin_smc_sweep",
        "title": "SMC 流动性扫荡 (FVG评分+时段过滤)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202602,
        "recommended": True,
        "summary": "总榜第 2 · 最大回撤仅 4.98%、收益回撤比 5.64x · 内置 FVG 矩形框与暗色 HUD 状态看板，低回撤狙击主力。",
    },
    "AuLab_HawkesSweep_XAU_1h.mq5": {
        "strategy_id": "builtin_hawkes_exhaustion",
        "title": "Hawkes 自激发冲量扫损回踩",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202603,
        "recommended": True,
        "summary": "总榜第 3 · 全场最高盈亏比 PF 2.25 · 离散 Hawkes 自激发过程量化踩踏冲击，捕捉扫损收回大波段。",
    },
    "AuLab_KalmanHurst_XAU_1h.mq5": {
        "strategy_id": "builtin_kalman_hurst_regime",
        "title": "Kalman 卡尔曼状态滤波 + Hurst 市场切换",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202604,
        "recommended": True,
        "summary": "与趋势引擎低相关（0.35~0.38）的最佳组合平滑拼图 · 双状态卡尔曼滤波 + Hurst 趋势/震荡识别。",
    },
    "AuLab_AdxRegimeDual_XAU_1h.mq5": {
        "strategy_id": "builtin_adx_regime_dual",
        "title": "ADX 双腿状态切换 (回归+突破)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202605,
        "recommended": True,
        "summary": "总榜第 4 · 6/7 年正收益 · ADX 自动切换唐奇安突破腿与 Z-score 回归腿，支持单腿/双腿灵活配置。",
    },
    "AuLab_VortexVol_XAU_1h.mq5": {
        "strategy_id": "builtin_vortex_vol_expansion",
        "title": "Vortex 涡流 + 波动率扩张",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202606,
        "recommended": True,
        "summary": "总榜第 6 · 7/7 年全正收益 · VI+/VI- 方向涡流差叠加短/长 ATR 扩张过滤，代码极简、实盘几乎零偏差。",
    },
    "AuLab_LondonNyMomentum_XAU_1h.mq5": {
        "strategy_id": "builtin_london_ny_momentum",
        "title": "欧美核心时段动量延续",
        "category": "日内突破",
        "timeframe": "1h",
        "hedging_magic": 202607,
        "recommended": True,
        "summary": "总榜第 9 · 仅在伦敦-纽约主力窗口（UTC 07–16）突破建仓，避开亚盘噪音，内置券商 UTC 偏移适配参数。",
    },
    "AuLab_DualMa_EMA200_XAU_1h.mq5": {
        "strategy_id": "builtin_dual_ma_ema200",
        "title": "双均线 + EMA200大周期过滤",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202608,
        "recommended": False,
        "summary": "总榜第 10 · 经典大周期 EMA(200) 顺势过滤 + 吊灯止盈与二次上车，稳健易理解。",
    },
    "AuLab_IntradayBreakout_XAU_15m.mq5": {
        "strategy_id": "builtin_intraday_breakout_atr",
        "title": "日内突破 + 每日限次 + ATR风控 (15m)",
        "category": "日内突破",
        "timeframe": "15m",
        "hedging_magic": 202609,
        "recommended": False,
        "summary": "15m 日内突破通道，每日限开 1 次、美东收盘前自动平仓不过夜，适合日内短线实验。",
    },
    "小科比7合1.mq5": {
        "strategy_id": "builtin_kobe_7in1",
        "title": "小科比7合1 · 红蓝止损版 (机器人v4.1 三线共振)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202610,
        "recommended": False,
        "summary": "100% 复刻 TradingView 七合一三线同向亮灯 + 原版红/蓝「损xxxx」止损线（最远趋势线影线回溯 + 服务端SL + 图表止损线与暗色HUD）。",
    },
    "AuLab_RSRS_XAU_1h.mq5": {
        "strategy_id": "builtin_rsrs_timing",
        "title": "RSRS 阻力支撑相对强度 (单引擎)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202611,
        "recommended": False,
        "summary": "单引擎 RSRS 斜率择时版（净持仓单 EA）；多策略并跑优先使用上方的 RSRS+Keltner 双引擎版。",
    },
    "AuLab_Keltner_XAU_1h.mq5": {
        "strategy_id": "builtin_keltner_breakout",
        "title": "Keltner / ATR 自适应通道突破 (单引擎)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202612,
        "recommended": False,
        "summary": "单引擎 Keltner 通道突破版（净持仓单 EA）；多策略并跑优先使用上方的 RSRS+Keltner 双引擎版。",
    },
    "AuLab_SupertrendBreak_XAU_1h.mq5": {
        "strategy_id": "builtin_supertrend_state_break",
        "title": "Supertrend ATR 状态突破 (近期爆发力#1)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202613,
        "recommended": True,
        "summary": "2025–2026 近期爆发力第 1（25+收益 +32.8% / 夏普 1.90 / 2026 +9.0%）· ATR(14)x3 波动带状态切换 + 0.25%/ATR 动态复利定仓 + 5 ATR 吊灯追踪。",
    },
    "AuLab_AoMomentum_XAU_1h.mq5": {
        "strategy_id": "builtin_awesome_oscillator_trend",
        "title": "AO 零轴动量 + ATR 风险管理 (总榜#1)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202614,
        "recommended": True,
        "summary": "全库总榜第 1（夏普 0.90 / 总收益 +86.7% / 25+夏普 1.75）· AO(5,34) 零轴突破 + EMA(150) 宏观顺势过滤 + 0.25%/ATR 动态复利定仓与 4.5 ATR 吊灯。",
    },
    "AuLab_KamaMacro_XAU_1h.mq5": {
        "strategy_id": "builtin_adaptive_regime_trend",
        "title": "KAMA 自适应趋势 + 宏观过滤 (收益回撤比#1)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202615,
        "recommended": True,
        "summary": "全库收益回撤比第 1（7.61 · 总收益 +125.1% / 回撤 16.4%）· KAMA(15) 波动标准差突破 + EMA(200) 过滤 + 0.25%/ATR 动态定仓 + 20 根冷却重入。",
    },
    "AuLab_KamaChandelier_XAU_1h.mq5": {
        "strategy_id": "builtin_kama_chandelier",
        "title": "KAMA 自适应吊灯 · 纯激进版 (全库收益#1)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202616,
        "recommended": False,
        "summary": "全库绝对收益第 1（+213.7% / 回撤 48.6%）· 无宏观过滤双向猛攻 + 0.50%/ATR 高弹性动态复利定仓 + 4 ATR 吊灯止损，适合模拟盘极限激进测试。",
    },
    "AuLab_RangeFilterPullback_XAU_1h.mq5": {
        "strategy_id": "builtin_range_filter_pullback",
        "title": "Range Filter 阶梯回踩趋势 (S级总榜#1 · 双通道全过)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202617,
        "recommended": True,
        "summary": "小科比7合1 专业重构寻优版（🚀 S级总榜第 1 · DUAL_PASS · 6.5Y +139.8% / MDD 11.2% / RM 12.44x 全库第 1 / 夏普 1.14 / 7/7年全正）· Range Filter(14,4.25)+EMA(150) 锚定主趋势，等回踩动态阶梯支撑企稳入场 + 0.25%/ATR 定仓 + 4.5 ATR 吊灯追踪。",
    },
    "AuLab_WeeklyTwap_XAU_1h.mq5": {
        "strategy_id": "builtin_weekly_twap_retest",
        "title": "周度 TWAP 价值回踩趋势 (零寻优默认参数 · 双通道全过)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202618,
        "recommended": True,
        "summary": "TradingView 开源锚定价值思想纯 OHLC 化（🚀 DUAL_PASS · 零参数寻优 · 6.5Y +103.6% / 夏普 1.02 / MDD 18.6% / RM 5.56x / 6/7年正 / 与 Top3 相关性 0.58 · ΔSharpe +0.048）· 本周时间加权均价(TWAP)较上周抬升/下移定方向，等回踩本周 TWAP 企稳右侧入场 + 0.25%/ATR 定仓 + 5.0 ATR 吊灯追踪，零成交量 OTC 源 100% 适用。",
    },
    "AuLab_DorseyRvi_XAU_1h.mq5": {
        "strategy_id": "builtin_dorsey_rvi_donchian",
        "title": "Dorsey 相对波动率突破 (双通道全过 · RM 8.24x)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202619,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 零寻优硬核进攻核（6.5Y 夏普 1.008 / +114.3% / MDD 13.9% / RM 8.24x / PF 1.43 / OTC +1.49% PF 1.31 / 高摩擦双源大赚）· Donald Dorsey RVI(10,14) 方向性波动率门控 20 根 Donchian 突破 + 0.25%/ATR 定仓 + 5.0 ATR 吊灯。",
    },
    "AuLab_AtrRatioBulge_XAU_1h.mq5": {
        "strategy_id": "builtin_atr_ratio_bulge",
        "title": "ATR 比率波动鼓包 (双通道全过 · 超低相关<0.50)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202620,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 超低相关狙击独角兽（6.5Y 夏普 0.929 / MDD 仅 9.8% / PF 1.68 / 6/6吊灯全正 / Top5 S级全线相关<0.50 / 双源拉高 S 级组合 +0.043 & +0.266）· ATR(9)/ATR(36) > 1.35 鼓包回落 < 1.20 狙击入场。",
    },
    "AuLab_SwingArmFib_XAU_1h.mq5": {
        "strategy_id": "builtin_swingarm_fib_pullback",
        "title": "SwingArm ATR 斐波那契回踩 (双通道全过 · 低相关)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202621,
        "recommended": True,
        "summary": "🚀 DUAL_PASS BlackFlag 黄金名作（6.5Y 夏普 0.872 / +89.9% / RM 4.59x / OTC PF 1.15 / Top5 相关 0.46~0.68 / 组合 ΔSharpe +0.018）· ATR(28)x5 单向棘轮确立主趋势，等回踩 61.8% 黄金分割带企稳右侧入场。",
    },
    "AuLab_RobustMad_XAU_1h.mq5": {
        "strategy_id": "builtin_robust_mad_channel",
        "title": "稳健中位数 MAD 通道 (双通道全过 · 抗插针)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202622,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 非参数抗极值通道（6.5Y 夏普 0.729 / +74.0% / RM 4.18x / 6/6吊灯全正 / OTC +2.71% PF 1.64 / 高摩擦 OTC PF 1.53）· 滚动 Median(30) +/- 2*1.4826*MAD 免疫黄金闪崩插针。",
    },
    "AuLab_ChopDonchian_XAU_1h.mq5": {
        "strategy_id": "builtin_chop_donchian",
        "title": "CHOP 分形维数突破 (双通道全过 · MDD 14.2%)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202623,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 分形趋势度门控（6.5Y 夏普 0.689 / +61.1% / MDD 14.2% / RM 4.31x / OTC PF 1.21 / 高摩擦双源全正）· Choppiness Index(14) < 38.2 严格屏蔽横盘震荡，只在趋势态触发 20 根突破。",
    },
    "AuLab_DorseyMassIndex_XAU_1h.mq5": {
        "strategy_id": "builtin_dorsey_mass_index",
        "title": "Dorsey 质量指数波动鼓包 (超正交拼图 · 相关仅0.39)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202624,
        "recommended": True,
        "summary": "🧩 LOW_CORR 超正交防守拼图（6.5Y MDD 仅 9.4% / PF 1.43 / OTC +2.09% PF 2.51 / 6/6吊灯全正 / Top5 S级最高相关仅 0.399 / 双源拉高 S 级组合）· Mass Index > 27 回落 < 26.5 低频狙击。",
    },
    "AuLab_WaveTrend_XAU_1h.mq5": {
        "strategy_id": "builtin_wavetrend_pullback",
        "title": "WaveTrend 趋势回踩重启 (TV第1高赞改造)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202625,
        "recommended": True,
        "summary": "🧩 LOW_CORR TradingView 全站最高赞 LazyBear WaveTrend(10,21) 顺势改造（6.5Y 夏普 0.825 / +81.4% / OTC +2.07% PF 1.70 / 6/6吊灯全正 / 高摩擦双源全赚）· EMA(200) 顺势 + 零轴回踩金叉重启。",
    },
    "AuLab_MadridRibbon_XAU_1h.mq5": {
        "strategy_id": "builtin_madrid_ribbon_pullback",
        "title": "Madrid 均线丝带回踩 (301笔低换手)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202626,
        "recommended": False,
        "summary": "🧩 LOW_CORR Madrid 5 线均线丝带回踩（6.5Y 夏普 0.815 / +76.0% / PF 1.43 / 301笔低换手 / OTC PF 1.58 / 高摩擦双源大赚）· EMA(10~100) 完全扇形排列后回踩 EMA30 收回 EMA20。",
    },
    "AuLab_DeMarkRei_XAU_1h.mq5": {
        "strategy_id": "builtin_demark_rei_retest",
        "title": "DeMark REI 范围扩张重启 (纯OHLC零均线)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202627,
        "recommended": False,
        "summary": "🧩 LOW_CORR Tom DeMark REI(8) 回调重启（6.5Y 夏普 0.794 / +80.4% / 6/7年正 / OTC +2.15% PF 1.73 / 高原极平）· 纯价格范围扩张指数探底回升上穿 -45 右侧入场。",
    },
    "AuLab_Cci100Hook_XAU_1h.mq5": {
        "strategy_id": "builtin_cci100_regime_hook",
        "title": "CCI ±100 区间勾头 (超低相关 0.28~0.47)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202628,
        "recommended": True,
        "summary": "🧩 LOW_CORR 超低相关极值锁定状态机（Top5 相关仅 0.28~0.47 / 6.5Y 夏普 0.739 / 组合 ΔSharpe +0.020 / 6/6吊灯全正 / OTC +2.14% PF 1.42）· CCI(20) 破 ±100 锁定态势后等中区勾头。",
    },
    "AuLab_VarianceRatio_XAU_1h.mq5": {
        "strategy_id": "builtin_variance_ratio_donchian",
        "title": "Lo-MacKinlay 方差比突破 (MDD 12.6% · OTC PF 2.77)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202629,
        "recommended": False,
        "summary": "🧩 LOW_CORR 随机游走方差比检验策略（6.5Y MDD 仅 12.6% / 6/7年正 / 6/6吊灯全正 / OTC +3.03% PF 2.77 / 高摩擦 OTC PF 2.56）· VR(20, q=4) > 1.10 门控 20 根突破。",
    },
    "AuLab_RunsTest_XAU_1h.mq5": {
        "strategy_id": "builtin_runs_test_donchian",
        "title": "游程检验趋势聚类突破 (MDD 11.3% · OTC PF 2.99)",
        "category": "趋势跟踪",
        "timeframe": "1h",
        "hedging_magic": 202630,
        "recommended": False,
        "summary": "🧩 LOW_CORR 非参数 Wald-Wolfowitz 游程检验策略（6.5Y MDD 仅 11.3% / 相关 0.44~0.54 / 6/6吊灯全正 / OTC +3.28% PF 2.99 / 高摩擦 OTC PF 2.80）· 25 根涨跌符号聚类 Z <= -1.0 门控突破。",
    },
    "AuLab_ChandeQstick_XAU_1h.mq5": {
        "strategy_id": "builtin_chande_qstick_trend",
        "title": "Chande Qstick 实体动能趋势 (全周期#1 · 夏普 1.43 · RM 18.3x)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202631,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 百赛道全周期 #1 王者（6.5Y 夏普 1.425 / +263.5% / RM 18.28x / PF 1.69 / 高摩擦夏普 1.131 / 5/5 周期压力全正 / 组合 ΔSharpe +0.204）· 零 Donchian，10期 Qstick/ATR > 0.25 + SMA(48) + IAR 定仓 + 5L/5S 对称吊灯。",
    },
    "AuLab_MonthlyOpenWeekIB_XAU_1h.mq5": {
        "strategy_id": "builtin_monthly_open_week_ib",
        "title": "月度首周初始平衡突破 (7/7年全正 · 4所全赚 · PF 2.10)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202632,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 机构日历锚点王者（6.5Y 夏普 1.246 / MDD 9.75% / PF 2.10 / 7/7正年 / 高摩擦夏普 1.112 / 4交易所 XAU/OTC/GC/AU 全正 / 最大相关 0.43）· 每月前5个完整交易日构筑 IB 区间 + 5L/5S 对称吊灯。",
    },
    "AuLab_SoldiersElderPower_XAU_1h.mq5": {
        "strategy_id": "builtin_soldiers_elder_power",
        "title": "三兵 Elder 多空能量趋势 (7/7年全正 · 夏普 1.33 · 2022 +13.8%)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202633,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 价格行为与订单流共振（6.5Y 夏普 1.334 / +148.5% / MDD 9.95% / RM 14.93x / 7/7正年 / 2022 熊市 +13.8% / COMEX GC +36.3%）· ATR 过滤三兵 + 10期平滑 Elder 净能量 + 5L/3S 吊灯。",
    },
    "AuLab_ClvTrDrift_XAU_1h.mq5": {
        "strategy_id": "builtin_clv_tr_drift",
        "title": "CLV × TR 拍卖漂移趋势 (全周期#1 PF 2.75 · 零Donchian)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202634,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 全周期最高盈亏比（6.5Y 夏普 1.178 / PF 2.75 / 高摩擦夏普 1.119 PF 2.58 / OTC +5.59% PF 4.87 / 最大相关 0.43）· 10期 CLV > 0.40 × 净实体 TR 效率 >= 0.40，极低换手高抗摩擦。",
    },
    "AuLab_TrDriftParabolicSar_XAU_1h.mq5": {
        "strategy_id": "builtin_tr_drift_parabolic_sar",
        "title": "TR 漂移效率 Parabolic SAR (超正交相关≤0.36 · MDD 7.4%)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202635,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 零 Chandelier 出场正交防守王（6.5Y MDD 仅 7.38% / 全52内置最高相关仅 0.363 / 4交易所全正 / 2022 熊市 +4.5%）· TR 漂移效率 > 0.45 叠加 Wilder Parabolic SAR (0.02/0.20) 加速离场。",
    },
    "AuLab_Vr4TrDrift_XAU_1h.mq5": {
        "strategy_id": "builtin_vr4_tr_drift",
        "title": "Lo-MacKinlay VR(4) 漂移趋势 (7/7正年 · 4所全赚 · PF 2.28)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202636,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 计量持续性全天候冠军（6.5Y 夏普 0.990 / MDD 8.84% / PF 2.28 / 7/7正年 / 4交易所全正 GC +33.1% / 相关 0.43）· 48h 方差比 VR(4)>1.10 × 净实体 TR 效率 >= 0.40 + 5L/3S 吊灯。",
    },
    "AuLab_CalmAtrQstick_XAU_1h.mq5": {
        "strategy_id": "builtin_calm_atr_qstick",
        "title": "平静波动发射台 Qstick (4所全赚 · 2022 压力 +12.1%)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202637,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 低波危机 Alpha 引擎（6.5Y 夏普 1.117 / +189.8% / 2022 压力 +12.08% / 2023 +33.04% / 4交易所全正 GC +19.1% AU +7.4%）· 零 Donchian，相对 ATR ≤ 35% 平静分位发射台 × Qstick(10)。",
    },
    "AuLab_SupertrendIar_XAU_1h.mq5": {
        "strategy_id": "builtin_supertrend_iar_trend",
        "title": "Supertrend(10,3) IAR 趋势 (7/7正年 · 零Donchian+零吊灯)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202638,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 双零架构原生波动带策略（6.5Y 夏普 1.075 / 7/7正年 / 全5周期全正 2023 +42.5% / OTC +5.93% 13笔 / 相关 0.40）· HL2 锚定 Supertrend(10,3) 状态翻转 + SMA(48) + IAR 定仓。",
    },
    "AuLab_BopVr4Commitment_XAU_1h.mq5": {
        "strategy_id": "builtin_bop_vr4_commitment",
        "title": "Livshin BOP × VR(4) 动能 (PF 2.20 · 2022 +10.8% · 零Donchian)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202639,
        "recommended": True,
        "summary": "🚀 DUAL_PASS W86 组合阶梯首选新秀（6.5Y 夏普 1.192 / +114.4% / PF 2.20 / 高摩擦夏普 1.026 / 5/5周期全正 2022 +10.84% / 相关 0.44）· 10期 Livshin BOP > 0.30 × 方差比 VR(4) > 1.10。",
    },
    "AuLab_EhlersRviVigor_XAU_1h.mq5": {
        "strategy_id": "builtin_ehlers_rvi_vigor",
        "title": "Ehlers RVI 相对活力趋势 (5/5压力全正 · 4所全赚 · AU +11.3%)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202640,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 数字滤波全天候策略（6.5Y 夏普 1.044 / +139.4% / PF 1.61 / 5/5 周期高摩擦全正 / 4交易所全正 SHFE AU +11.3% 夏普 2.98）· 零 Donchian，FIR 平滑 Ehlers RVI(10) > 0.25 领先信号线。",
    },
    "AuLab_First2hIbClvSt_XAU_1h.mq5": {
        "strategy_id": "builtin_first2h_ib_clv_st",
        "title": "首2小时开盘区间×CLV线性信念 SuperTrend (Wave-3 总冠军 · 1.438 加压)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202641,
        "recommended": True,
        "summary": "🏆 DUAL_PASS 零吊灯 1h 历史新高（加压夏普 1.438 / MDD 9.15% / 7/7年全正 / OTC 加压 2.124 / 30bp 极端摩擦存活）· 首2h开盘区间突破 × CLV(6) 线性 [0.5, 1.0] 信念仓位 + 宽 SuperTrend(14, 4.5)。",
    },
    "AuLab_ContangoTrDriftChand_XAU_1h.mq5": {
        "strategy_id": "builtin_contango_tr_drift_chand",
        "title": "ATR波动率升水×TR漂移 吊灯趋势 (W108 · 7/7年全正 · 4所3x全赚)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202642,
        "recommended": True,
        "summary": "🏆 DUAL_PASS 波动率期限结构主力（加压夏普 1.172 / +113.2% / 7/7年全正 / 5/5区间全正 / 3x成本 GC +40.6%、AU +1.0%）· 仅在 ATR(5)/ATR(20) < 0.85 升水压缩期结合 TR Drift(10) >= 0.35 触发。",
    },
    "AuLab_ContangoTrDriftSt_XAU_1h.mq5": {
        "strategy_id": "builtin_contango_tr_drift_st",
        "title": "ATR波动率升水×TR漂移 SuperTrend (W113 · 零吊灯 · OTC 3.35)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202643,
        "recommended": True,
        "summary": "🚀 DUAL_PASS 零吊灯波动率升水策略（Duka 加压 0.862 / 实盘 OTC 加压 3.35 PF 6.87 / 3x成本 GC +48.6%、AU +1.33%）· 升水压缩 + TR Drift(10) 搭配 SuperTrend(10, 3.0)。",
    },
    "AuLab_CalmL1MedianSt_XAU_1h.mq5": {
        "strategy_id": "builtin_calm_l1_median_st",
        "title": "冷静波动 L1中位数交叉 SuperTrend (W159 · 极低相关 0.353 · GC +49.9%)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202644,
        "recommended": True,
        "summary": "⭐ DUAL_PASS 零吊灯顺序统计量正交主力（全62内置 max |r| 仅 0.353 / 与 W133 仅 +0.107 / GC +49.9% 夏普 2.81 / 推高 Apex-Med 至 1.583）· 冷静波动门控 × L1 Median(12/48) + 宽 SuperTrend。",
    },
    "AuLab_Mtf6hCalmQstickSt_XAU_1h.mq5": {
        "strategy_id": "builtin_mtf_6h_calm_qstick_st",
        "title": "6H 冷静波动×Qstick SuperTrend (W155 · 1h零延迟托管 · 7/7年全正)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202645,
        "recommended": True,
        "summary": "🏆 DUAL_PASS 零吊灯 +0h 6H 跨周期主力（100% +0h 同柱成交 / 加压夏普 1.141 / +147.2% / 7/7年全正 / 5/5区间全正 / 将 H1-P2-Clean 抬升至 H1-P2-Plus 1.561）· 挂在 H1 图表自动封柱 6H。",
    },
    "AuLab_Mtf6hStochLockSt_XAU_1h.mq5": {
        "strategy_id": "builtin_mtf_6h_stoch_lock_st",
        "title": "6H 嵌入式Stoch趋势锁 SuperTrend (W162 · 1h托管 · 双样本提夏普降回撤)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202646,
        "recommended": True,
        "summary": "🏆 DUAL_PASS 零吊灯 +0h 6H 趋势锁主力（加压夏普 1.058 / 5/5区间全正 / GC +50.3% / 在历史与冻结 OTC 双样本 × Plain/Deadband 双规则全线抬升 H1-P2-Clean 并降回撤）。",
    },
    "AuLab_Mtf8hEhlersRviSar_XAU_1h.mq5": {
        "strategy_id": "builtin_mtf_8h_ehlers_rvi_sar",
        "title": "8H Ehlers RVI 慢速抛物线SAR (W155 · 1h托管 · OTC 2.82 · GC +53.6%)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202647,
        "recommended": True,
        "summary": "🏆 DUAL_PASS 零吊灯 +0h 8H 全市场主力（100% +0h 成交 r=1.000 / 7/7年全正 / 2022 +18.3% / OTC 加压 2.82 PF 9.67 / 3x 成本 GC +50.2%、AU +3.6%）· 挂 H1 自动封柱 8H。",
    },
    "AuLab_Mtf8hContangoQstickSt_XAU_1h.mq5": {
        "strategy_id": "builtin_mtf_8h_contango_qstick_st",
        "title": "8H 波动率升水×Qstick SuperTrend (W155 · 组合LOO头号功勋 · 1.280 加压)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202648,
        "recommended": True,
        "summary": "🏆 +0h 8H 宏观核心支柱（99.1% +0h 成交 / 加压夏普 1.280 / MDD 10.9% / 样本外 2.129 / W144 组合留一法 #1 功勋 +0.085 P2 / GC +26.5%、AU +6.15%）· H1-P2-Plus/Apex 核心腿。",
    },
    "AuLab_Mtf12hDualClvWicksar_XAU_1h.mq5": {
        "strategy_id": "builtin_mtf_12h_dual_clv_wicksar",
        "title": "12H 双周期CLV 影线抛物线SAR (W167 · 1h托管 · MDD 9.99% · 12/12宽度正)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202649,
        "recommended": True,
        "summary": "🏆 DUAL_PASS 零吊灯 +0h 12H 半日盘主力（加压夏普 0.933 / MDD 仅 9.99% / 7/7年全正 / 2022 +11.45% / 12/12 宽度全正 / GC +27.3%、AU +0.71% / 双样本双规则抬升 H1-P2-Clean）。",
    },
    "AuLab_Mtf1dWickSar_XAU_1h.mq5": {
        "strategy_id": "builtin_mtf_1d_wick_sar",
        "title": "日线 SMA20×CLV 影线抛物线SAR (W155 · 1h托管 · MDD 3.39% 稳压锚)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202650,
        "recommended": True,
        "summary": "🏆 +0h 1d 日线宏观稳压锚（98.4% +0h 成交 / 加压夏普 0.852 / 全历史 MDD 仅 3.39% / 7/7年全正 / max |r|=0.370 / W144 留一法独占 -1.30pp 回撤压降）· H1-P2-Plus/Apex 核心压舱石。",
    },
    "AuLab_Mtf1dDualClvWicksar_XAU_1h.mq5": {
        "strategy_id": "builtin_mtf_1d_dual_clv_wicksar",
        "title": "日线双周期CLV 影线抛物线SAR (W155 · 1h托管 · 四市场3x全赚)",
        "category": "Wave-3 跨周期核心",
        "timeframe": "1h",
        "hedging_magic": 202651,
        "recommended": True,
        "summary": "🏆 +0h 1d 四市场全胜日线主力（97.6% +0h 成交 / 加压夏普 0.807 / MDD 9.22% / 4交易所 3x 全赚：OTC +2.05% PF 2.28、GC +34.4%、AU +6.0%）· H1-P2-Plus/Apex 宏观核心腿。",
    },
    "AuLab_NettingMaster3in1_XAU_1h.mq5": {
        "strategy_id": "builtin_bop_vr4_commitment",
        "title": "净持仓 3合1 主控EA (BOP×VR4 + 升水TR + 欧美时段 · 固定手数版)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202652,
        "recommended": True,
        "summary": "🛡️ 专为净持仓(Netting)+固定0.04手小额测试打造：单图并行3条低相关虚拟腿并净额抵消调仓（6/7年正收益，Max 0.08手6.5Y +$19,898），内置非农/周一开盘与可选本机 AuLab HTTP 红灯禁开新仓守卫 + 暗色总控 HUD。",
    },
    "AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5": {
        "strategy_id": "builtin_first2h_ib_clv_st",
        "title": "3合1动态 Netting 主控EA (净持仓专用 · 首2hIB + 8H升水 + 1h升水TR)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202653,
        "recommended": True,
        "summary": "🏆 净持仓(Netting)账户专用零依赖旗舰（7/7 全正年份 · $10k 加压 2+3bp：Sh 1.51 / MDD 18.5% / +493.7%，OTC Sh 2.06）：单图并行三腿并净额抵消调仓，内置 0.04 步长动态 IAR、离线非农/周一守卫与 8 ATR/$1200 灾害硬止损。",
    },
    "AuLab_HedgingPro3in1_Dynamic_XAU_1h.mq5": {
        "strategy_id": "builtin_first2h_ib_clv_st",
        "title": "实盘 A 组 · 3合1动态锁仓主力EA (Hedging原生 · 绝不碰手工单)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202660,
        "recommended": True,
        "summary": "🏆 锁仓账户 #1 主力旗舰（7/7 全正 · $10k 加压 2+3bp：Sh 1.58 / +592% / MDD 19.1%，OTC Sh 2.12）：并行首2hIB×CLV (#202661) + +0h 8H升水Qstick (#202662) + 1h升水TR (#202663)，三腿独立 Magic 绝不碰手工单(Magic=0)，内置 0.04 步长动态 IAR、离线非农守卫与单腿灾害硬止损。",
    },
    "AuLab_HedgingBTeamS4_Dynamic_XAU_1h.mq5": {
        "strategy_id": "builtin_soldiers_elder_power",
        "title": "实盘 B 组 S4 · 3合1动态锁仓互补EA (SMC扫流动性 + 三兵Elder + 月度IB)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202670,
        "recommended": True,
        "summary": "🛡️ 锁仓账户 #2 零重叠互补主力（7/7 全正 · $10k 加压：Sh 1.04 / +325.5% / MDD 17.2%，OTC Sh 2.68 / +33.1%，与 A 组双账户合成 OTC 夏普达 2.67）：并行 SMC 扫流动性 (#202671) + 三兵 Elder 5L/3S (#202672) + 月度首周 IB (#202673)，绝不碰手工单(Magic=0)，内置动态 IAR 与单腿灾害硬止损。",
    },
    "AuLab_HedgingCTeam_Dynamic_XAU_1h.mq5": {
        "strategy_id": "builtin_contango_tr_drift_st",
        "title": "实盘 C 组 · 跨周期 3合1动态锁仓EA (1h升水ST + 1d Wick-SAR + 6H冷静Qstick)",
        "category": "实盘核心组合",
        "timeframe": "1h",
        "hedging_magic": 202680,
        "recommended": True,
        "summary": "🧭 锁仓账户 #3 跨周期零吊灯主力（54,740 组合锦标赛冠军 · $10k 0.04步长 10bp 加压：+265.6% / Sh 1.24 / MDD 18.4%，加入 A+B 后三账户合成夏普 1.392→1.434、MDD 16.37%→14.94%）：并行 1h升水TR(ST) (#202681) + 日线Wick-SAR (#202682) + 6H冷静Qstick (#202683)，内置 v2.11 成交核验、重启退出重放与保证金闸门。",
    },
}

_MAGIC_INPUT_RE = re.compile(
    r"(input\s+ulong\s+InpMagicNumber\s*=\s*)\d+(\s*;[^\n]*)"
)
_DESC_PROP_RE = re.compile(r'(#property\s+description\s+")([^"]*)(")')


def _resolve_ea_path(filename: str) -> Path:
    if (
        not filename
        or Path(filename).name != filename
        or not filename.endswith(".mq5")
    ):
        raise HTTPException(status_code=400, detail="Invalid EA filename")
    target = (_EA_MT5_DIR / filename).resolve()
    if target.parent != _EA_MT5_DIR or not target.is_file():
        raise HTTPException(status_code=404, detail="EA file not found")
    return target


def _render_ea_variant(path: Path, mode: str | None) -> tuple[str, str, int]:
    """Return (download_filename, source_text, effective_magic) for hedging/netting/raw."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    meta = _EA_METADATA.get(path.name, {})
    default_hedging_magic = int(meta.get("hedging_magic", 202699))

    if mode not in ("hedging", "netting"):
        m = _MAGIC_INPUT_RE.search(raw)
        cur_magic = int(re.search(r"\d+", m.group(0)).group(0)) if m else 0  # type: ignore[union-attr]
        return path.name, raw, cur_magic

    if mode == "hedging":
        if not _MAGIC_INPUT_RE.search(raw):
            raise HTTPException(
                status_code=400,
                detail=f"{path.name} 不支持锁仓版 MagicNumber 隔离，请下载净持仓版 (netting)。",
            )
        target_magic = default_hedging_magic
        tag = f"[锁仓版 Hedging · Magic={target_magic}] "
        out_name = f"{path.stem}_Hedging.mq5"
    else:
        target_magic = 0
        tag = "[净持仓版 Netting · 单EA全仓] "
        out_name = f"{path.stem}_Netting.mq5"

    rendered = _MAGIC_INPUT_RE.sub(rf"\g<1>{target_magic}\g<2>", raw, count=1)
    rendered = _DESC_PROP_RE.sub(rf"\g<1>{tag}\g<2>\g<3>", rendered, count=1)
    return out_name, rendered, target_magic


@router.get("/ea/files")
def list_mt5_ea_files() -> list[dict[str, Any]]:
    """List downloadable MT5 EA (.mq5) files shipped in ea/mt5/."""
    if not _EA_MT5_DIR.is_dir():
        return []
    return [
        {"filename": p.name, "size_bytes": p.stat().st_size}
        for p in sorted(_EA_MT5_DIR.glob("*.mq5"))
        if p.is_file()
    ]


@router.get("/ea/catalog")
def list_mt5_ea_catalog(request: Request) -> list[dict[str, Any]]:
    """Return enriched MT5 EA catalog merged with latest Arena benchmark rankings."""
    if not _EA_MT5_DIR.is_dir():
        return []

    arena_by_sid: dict[str, dict[str, Any]] = {}
    with _store(request).session() as db:
        latest_arena = (
            db.query(ArenaRunRow)
            .filter(ArenaRunRow.status == "succeeded")
            .order_by(ArenaRunRow.created_at.desc())
            .first()
        )
        if latest_arena and latest_arena.results_json:
            rows = json.loads(latest_arena.results_json)
            for idx, row in enumerate(rows, start=1):
                sid = row.get("strategy_id")
                if sid and sid not in arena_by_sid:
                    m = row.get("metrics") or {}
                    ret = float(m.get("total_return_pct") or 0.0)
                    mdd = float(m.get("max_drawdown_pct") or 0.0)
                    arena_by_sid[sid] = {
                        "arena_rank": idx,
                        "arena_total": len(rows),
                        "sharpe": m.get("sharpe_ratio"),
                        "total_return_pct": ret,
                        "max_drawdown_pct": mdd,
                        "ret_mdd": round(ret / mdd, 2) if mdd > 1e-9 else 0.0,
                        "profit_factor": m.get("profit_factor"),
                        "win_rate_pct": m.get("win_rate_pct"),
                        "total_trades": m.get("total_trades"),
                    }

    items: list[dict[str, Any]] = []
    for idx, p in enumerate(sorted(_EA_MT5_DIR.glob("*.mq5"))):
        if not p.is_file():
            continue
        text_src = p.read_text(encoding="utf-8", errors="replace")
        meta = _EA_METADATA.get(p.name, {})
        sid = meta.get("strategy_id", "")
        supports_hedging = bool(_MAGIC_INPUT_RE.search(text_src))
        has_dark_hud = ("UpsertHudBg" in text_src) or ("UpsertPanelBg" in text_src)
        hedging_magic = int(meta.get("hedging_magic", 202620 + idx))
        encoded = quote(p.name)
        perf = arena_by_sid.get(sid, {})
        items.append(
            {
                "filename": p.name,
                "strategy_id": sid,
                "title": meta.get("title", p.stem),
                "category": meta.get("category", "趋势跟踪"),
                "timeframe": meta.get("timeframe", "1h"),
                "recommended": bool(meta.get("recommended", False)),
                "summary": meta.get("summary", "AuLab MT5 Expert Advisor"),
                "size_bytes": p.stat().st_size,
                "supports_hedging": supports_hedging,
                "has_dark_hud": has_dark_hud,
                "hedging_magic": hedging_magic,
                "hedging_download_url": (
                    f"/api/ea/download/{encoded}?mode=hedging" if supports_hedging else ""
                ),
                "netting_download_url": f"/api/ea/download/{encoded}?mode=netting",
                "raw_download_url": f"/api/ea/download/{encoded}",
                "arena_rank": perf.get("arena_rank"),
                "arena_total": perf.get("arena_total"),
                "sharpe": perf.get("sharpe"),
                "total_return_pct": perf.get("total_return_pct"),
                "max_drawdown_pct": perf.get("max_drawdown_pct"),
                "ret_mdd": perf.get("ret_mdd"),
                "profit_factor": perf.get("profit_factor"),
                "win_rate_pct": perf.get("win_rate_pct"),
                "total_trades": perf.get("total_trades"),
            }
        )

    items.sort(
        key=lambda x: (
            0 if x["category"] == "实盘核心组合" else 1,
            0 if x["recommended"] else 1,
            x["arena_rank"] if x["arena_rank"] is not None else 999,
            x["title"],
        )
    )
    return items


@router.get("/ea/preview/{filename}")
def preview_mt5_ea_file(
    filename: str,
    mode: str | None = Query(default=None, pattern="^(hedging|netting)$"),
) -> dict[str, Any]:
    """Preview an EA source file with optional hedging/netting preset applied."""
    target = _resolve_ea_path(filename)
    out_name, rendered, magic = _render_ea_variant(target, mode)
    return {
        "filename": out_name,
        "mode": mode or "raw",
        "magic": magic,
        "source": rendered,
    }


@router.get("/ea/download/{filename}")
def download_mt5_ea_file(
    filename: str,
    mode: str | None = Query(default=None, pattern="^(hedging|netting)$"),
) -> Response:
    """Download a `.mq5` EA file, optionally pre-configured for `hedging` or `netting`."""
    target = _resolve_ea_path(filename)
    if mode is None:
        return FileResponse(
            path=target,
            media_type="application/octet-stream",
            filename=target.name,
        )

    out_name, rendered, _ = _render_ea_variant(target, mode)
    # UTF-8 BOM ensures MetaEditor displays Chinese comments cleanly on Windows
    payload = ("\ufeff" + rendered).encode("utf-8")
    encoded_name = quote(out_name)
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename=\"{encoded_name}\"; filename*=UTF-8''{encoded_name}"
        },
    )


# --- Portfolio Correlation & Equity Combiner ----------------------------------


@router.post("/portfolio/analyze", response_model=PortfolioAnalysisResponse)
def analyze_saved_portfolio(
    payload: PortfolioAnalyzeRequest,
    request: Request,
) -> PortfolioAnalysisResponse:
    """Compute daily-return correlation matrix and combined equity curve from saved runs."""
    store = _store(request)
    legs: list[PortfolioLegInput] = []
    with store.session() as db:
        for idx, item in enumerate(payload.items):
            row = db.get(BacktestRunRow, item.run_id, options=[load_only(
                BacktestRunRow.status, BacktestRunRow.strategy_id, BacktestRunRow.strategy_name,
                BacktestRunRow.timeframe, BacktestRunRow.instrument, BacktestRunRow.result_json,
            )])
            if not row:
                raise HTTPException(status_code=404, detail=f"Backtest run not found: {item.run_id}")
            if row.status != "succeeded" or not row.result_json:
                raise HTTPException(
                    status_code=400,
                    detail=f"Backtest run '{row.strategy_name}' ({item.run_id}) has not succeeded",
                )
            parsed = json.loads(row.result_json)
            metrics = parsed.get("metrics") or {}
            raw_curve = parsed.get("equity_curve") or []
            eq_points = [EquityPoint(**pt) for pt in raw_curve]
            currency = metrics.get("currency") or INSTRUMENT_PRESETS[row.instrument].currency
            label = (item.label or "").strip() or f"{row.strategy_name} ({row.timeframe}) #{idx + 1}"
            legs.append(
                PortfolioLegInput(
                    label=label,
                    strategy_id=row.strategy_id,
                    strategy_name=row.strategy_name,
                    timeframe=row.timeframe,
                    currency=currency,
                    weight=item.weight,
                    equity_curve=eq_points,
                    total_trades=int(metrics.get("total_trades", 0) or 0),
                )
            )

    try:
        return analyze_portfolio_legs(
            legs,
            base_capital=payload.base_capital,
            allocation_mode=payload.allocation_mode,
            erc_lookback_days=payload.erc_lookback_days,
            deadband_pct=payload.deadband_pct,
            rebalance_turnover_bps=payload.rebalance_turnover_bps,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/portfolio/simulate", response_model=PortfolioAnalysisResponse)
async def simulate_portfolio(
    payload: PortfolioSimulateRequest,
    request: Request,
) -> dict[str, Any]:
    """Run multiple strategy legs in parallel on shared data and combine their equity curves."""
    store = _store(request)
    settings = _settings(request)

    with store.session() as db:
        ds_row = db.get(DataSourceConfigRow, payload.datasource_id)
        if not ds_row:
            raise HTTPException(status_code=404, detail="Datasource not found")
        ds_mapping = _row_to_mapping(ds_row)

    legs_payload: list[dict[str, Any]] = []
    for idx, leg in enumerate(payload.legs):
        summary, _ = _resolve_strategy_and_ds(
            leg.strategy_id, payload.datasource_id, leg.timeframe, store,
            instrument=payload.instrument, params=leg.params,
        )
        defaults = {spec.name: spec.default for spec in summary.params}
        eff_params = {**defaults, **leg.params}
        label = (leg.label or "").strip() or f"{summary.name} ({leg.timeframe}) #{idx + 1}"
        legs_payload.append(
            {
                "label": label,
                "strategy_id": summary.id,
                "strategy_name": summary.name,
                "code": summary.code,
                "timeframe": leg.timeframe,
                "params": eff_params,
                "weight": leg.weight,
            }
        )

    cost = payload.cost_override or INSTRUMENT_PRESETS[payload.instrument].default_cost
    job_payload = {
        "mode": "portfolio_simulate",
        "default_pg_dsn": settings.market_pg_dsn,
        "datasource": ds_mapping.model_dump(mode="json"),
        "cost": cost.model_dump(mode="json"),
        "instrument": payload.instrument,
        "contract_mode": payload.contract_mode,
        "contract": payload.contract,
        "roll_adjust": payload.roll_adjust,
        "start_time": payload.start_time.isoformat(),
        "end_time": payload.end_time.isoformat(),
        "warmup_bars": payload.warmup_bars,
        "close_on_end": payload.close_on_end,
        "base_capital": payload.base_capital,
        "allocation_mode": payload.allocation_mode,
        "erc_lookback_days": payload.erc_lookback_days,
        "deadband_pct": payload.deadband_pct,
        "rebalance_turnover_bps": payload.rebalance_turnover_bps,
        "legs": legs_payload,
    }

    try:
        output = await run_job_in_subprocess(
            f"pf_{uuid4().hex[:10]}", job_payload, max(settings.backtest_timeout_sec, 240)
        )
    except Exception as exc:
        detail = _mask_worker_error(exc, job_payload)
        raise HTTPException(status_code=400, detail=f"Portfolio simulation failed: {detail}") from exc

    return output["portfolio"]


# --- Monitor Homepage (4x4 S/A Strategy Matrix & Market Synthesis) ----------


def _collect_monitor_board(
    request: Request,
    datasource_id: str | None = None,
    contract: str | None = None,
    min_tier: str = "A",
    max_items: int | None = None,
    include_ids: list[str] | None = None,
    lookback_days: int = 25,
    force_refresh: bool = False,
) -> MonitorBoardResponse:
    store = _store(request)
    settings = _settings(request)

    with store.session() as db:
        ds_row: DataSourceConfigRow | None = None
        if datasource_id:
            ds_row = db.get(DataSourceConfigRow, datasource_id)
        else:
            all_ds = db.query(DataSourceConfigRow).all()
            xau_ds = [d for d in all_ds if d.instrument == "XAU"]
            ds_row = (
                next((d for d in xau_ds if d.source_timeframe == "1m"), None)
                or (xau_ds[0] if xau_ds else (all_ds[0] if all_ds else None))
            )
        if not ds_row:
            raise HTTPException(status_code=404, detail="No market datasource configured")
        ds_mapping = _row_to_mapping(ds_row)

        arena_row = (
            db.query(ArenaRunRow)
            .filter(ArenaRunRow.status == "succeeded")
            .order_by(ArenaRunRow.created_at.desc())
            .first()
        )
        arena_id: str | None = None
        entries: list[LeaderboardEntry] = []
        if arena_row and arena_row.results_json:
            arena_id = arena_row.id
            raw_arena = json.loads(arena_row.results_json)
            raw_list = raw_arena.get("entries", raw_arena) if isinstance(raw_arena, dict) else raw_arena
            for item in raw_list:
                try:
                    entries.append(LeaderboardEntry.model_validate(item, context=_STORED_COST_CONTEXT))
                except Exception:
                    continue

        custom_code_by_id = {
            d.id: d.code for d in db.query(StrategyDraftRow).all()
        }

    if not entries:
        entries = get_leaderboard(request=request, instrument=None, source_type=None, min_trades=0)

    eff_contract = (contract or "").strip() or (
        "XAUUSD.OTC" if ds_mapping.instrument == "XAU" else ""
    )
    now = datetime.now(UTC)
    start_time = now - timedelta(days=max(5, lookback_days))

    try:
        raw_df = load_bars_df(
            ds_mapping,
            settings.market_pg_dsn,
            start_time=start_time,
            end_time=now + timedelta(minutes=5),
            contract=eff_contract or None,
        )
    except Exception as exc:
        detail = _mask_dsn_error(str(exc), ds_mapping.dsn, settings.market_pg_dsn)
        raise HTTPException(status_code=400, detail=f"Failed to load live bars: {detail}") from exc

    if raw_df.empty:
        raise HTTPException(
            status_code=404,
            detail=f"数据源 {ds_mapping.id} ({eff_contract or '默认合约'}) 最近 {lookback_days} 天暂无行情数据",
        )

    existing_eas = {p.name for p in _EA_MT5_DIR.glob("*.mq5")} if _EA_MT5_DIR.is_dir() else set()
    ea_sids = {
        str(meta["strategy_id"])
        for fname, meta in _EA_METADATA.items()
        if fname in existing_eas and meta.get("strategy_id")
    }

    try:
        return build_monitor_board(
            raw_df=raw_df,
            datasource_id=ds_mapping.id,
            instrument=ds_mapping.instrument,
            contract=eff_contract or str(raw_df["contract"].iloc[-1]),
            source_timeframe=ds_mapping.source_timeframe,
            leaderboard_entries=entries,
            arena_id=arena_id,
            min_tier=min_tier,
            max_items=max_items,
            include_ids=include_ids,
            custom_code_by_id=custom_code_by_id,
            ea_strategy_ids=ea_sids,
            force_refresh=force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/live/monitor-board", response_model=MonitorBoardResponse)
def get_live_monitor_board(
    request: Request,
    datasource_id: str | None = Query(default=None),
    contract: str | None = Query(default=None),
    min_tier: str = Query(default="A", pattern="^(S|A|B)$"),
    max_items: int | None = Query(default=None, ge=1, le=100),
    include_ids: str | None = Query(default=None),
    lookback_days: int = Query(default=25, ge=5, le=90),
    force_refresh: bool = Query(default=False),
) -> MonitorBoardResponse:
    """Batch-evaluate all qualifying S/A/B strategies + pinned extras for the Monitor Homepage."""
    parsed_includes = (
        [s.strip() for s in include_ids.split(",") if s.strip()] if include_ids else None
    )
    return _collect_monitor_board(
        request=request,
        datasource_id=datasource_id,
        contract=contract,
        min_tier=min_tier,
        max_items=max_items,
        include_ids=parsed_includes,
        lookback_days=lookback_days,
        force_refresh=force_refresh,
    )


@router.post("/live/monitor-board/ai-review", response_model=MonitorAiReviewResponse)
def review_live_monitor_board_ai(
    request: Request,
    datasource_id: str | None = Query(default=None),
    contract: str | None = Query(default=None),
    min_tier: str = Query(default="A", pattern="^(S|A|B)$"),
    max_items: int | None = Query(default=None, ge=1, le=100),
    include_ids: str | None = Query(default=None),
) -> MonitorAiReviewResponse:
    """Optional on-demand StartLux-Decision macro synthesis of the monitor dashboard."""
    settings = _settings(request)
    if not settings.decision_enabled:
        raise HTTPException(
            status_code=503,
            detail="StartLux-Decision AI 复核未启用（请在 .env 中配置 AULAB_DECISION_ENABLED=true）",
        )
    parsed_includes = (
        [s.strip() for s in include_ids.split(",") if s.strip()] if include_ids else None
    )
    board = _collect_monitor_board(
        request=request,
        datasource_id=datasource_id,
        contract=contract,
        min_tier=min_tier,
        max_items=max_items,
        include_ids=parsed_includes,
        force_refresh=False,
    )
    try:
        return review_monitor_board(board, settings)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 宏观复核暂不可用: {exc}") from exc


@router.get("/macro-calendar", response_model=MacroCalendarResponse)
def get_macro_calendar(
    instrument: InstrumentCode = Query(default="XAU"),
    days_past: int = Query(default=7, ge=0, le=30),
    days_ahead: int = Query(default=45, ge=1, le=120),
) -> MacroCalendarResponse:
    """Return chronological gold macro events timeline with live sync status and guard windows."""
    now_utc = datetime.now(UTC)
    monday_open = is_monday_open_blackout(now_utc, instrument, blackout_minutes=60)
    return build_macro_calendar_timeline(
        now_utc=now_utc,
        instrument=instrument,
        days_past=days_past,
        days_ahead=days_ahead,
        monday_open_active=monday_open,
    )


@router.post("/macro-calendar/sync", response_model=MacroCalendarResponse)
def trigger_macro_calendar_sync(
    instrument: InstrumentCode = Query(default="XAU"),
    days_past: int = Query(default=7, ge=0, le=30),
    days_ahead: int = Query(default=45, ge=1, le=120),
) -> MacroCalendarResponse:
    """Manually trigger an immediate online refresh from ForexFactory USD calendar JSON."""
    sync_live_macro_calendar()
    now_utc = datetime.now(UTC)
    monday_open = is_monday_open_blackout(now_utc, instrument, blackout_minutes=60)
    return build_macro_calendar_timeline(
        now_utc=now_utc,
        instrument=instrument,
        days_past=days_past,
        days_ahead=days_ahead,
        monday_open_active=monday_open,
    )


@router.post("/journal/analyze", response_model=JournalAnalysisResponse)
def analyze_trade_journal(body: JournalAnalyzeRequest) -> JournalAnalysisResponse:
    """Parse an uploaded MT5 HTML/CSV account history report and return attribution diagnostics."""
    try:
        return analyze_mt5_statement(
            content_base64=body.content_base64,
            filename=body.filename,
            ea_metadata=_EA_METADATA,
            broker_utc_offset_hours=body.broker_utc_offset_hours,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/journal/sample", response_model=JournalAnalysisResponse)
def get_sample_trade_journal() -> JournalAnalysisResponse:
    """Return a realistic demo reconciliation report showing EA vs manual & NFP attribution."""
    return build_sample_journal_report(_EA_METADATA)
