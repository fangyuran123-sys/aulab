"""Isolated subprocess entrypoint and async process manager for Backtest and Sweep Runs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from aulab.data.continuous import build_continuous_series
from aulab.data.session import (
    TIMEFRAME_MINUTES,
    assign_trading_day,
    ensure_utc,
    resample_bars,
    validate_timeframe_order,
)
from aulab.db.market_pg import load_bars_df
from aulab.domain import DataSourceMapping, RolloverEvent, TradingCostModel
from aulab.engine.arena import run_arena_job
from aulab.engine.portfolio import run_portfolio_simulation_job
from aulab.engine.runner import load_strategy_class, run_backtest_from_df
from aulab.engine.sweep import run_multi_start_on_df, run_sweep_on_df

# Active subprocess handles and explicit cancel markers keyed by run_id.
_ACTIVE_PROCS: dict[str, asyncio.subprocess.Process] = {}
_CANCELLED_RUNS: set[str] = set()


def _signal_process_group(proc: asyncio.subprocess.Process, sig: signal.Signals) -> None:
    """Deliver a signal to the entire worker process group so pool grandchildren never orphan."""
    if proc.returncode is not None:
        return
    try:
        if hasattr(os, "killpg") and proc.pid:
            os.killpg(proc.pid, sig)
            return
    except ProcessLookupError:
        return
    except PermissionError:
        pass
    with contextlib.suppress(ProcessLookupError):
        if sig == signal.SIGKILL:
            proc.kill()
        else:
            proc.terminate()


def _load_prepared_bars(job: dict[str, Any]) -> tuple[pd.DataFrame, list[RolloverEvent], datetime]:
    mapping = DataSourceMapping(**job["datasource"])
    start_time = ensure_utc(datetime.fromisoformat(job["start_time"]))
    end_time = ensure_utc(datetime.fromisoformat(job["end_time"]))
    instrument = job["instrument"]
    contract_mode = job["contract_mode"]
    contract = job.get("contract")
    roll_adjust = job.get("roll_adjust", "backward_additive")
    timeframe = job["timeframe"]
    warmup_bars = int(job.get("warmup_bars", 0) or 0)
    validate_timeframe_order(mapping.source_timeframe, timeframe)

    fetch_start = start_time
    if warmup_bars > 0:
        bar_minutes = TIMEFRAME_MINUTES.get(timeframe, 15)
        fetch_start = start_time - timedelta(minutes=bar_minutes * warmup_bars * 3 + 5 * 1440)

    raw_df = load_bars_df(
        mapping=mapping,
        default_dsn=job["default_pg_dsn"],
        start_time=fetch_start,
        end_time=end_time,
        contract=contract if contract_mode == "single" else None,
    )
    if raw_df.empty:
        raise ValueError("No historical bars matched the selected datasource, contract, and date range")

    rollovers: list[RolloverEvent] = []
    if contract_mode == "continuous" and instrument in ("AU", "GC"):
        prepared_df, rollovers = build_continuous_series(raw_df, instrument, adjust_method=roll_adjust)
    else:
        prepared_df = raw_df.sort_values("timestamp").reset_index(drop=True)

    if timeframe != mapping.source_timeframe:
        prepared_df = resample_bars(prepared_df, instrument, timeframe)
    return prepared_df, rollovers, start_time


def execute_worker_job(
    job: dict[str, Any],
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Execute one backtest, parameter sweep, multi-start, or arena job inside the worker subprocess."""
    if job.get("mode") == "arena":
        return {"entries": run_arena_job(job, progress_cb=progress_cb)}
    if job.get("mode") == "portfolio_simulate":
        return run_portfolio_simulation_job(job)

    prepared_df, rollovers, eval_start_time = _load_prepared_bars(job)
    cost = TradingCostModel(**job["cost"])
    instrument = job["instrument"]
    timeframe = job["timeframe"]
    close_on_end = bool(job.get("close_on_end", False))
    warmup_bars = int(job.get("warmup_bars", 0) or 0)

    if job.get("mode") == "sweep":
        sweep_res = run_sweep_on_df(
            prepared_df=prepared_df,
            code=job["code"],
            instrument=instrument,
            timeframe=timeframe,
            cost=cost,
            combos=job["combos"],
            objective=job.get("objective", "sharpe_ratio"),
            min_trades=int(job.get("min_trades", 10)),
            oos_ratio=float(job.get("oos_ratio", 0.3)),
            top_oos_count=int(job.get("top_oos_count", 5)),
            close_on_end=close_on_end,
            multi_start_count=int(job.get("multi_start_count", 0)),
            warmup_bars=int(job.get("warmup_bars", 250)),
            walk_forward_folds=int(job.get("walk_forward_folds", 0)),
            eval_start_time=eval_start_time,
            progress_cb=progress_cb,
        )
        return {"sweep": sweep_res.model_dump(mode="json")}

    if job.get("mode") == "multi_start":
        ms_res = run_multi_start_on_df(
            prepared_df=prepared_df,
            code=job["code"],
            instrument=instrument,
            timeframe=timeframe,
            cost=cost,
            params=job.get("params", {}),
            start_count=int(job.get("start_count", 6)),
            warmup_bars=int(job.get("warmup_bars", 250)),
            close_on_end=close_on_end,
            eval_start_time=eval_start_time,
        )
        return {"multi_start": ms_res.model_dump(mode="json")}

    strategy_cls = load_strategy_class(job["code"])
    has_warmup_prefix = (
        warmup_bars > 0
        and (pd.to_datetime(prepared_df["timestamp"], utc=True) < pd.Timestamp(eval_start_time)).any()
    )
    trade_start = eval_start_time if has_warmup_prefix else None
    eval_trading_day = assign_trading_day(eval_start_time, instrument).isoformat()
    active_rollovers = (
        [r for r in rollovers if r.trading_day >= eval_trading_day]
        if has_warmup_prefix
        else rollovers
    )
    result, compact_bars, logs = run_backtest_from_df(
        bars_df=prepared_df,
        strategy_cls=strategy_cls,
        instrument=instrument,
        timeframe=timeframe,
        cost=cost,
        user_params=job.get("params", {}),
        rollovers=active_rollovers,
        close_on_end=close_on_end,
        trade_start_time=trade_start,
    )
    return {
        "result": result.model_dump(mode="json"),
        "bars": compact_bars,
        "logs": logs,
    }


