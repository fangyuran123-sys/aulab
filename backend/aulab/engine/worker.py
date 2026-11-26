"""Isolated subprocess entrypoint and async process manager for Backtest Runs."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aulab.data.continuous import build_continuous_series
from aulab.data.session import ensure_utc, resample_bars, validate_timeframe_order
from aulab.db.market_pg import load_bars_df
from aulab.domain import DataSourceMapping, RolloverEvent, TradingCostModel
from aulab.engine.runner import load_strategy_class, run_backtest_from_df

# Active subprocess handles keyed by run_id so API callers can cancel running jobs.
_ACTIVE_PROCS: dict[str, asyncio.subprocess.Process] = {}


def execute_worker_job(job: dict[str, Any]) -> dict[str, Any]:
    """Execute one backtest job inside the worker subprocess and return serializable payload."""
    mapping = DataSourceMapping(**job["datasource"])
    cost = TradingCostModel(**job["cost"])
    start_time = ensure_utc(datetime.fromisoformat(job["start_time"]))
    end_time = ensure_utc(datetime.fromisoformat(job["end_time"]))
    instrument = job["instrument"]
    contract_mode = job["contract_mode"]
    contract = job.get("contract")
    roll_adjust = job.get("roll_adjust", "backward_additive")
    timeframe = job["timeframe"]
    validate_timeframe_order(mapping.source_timeframe, timeframe)

    raw_df = load_bars_df(
        mapping=mapping,
        default_dsn=job["default_pg_dsn"],
        start_time=start_time,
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

    strategy_cls = load_strategy_class(job["code"])
    result, compact_bars, logs = run_backtest_from_df(
        bars_df=prepared_df,
        strategy_cls=strategy_cls,
        instrument=instrument,
        timeframe=timeframe,
        cost=cost,
        user_params=job.get("params", {}),
        rollovers=rollovers,
        close_on_end=bool(job.get("close_on_end", False)),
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
) -> dict[str, Any]:
    """Launch `python -m aulab.engine.worker` in an isolated subprocess with timeout & cancel."""
    with tempfile.TemporaryDirectory(prefix=f"aulab_run_{run_id}_") as tmp_dir:
        in_path = Path(tmp_dir) / "job.json"
        out_path = Path(tmp_dir) / "output.json"
        in_path.write_text(json.dumps(job_payload), encoding="utf-8")

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "aulab.engine.worker",
            str(in_path),
            str(out_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _ACTIVE_PROCS[run_id] = proc
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise TimeoutError(f"Backtest timed out after {timeout_sec}s") from exc
        finally:
            _ACTIVE_PROCS.pop(run_id, None)

        if proc.returncode == -9 or proc.returncode == -15:
            raise asyncio.CancelledError("Backtest cancelled by user")
        if proc.returncode != 0:
            err_text = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(err_text or f"Worker exited with code {proc.returncode}")

        return json.loads(out_path.read_text(encoding="utf-8"))


async def cancel_run_subprocess(run_id: str) -> bool:
    """Terminate an active worker subprocess if still running."""
    proc = _ACTIVE_PROCS.get(run_id)
    if proc is None or proc.returncode is not None:
        return False
    proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except TimeoutError:
        proc.kill()
        await proc.wait()
    return True


def _main() -> None:
    if len(sys.argv) != 3:
        print("Usage: python -m aulab.engine.worker <job.json> <output.json>", file=sys.stderr)
        sys.exit(2)
    in_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    job = json.loads(in_path.read_text(encoding="utf-8"))
    payload = execute_worker_job(job)
    payload["completed_at"] = datetime.now(UTC).isoformat()
    out_path.write_text(json.dumps(payload), encoding="utf-8")


if __name__ == "__main__":
    _main()
