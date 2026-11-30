"""REST and SSE API routes for instruments, datasources, strategies, and backtests."""

from __future__ import annotations

import asyncio
import inspect
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from aulab.config import Settings
from aulab.data.session import validate_timeframe_order
from aulab.db.market_pg import inspect_columns, inspect_tables, load_bars_df, preview_datasource
from aulab.db.state import (
    BacktestRunRow,
    DataSourceConfigRow,
    StateStore,
    StrategyDraftRow,
    SweepRunRow,
)
from aulab.domain import (
    INSTRUMENT_PRESETS,
    BacktestRequest,
    DataSourceMapping,
    LiveChartRequest,
    LiveChartResponse,
    MultiStartRequest,
    ParamSpec,
    StrategySummary,
    SweepRequest,
)
from aulab.engine.live_signal import build_live_chart_snapshot
from aulab.engine.runner import StrategyValidationError, extract_strategy_meta
from aulab.engine.sweep import expand_param_combinations
from aulab.engine.worker import cancel_run_subprocess, run_job_in_subprocess
from aulab.strategies.builtin import BUILTIN_STRATEGIES

router = APIRouter()


def _store(request: Request) -> StateStore:
    return request.app.state.store


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _row_to_mapping(row: DataSourceConfigRow) -> DataSourceMapping:
    return DataSourceMapping(
        id=row.id,
        name=row.name,
        instrument=row.instrument,  # type: ignore[arg-type]
        dsn=row.dsn,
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


def _draft_to_summary(row: StrategyDraftRow) -> StrategySummary:
    params: list[ParamSpec] = []
    category = "自定义"
    try:
        meta = extract_strategy_meta(row.code)
        params = [ParamSpec(**p) for p in meta["params"]]
        category = str(meta.get("category", "自定义"))
    except Exception:
        pass
    return StrategySummary(
        id=row.id,
        name=row.name,
        category=category,
        description=row.description,
        source_type="web",
        readonly=False,
        supported_instruments=json.loads(row.supported_instruments_json),
        default_timeframe=row.default_timeframe,
        params=params,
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
        return [_row_to_mapping(r) for r in rows]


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
        return _row_to_mapping(row)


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
        raise HTTPException(status_code=400, detail=f"PG inspection failed: {exc}") from exc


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
        raise HTTPException(status_code=400, detail=f"Datasource preview failed: {exc}") from exc


# --- Strategies (Built-in + Web-Edited) -------------------------------------


class StrategyUpsertBody(BaseModel):
    name: str
    description: str = ""
    supported_instruments: list[str] = ["AU", "GC", "XAU"]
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
        extract_strategy_meta(body.code)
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
        return _draft_to_summary(row)


@router.put("/strategies/{strategy_id}")
def update_strategy(strategy_id: str, body: StrategyUpsertBody, request: Request) -> StrategySummary:
    if strategy_id in BUILTIN_STRATEGIES:
        raise HTTPException(status_code=403, detail="Built-in strategies are read-only")
    try:
        extract_strategy_meta(body.code)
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
        return _draft_to_summary(row)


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


async def _execute_backtest_task(
    run_id: str,
    job_payload: dict[str, Any],
    store: StateStore,
    timeout_sec: int,
) -> None:
    with store.session() as db:
        row = db.get(BacktestRunRow, run_id)
        if not row or row.status == "cancelled":
            return
        row.status = "running"
        row.started_at = datetime.now(UTC)
        row.logs = "[system] Launching isolated Backtrader subprocess...\n"
        db.commit()

    try:
        output = await run_job_in_subprocess(run_id, job_payload, timeout_sec)
        with store.session() as db:
            row = db.get(BacktestRunRow, run_id)
            if not row:
                return
            if row.status == "cancelled":
                return
            row.status = "succeeded"
            row.result_json = json.dumps(output["result"])
            row.bars_json = json.dumps(output["bars"])
            row.logs = (row.logs or "") + "\n".join(output.get("logs", [])) + "\n[system] Backtest completed."
            row.finished_at = datetime.now(UTC)
            db.commit()
    except asyncio.CancelledError:
        with store.session() as db:
            row = db.get(BacktestRunRow, run_id)
            if row:
                row.status = "cancelled"
                row.logs = (row.logs or "") + "[system] Backtest cancelled.\n"
                row.finished_at = datetime.now(UTC)
                db.commit()
    except Exception as exc:
        with store.session() as db:
            row = db.get(BacktestRunRow, run_id)
            if row and row.status != "cancelled":
                row.status = "failed"
                row.error_message = str(exc)
                row.logs = (row.logs or "") + f"[error] {exc}\n"
                row.finished_at = datetime.now(UTC)
                db.commit()


@router.post("/backtests")
def submit_backtest(
    payload: BacktestRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> dict[str, str]:
    store = _store(request)
    settings = _settings(request)

    if payload.strategy_id in BUILTIN_STRATEGIES:
        summary = _builtin_to_summary(payload.strategy_id)
    else:
        with store.session() as db:
            draft = db.get(StrategyDraftRow, payload.strategy_id)
            if not draft:
                raise HTTPException(status_code=404, detail="Strategy not found")
            summary = _draft_to_summary(draft)

    try:
        extract_strategy_meta(summary.code)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Strategy validation failed: {exc}") from exc

    with store.session() as db:
        ds_row = db.get(DataSourceConfigRow, payload.datasource_id)
        if not ds_row:
            raise HTTPException(status_code=404, detail="Datasource not found")
        ds_mapping = _row_to_mapping(ds_row)

    try:
        validate_timeframe_order(ds_mapping.source_timeframe, payload.timeframe)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    cost = payload.cost_override or INSTRUMENT_PRESETS[payload.instrument].default_cost
    run_id = uuid4().hex

    with store.session() as db:
        run_row = BacktestRunRow(
            id=run_id,
            status="pending",
            strategy_id=summary.id,
            strategy_name=summary.name,
            strategy_source=summary.source_type,
            strategy_code_snapshot=summary.code,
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
        "params": payload.params,
        "close_on_end": payload.close_on_end,
        "warmup_bars": payload.warmup_bars,
    }
    background_tasks.add_task(
        _execute_backtest_task, run_id, job_payload, store, settings.backtest_timeout_sec
    )
    return {"run_id": run_id, "status": "pending"}


@router.get("/backtests")
def list_backtests(request: Request, limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
    with _store(request).session() as db:
        rows = (
            db.query(BacktestRunRow)
            .order_by(BacktestRunRow.created_at.desc())
            .limit(limit)
            .all()
        )
        items: list[dict[str, Any]] = []
        for r in rows:
            metrics = json.loads(r.result_json)["metrics"] if r.result_json else None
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


@router.get("/backtests/{run_id}")
def get_backtest_detail(run_id: str, request: Request) -> dict[str, Any]:
    with _store(request).session() as db:
        r = db.get(BacktestRunRow, run_id)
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
    with _store(request).session() as db:
        r = db.get(BacktestRunRow, run_id)
        if not r:
            raise HTTPException(status_code=404, detail="Backtest run not found")
        if not r.bars_json:
            return {"total": 0, "offset": offset, "bars": []}
        all_bars = json.loads(r.bars_json)
        return {
            "total": len(all_bars),
            "offset": offset,
            "bars": all_bars[offset : offset + limit],
        }


@router.post("/backtests/{run_id}/cancel")
async def cancel_backtest(run_id: str, request: Request) -> dict[str, Any]:
    killed = await cancel_run_subprocess(run_id)
    with _store(request).session() as db:
        r = db.get(BacktestRunRow, run_id)
        if not r:
            raise HTTPException(status_code=404, detail="Backtest run not found")
        if r.status in ("pending", "running"):
            r.status = "cancelled"
            r.logs = (r.logs or "") + "[system] Cancellation requested.\n"
            r.finished_at = datetime.now(UTC)
            db.commit()
        return {"id": r.id, "status": r.status, "terminated_process": killed}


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
                r = db.get(BacktestRunRow, run_id)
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
        r = db.get(BacktestRunRow, run_id)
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
            f"{run_id}_ms", job_payload, max(settings.backtest_timeout_sec, 180)
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Multi-Start failed: {exc}") from exc

    multi_start = output["multi_start"]
    with store.session() as db:
        r = db.get(BacktestRunRow, run_id)
        if r and r.result_json:
            parsed = json.loads(r.result_json)
            parsed["multi_start"] = multi_start
            r.result_json = json.dumps(parsed)
            db.commit()
    return multi_start


# --- Parameter Sweeps (Grid / Random + IS/OOS) ------------------------------


def _resolve_strategy_and_ds(
    strategy_id: str,
    datasource_id: str,
    timeframe: str,
    store: StateStore,
) -> tuple[StrategySummary, DataSourceMapping]:
    if strategy_id in BUILTIN_STRATEGIES:
        summary = _builtin_to_summary(strategy_id)
    else:
        with store.session() as db:
            draft = db.get(StrategyDraftRow, strategy_id)
            if not draft:
                raise HTTPException(status_code=404, detail="Strategy not found")
            summary = _draft_to_summary(draft)

    try:
        extract_strategy_meta(summary.code)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Strategy validation failed: {exc}") from exc

    with store.session() as db:
        ds_row = db.get(DataSourceConfigRow, datasource_id)
        if not ds_row:
            raise HTTPException(status_code=404, detail="Datasource not found")
        ds_mapping = _row_to_mapping(ds_row)

    try:
        validate_timeframe_order(ds_mapping.source_timeframe, timeframe)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return summary, ds_mapping


async def _execute_sweep_task(
    sweep_id: str,
    job_payload: dict[str, Any],
    store: StateStore,
    timeout_sec: int,
) -> None:
    with store.session() as db:
        row = db.get(SweepRunRow, sweep_id)
        if not row or row.status == "cancelled":
            return
        row.status = "running"
        db.commit()

    def _on_progress(done: int, total: int) -> None:
        with store.session() as db:
            row = db.get(SweepRunRow, sweep_id)
            if row:
                row.progress_done = done
                row.progress_total = total
                db.commit()

    try:
        output = await run_job_in_subprocess(
            sweep_id, job_payload, max(timeout_sec, 300), on_progress=_on_progress
        )
        with store.session() as db:
            row = db.get(SweepRunRow, sweep_id)
            if not row or row.status == "cancelled":
                return
            row.status = "succeeded"
            row.progress_done = row.progress_total
            row.results_json = json.dumps(output["sweep"])
            row.finished_at = datetime.now(UTC)
            db.commit()
    except asyncio.CancelledError:
        with store.session() as db:
            row = db.get(SweepRunRow, sweep_id)
            if row:
                row.status = "cancelled"
                row.finished_at = datetime.now(UTC)
                db.commit()
    except Exception as exc:
        with store.session() as db:
            row = db.get(SweepRunRow, sweep_id)
            if row and row.status != "cancelled":
                row.status = "failed"
                row.error_message = str(exc)
                row.finished_at = datetime.now(UTC)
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
        payload.strategy_id, payload.datasource_id, payload.timeframe, store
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
        _execute_sweep_task, sweep_id, job_payload, store, settings.backtest_timeout_sec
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
    killed = await cancel_run_subprocess(sweep_id)
    with _store(request).session() as db:
        r = db.get(SweepRunRow, sweep_id)
        if not r:
            raise HTTPException(status_code=404, detail="Sweep run not found")
        if r.status in ("pending", "running"):
            r.status = "cancelled"
            r.finished_at = datetime.now(UTC)
            db.commit()
        return {"id": r.id, "status": r.status, "terminated_process": killed}


# --- Live Chart & Manual Signal Assistant -----------------------------------


@router.post("/live-chart", response_model=LiveChartResponse)
async def get_live_chart(payload: LiveChartRequest, request: Request) -> LiveChartResponse:
    """Return latest OHLCV bars, strategy overlay lines, and closed-bar manual signals."""
    store = _store(request)
    settings = _settings(request)
    summary, ds_mapping = _resolve_strategy_and_ds(
        payload.strategy_id, payload.datasource_id, payload.timeframe, store
    )
    now_utc = datetime.now(UTC)
    # Extra days ensure EMA(200) and multi-week channels are fully warmed up.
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

    def _compute() -> LiveChartResponse:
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
        )

    try:
        return await asyncio.to_thread(_compute)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Live chart computation failed: {exc}") from exc