async def run_job_in_subprocess(
    run_id: str,
    job_payload: dict[str, Any],
    timeout_sec: int,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Launch `python -m aulab.engine.worker` in an isolated subprocess with timeout & cancel."""
    if run_id in _CANCELLED_RUNS:
        _CANCELLED_RUNS.discard(run_id)
        raise asyncio.CancelledError("Task cancelled by user")

    with tempfile.TemporaryDirectory(prefix=f"aulab_run_{run_id}_") as tmp_dir:
        in_path = Path(tmp_dir) / "job.json"
        out_path = Path(tmp_dir) / "output.json"
        prog_path = Path(tmp_dir) / "progress.json"
        in_path.write_text(json.dumps(job_payload), encoding="utf-8")

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "aulab.engine.worker",
            str(in_path),
            str(out_path),
            str(prog_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        _ACTIVE_PROCS[run_id] = proc
        if run_id in _CANCELLED_RUNS:
            _signal_process_group(proc, signal.SIGTERM)

        async def _watch_progress() -> None:
            last_done = -1
            while proc.returncode is None:
                if on_progress and prog_path.exists():
                    try:
                        p = json.loads(prog_path.read_text(encoding="utf-8"))
                        done, total = int(p.get("done", 0)), int(p.get("total", 0))
                        if done != last_done:
                            last_done = done
                            on_progress(done, total)
                    except Exception:
                        pass
                await asyncio.sleep(0.4)

        watcher = asyncio.create_task(_watch_progress()) if on_progress else None
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except TimeoutError as exc:
            _signal_process_group(proc, signal.SIGKILL)
            await proc.wait()
            raise TimeoutError(f"Task timed out after {timeout_sec}s") from exc
        finally:
            if watcher is not None:
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher
            _ACTIVE_PROCS.pop(run_id, None)
            was_cancelled = run_id in _CANCELLED_RUNS
            _CANCELLED_RUNS.discard(run_id)

        if was_cancelled:
            raise asyncio.CancelledError("Task cancelled by user")
        if proc.returncode != 0:
            err_text = stderr.decode("utf-8", errors="replace").strip()
            if proc.returncode == -9 and not err_text:
                err_text = "Worker killed by SIGKILL (possible OOM or external signal)"
            raise RuntimeError(err_text or f"Worker exited with code {proc.returncode}")

        return json.loads(out_path.read_text(encoding="utf-8"))


async def cancel_run_subprocess(run_id: str) -> bool:
    """Terminate an active worker subprocess group if still running."""
    _CANCELLED_RUNS.add(run_id)
    proc = _ACTIVE_PROCS.get(run_id)
    if proc is None or proc.returncode is not None:
        return False
    _signal_process_group(proc, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except TimeoutError:
        _signal_process_group(proc, signal.SIGKILL)
        await proc.wait()
    return True


def _main() -> None:
    if len(sys.argv) not in (3, 4):
        print(
            "Usage: python -m aulab.engine.worker <job.json> <output.json> [progress.json]",
            file=sys.stderr,
        )
        sys.exit(2)
    in_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    prog_path = Path(sys.argv[3]) if len(sys.argv) == 4 else None

    def _write_progress(done: int, total: int) -> None:
        if prog_path is not None:
            prog_path.write_text(json.dumps({"done": done, "total": total}), encoding="utf-8")

    job = json.loads(in_path.read_text(encoding="utf-8"))
    payload = execute_worker_job(job, progress_cb=_write_progress if prog_path else None)
    payload["completed_at"] = datetime.now(UTC).isoformat()
    out_path.write_text(json.dumps(payload), encoding="utf-8")


if __name__ == "__main__":
    _main()
