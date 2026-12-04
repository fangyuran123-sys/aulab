"""Parameter Sweep expansion, IS/OOS splitting, and parallel evaluation engine."""

from __future__ import annotations

import itertools
import multiprocessing
import os
import random
import statistics
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from typing import Any

import pandas as pd

from aulab.data.session import assign_trading_day
from aulab.domain import (
    InstrumentCode,
    MultiStartReport,
    MultiStartRunPoint,
    ParamAxisSpec,
    ParamSpec,
    PerformanceMetrics,
    SweepMethod,
    SweepObjective,
    SweepResult,
    SweepTrialResult,
    TradingCostModel,
    WalkForwardFoldResult,
    WalkForwardSummary,
)
from aulab.engine.runner import load_strategy_class, run_backtest_from_df

HARD_MAX_TRIALS = 500


def _cast_param_value(raw: Any, spec: ParamSpec) -> int | float | bool | str:
    if spec.type == "int":
        return int(round(float(raw)))
    if spec.type == "float":
        return round(float(raw), 8)
    if spec.type == "bool":
        if isinstance(raw, str):
            return raw.strip().lower() not in ("", "0", "false", "no", "off")
        return bool(raw)
    return str(raw)


def _expand_range(start: float, stop: float, step: float, spec: ParamSpec) -> list[Any]:
    if step <= 0:
        raise ValueError(f"Parameter '{spec.name}' step must be > 0")
    if stop < start:
        raise ValueError(f"Parameter '{spec.name}' stop ({stop}) must be >= start ({start})")
    d_cur = Decimal(str(start))
    d_stop = Decimal(str(stop))
    d_step = Decimal(str(step))
    vals: list[Any] = []
    # Include stop when aligned within floating tolerance; cap per-axis safety at 200 steps.
    while d_cur <= d_stop + Decimal("1e-9") and len(vals) < 200:
        casted = _cast_param_value(float(d_cur), spec)
        if not vals or vals[-1] != casted:
            vals.append(casted)
        d_cur += d_step
    return vals


def expand_param_combinations(
    param_specs: list[ParamSpec],
    axes: list[ParamAxisSpec],
    method: SweepMethod = "grid",
    max_trials: int = 150,
) -> list[dict[str, Any]]:
    """Expand ParamAxisSpecs into concrete parameter dicts validated at the boundary."""
    limit = min(max_trials, HARD_MAX_TRIALS)
    spec_map = {s.name: s for s in param_specs}
    axis_map = {a.name: a for a in axes}

    dim_lists: list[tuple[str, list[Any]]] = []
    for name, spec in spec_map.items():
        axis = axis_map.get(name)
        if axis is None or axis.mode == "fixed":
            val = spec.default if axis is None or axis.value is None else axis.value
            dim_lists.append((name, [_cast_param_value(val, spec)]))
        elif axis.mode == "values":
            raw_vals = axis.values or [spec.default]
            deduped = list(dict.fromkeys(_cast_param_value(v, spec) for v in raw_vals))
            dim_lists.append((name, deduped))
        elif axis.mode == "range":
            if axis.start is None or axis.stop is None or axis.step is None:
                raise ValueError(f"Parameter '{name}' range mode requires start, stop, and step")
            dim_lists.append((name, _expand_range(axis.start, axis.stop, axis.step, spec)))

    if not dim_lists:
        return [{}]

    total_space = 1
    for _, vals in dim_lists:
        total_space *= len(vals)

    if method == "grid":
        if total_space > limit:
            raise ValueError(
                f"Grid size ({total_space}) exceeds max_trials ({limit}); narrow ranges or switch to random sampling"
            )
        names = [n for n, _ in dim_lists]
        return [dict(zip(names, combo, strict=True)) for combo in itertools.product(*(v for _, v in dim_lists))]

    # Random sampling without replacement when space is moderate, or random draws when huge.
    rng = random.Random(42)
    names = [n for n, _ in dim_lists]
    if total_space <= 5000:
        all_combos = list(itertools.product(*(v for _, v in dim_lists)))
        sampled = rng.sample(all_combos, min(limit, len(all_combos)))
        return [dict(zip(names, combo, strict=True)) for combo in sampled]

    seen: set[tuple[Any, ...]] = set()
    picked: list[dict[str, Any]] = []
    attempts = 0
    while len(picked) < limit and attempts < limit * 20:
        attempts += 1
        combo = tuple(rng.choice(vals) for _, vals in dim_lists)
        if combo not in seen:
            seen.add(combo)
            picked.append(dict(zip(names, combo, strict=True)))
    return picked


def score_metrics(metrics: PerformanceMetrics, objective: SweepObjective) -> float:
    """Extract numeric ranking score for the chosen optimization objective."""
    val = getattr(metrics, objective)
    if val is None:
        return -1e9
    return float(val)


@lru_cache(maxsize=8)
def _cached_strategy_cls(code: str):
    return load_strategy_class(code)


def _run_trial_task(
    args: tuple[
        int,
        pd.DataFrame,
        str,
        InstrumentCode,
        str,
        TradingCostModel,
        dict[str, Any],
        bool,
        SweepObjective,
        int,
        datetime | None,
    ],
) -> SweepTrialResult:
    idx, df, code, instrument, timeframe, cost, params, close_on_end, objective, min_trades, trade_start_time = args
    cls = _cached_strategy_cls(code)
    result, _, _ = run_backtest_from_df(
        bars_df=df,
        strategy_cls=cls,
        instrument=instrument,
        timeframe=timeframe,
        cost=cost,
        user_params=params,
        close_on_end=close_on_end,
        trade_start_time=trade_start_time,
    )
    m = result.metrics
    return SweepTrialResult(
        trial_index=idx,
        params=params,
        is_metrics=m,
        oos_metrics=None,
        passed_min_trades=m.total_trades >= min_trades,
        score=round(score_metrics(m, objective), 6),
    )


# Process-local shared sweep context initialized once per worker so bars_df isn't pickled per trial.
_SWEEP_WORKER_CTX: dict[str, Any] = {}


def _init_sweep_worker(
    bars_df: pd.DataFrame,
    code: str,
    instrument: InstrumentCode,
    timeframe: str,
    cost: TradingCostModel,
    close_on_end: bool,
    objective: SweepObjective,
    min_trades: int,
    trade_start_time: datetime | None,
) -> None:
    _SWEEP_WORKER_CTX["bars_df"] = bars_df
    _SWEEP_WORKER_CTX["strategy_cls"] = load_strategy_class(code)
    _SWEEP_WORKER_CTX["instrument"] = instrument
    _SWEEP_WORKER_CTX["timeframe"] = timeframe
    _SWEEP_WORKER_CTX["cost"] = cost
    _SWEEP_WORKER_CTX["close_on_end"] = close_on_end
    _SWEEP_WORKER_CTX["objective"] = objective
    _SWEEP_WORKER_CTX["min_trades"] = min_trades
    _SWEEP_WORKER_CTX["trade_start_time"] = trade_start_time


def _run_pool_trial_task(args: tuple[int, dict[str, Any]]) -> SweepTrialResult:
    idx, params = args
    result, _, _ = run_backtest_from_df(
        bars_df=_SWEEP_WORKER_CTX["bars_df"],
        strategy_cls=_SWEEP_WORKER_CTX["strategy_cls"],
        instrument=_SWEEP_WORKER_CTX["instrument"],
        timeframe=_SWEEP_WORKER_CTX["timeframe"],
        cost=_SWEEP_WORKER_CTX["cost"],
        user_params=params,
        close_on_end=_SWEEP_WORKER_CTX["close_on_end"],
        trade_start_time=_SWEEP_WORKER_CTX["trade_start_time"],
    )
    m = result.metrics
    return SweepTrialResult(
        trial_index=idx,
        params=params,
        is_metrics=m,
        oos_metrics=None,
        passed_min_trades=m.total_trades >= _SWEEP_WORKER_CTX["min_trades"],
        score=round(score_metrics(m, _SWEEP_WORKER_CTX["objective"]), 6),
    )


def _evaluate_combos(
    bars_df: pd.DataFrame,
    code: str,
    instrument: InstrumentCode,
    timeframe: str,
    cost: TradingCostModel,
    combos: list[dict[str, Any]],
    objective: SweepObjective,
    min_trades: int,
    close_on_end: bool,
    trade_start_time: datetime | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
    progress_offset: int = 0,
    progress_total: int | None = None,
) -> list[SweepTrialResult]:
    total_combos = len(combos)
    reported_total = progress_total if progress_total is not None else total_combos
    trials: list[SweepTrialResult] = []
    if total_combos <= 6:
        tasks = [
            (idx, bars_df, code, instrument, timeframe, cost, p, close_on_end, objective, min_trades, trade_start_time)
            for idx, p in enumerate(combos)
        ]
        for done, t_args in enumerate(tasks, start=1):
            trials.append(_run_trial_task(t_args))
            if progress_cb:
                progress_cb(progress_offset + done, reported_total)
    else:
        max_workers = min(os.cpu_count() or 4, 8, total_combos)
        with ProcessPoolExecutor(
            max_workers=max_workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_sweep_worker,
            initargs=(
                bars_df,
                code,
                instrument,
                timeframe,
                cost,
                close_on_end,
                objective,
                min_trades,
                trade_start_time,
            ),
        ) as pool:
            futures = [pool.submit(_run_pool_trial_task, (idx, p)) for idx, p in enumerate(combos)]
            for done, fut in enumerate(as_completed(futures), start=1):
                trials.append(fut.result())
                if progress_cb:
                    progress_cb(progress_offset + done, reported_total)

    trials.sort(key=lambda r: (r.passed_min_trades, r.score), reverse=True)
    return trials


def _find_eval_base_idx(ordered: pd.DataFrame, eval_start_time: datetime | None) -> int:
    if eval_start_time is None or ordered.empty:
        return 0
    ts_utc = pd.to_datetime(ordered["timestamp"], utc=True)
    cutoff = pd.Timestamp(eval_start_time)
    cutoff_utc = cutoff.tz_localize("UTC") if cutoff.tzinfo is None else cutoff.tz_convert("UTC")
    matches = ts_utc[ts_utc >= cutoff_utc]
    return int(matches.index[0]) if not matches.empty else 0


def select_start_indices(
    ordered: pd.DataFrame,
    instrument: InstrumentCode,
    timeframe: str,
    start_count: int,
    eval_base_idx: int = 0,
) -> list[int]:
    """Select evenly spaced start indices aligned to trading-day opens when possible."""
    total_bars = len(ordered)
    active_len = total_bars - eval_base_idx
    min_tail = max(15, int(active_len * 0.25))
    max_start = max(eval_base_idx, total_bars - min_tail)
    if start_count <= 1 or max_start <= eval_base_idx:
        return [eval_base_idx]

    candidates: list[int] = []
    if timeframe != "1d":
        seen_days: set[Any] = set()
        for idx in range(eval_base_idx, max_start + 1):
            ts = ordered.iloc[idx]["timestamp"].to_pydatetime()
            td = assign_trading_day(ts, instrument)
            if td not in seen_days:
                seen_days.add(td)
                candidates.append(idx)

    if len(candidates) < start_count:
        candidates = list(range(eval_base_idx, max_start + 1))

    if len(candidates) <= start_count:
        return candidates

    chosen: list[int] = []
    span = len(candidates) - 1
    for i in range(start_count):
        pos = int(round(i * span / (start_count - 1)))
        idx = candidates[pos]
        if not chosen or chosen[-1] != idx:
            chosen.append(idx)
    return chosen


def _run_multi_start_point_task(
    args: tuple[
        pd.DataFrame,
        str,
        InstrumentCode,
        str,
        TradingCostModel,
        dict[str, Any],
        bool,
        datetime,
        int,
        datetime | None,
    ],
) -> MultiStartRunPoint:
    sub_df, code, instrument, timeframe, cost, params, close_on_end, start_dt, active_bars, trade_start = args
    cls = _cached_strategy_cls(code)
    result, _, _ = run_backtest_from_df(
        bars_df=sub_df,
        strategy_cls=cls,
        instrument=instrument,
        timeframe=timeframe,
        cost=cost,
        user_params=params,
        close_on_end=close_on_end,
        trade_start_time=trade_start,
    )
    m = result.metrics
    return MultiStartRunPoint(
        start_time=start_dt,
        end_time=sub_df.iloc[-1]["timestamp"].to_pydatetime(),
        bars_count=active_bars,
        total_return_pct=m.total_return_pct,
        max_drawdown_pct=m.max_drawdown_pct,
        sharpe_ratio=m.sharpe_ratio,
        profit_factor=m.profit_factor,
        total_trades=m.total_trades,
        win_rate_pct=m.win_rate_pct,
        realized_pnl=m.realized_pnl,
    )


def run_multi_start_on_df(
    prepared_df: pd.DataFrame,
    code: str,
    instrument: InstrumentCode,
    timeframe: str,
    cost: TradingCostModel,
    params: dict[str, Any],
    start_count: int = 6,
    warmup_bars: int = 250,
    close_on_end: bool = True,
    eval_start_time: datetime | None = None,
) -> MultiStartReport:
    """Evaluate fixed strategy parameters across multiple start dates with indicator burn-in."""
    ordered = prepared_df.sort_values("timestamp").reset_index(drop=True)
    if len(ordered) < 10:
        raise ValueError("Insufficient bars for Multi-Start robustness evaluation")

    eval_base_idx = _find_eval_base_idx(ordered, eval_start_time)
    start_indices = select_start_indices(
        ordered, instrument, timeframe, start_count, eval_base_idx=eval_base_idx
    )

    tasks = []
    total_bars = len(ordered)
    for s_idx in start_indices:
        slice_start = max(0, s_idx - warmup_bars) if warmup_bars > 0 else s_idx
        sub_df = ordered.iloc[slice_start:].reset_index(drop=True)
        start_dt = ordered.iloc[s_idx]["timestamp"].to_pydatetime()
        trade_start = start_dt if slice_start < s_idx else None
        tasks.append(
            (
                sub_df,
                code,
                instrument,
                timeframe,
                cost,
                params,
                close_on_end,
                start_dt,
                total_bars - s_idx,
                trade_start,
            )
        )

    runs = [_run_multi_start_point_task(t) for t in tasks]
    returns = [r.total_return_pct for r in runs]
    sharpes = [r.sharpe_ratio for r in runs if r.sharpe_ratio is not None]
    pos_count = sum(1 for v in returns if v > 0)
    n_runs = len(runs)

    return MultiStartReport(
        start_count=n_runs,
        warmup_bars=warmup_bars,
        positive_count=pos_count,
        positive_rate_pct=round((pos_count / n_runs) * 100.0, 2) if n_runs else 0.0,
        mean_return_pct=round(statistics.mean(returns), 4),
        median_return_pct=round(statistics.median(returns), 4),
        min_return_pct=round(min(returns), 4),
        max_return_pct=round(max(returns), 4),
        std_return_pct=round(statistics.stdev(returns), 4) if n_runs >= 2 else 0.0,
        worst_drawdown_pct=round(max(r.max_drawdown_pct for r in runs), 4),
        mean_sharpe=round(statistics.mean(sharpes), 4) if sharpes else None,
        runs=runs,
    )


def run_walk_forward_on_df(
    ordered: pd.DataFrame,
    code: str,
    instrument: InstrumentCode,
    timeframe: str,
    cost: TradingCostModel,
    combos: list[dict[str, Any]],
    objective: SweepObjective,
    min_trades: int,
    folds: int,
    warmup_bars: int,
    close_on_end: bool,
    eval_base_idx: int = 0,
) -> WalkForwardSummary:
    """Run expanding-window Walk-Forward validation across consecutive OOS folds."""
    total_bars = len(ordered)
    active_len = total_bars - eval_base_idx
    base_train = max(20, int(active_len * 0.5))
    rem = active_len - base_train
    fold_len = rem // folds
    if fold_len < 10:
        raise ValueError("Dataset too short for the requested Walk-Forward folds")

    strategy_cls = _cached_strategy_cls(code)
    is_trade_start = ordered.iloc[eval_base_idx]["timestamp"].to_pydatetime() if eval_base_idx > 0 else None
    fold_results: list[WalkForwardFoldResult] = []
    stitched_eq = 1.0
    stitched_peak = 1.0
    stitched_max_dd_pct = 0.0

    for f_idx in range(folds):
        split_abs = eval_base_idx + base_train + f_idx * fold_len
        end_abs = total_bars if f_idx == folds - 1 else split_abs + fold_len

        is_df = ordered.iloc[:split_abs].reset_index(drop=True)
        is_trials = _evaluate_combos(
            bars_df=is_df,
            code=code,
            instrument=instrument,
            timeframe=timeframe,
            cost=cost,
            combos=combos,
            objective=objective,
            min_trades=min_trades,
            close_on_end=close_on_end,
            trade_start_time=is_trade_start,
        )
        best = is_trials[0]

        oos_start_dt = ordered.iloc[split_abs]["timestamp"].to_pydatetime()
        oos_slice_start = max(0, split_abs - warmup_bars) if warmup_bars > 0 else split_abs
        oos_df = ordered.iloc[oos_slice_start:end_abs].reset_index(drop=True)
        oos_res, _, _ = run_backtest_from_df(
            bars_df=oos_df,
            strategy_cls=strategy_cls,
            instrument=instrument,
            timeframe=timeframe,
            cost=cost,
            user_params=best.params,
            close_on_end=close_on_end,
            trade_start_time=oos_start_dt if oos_slice_start < split_abs else None,
        )

        # Stitch consecutive OOS equity curves to measure true multi-fold drawdown.
        init_cap = max(1e-9, float(cost.initial_capital))
        if oos_res.equity_curve:
            fold_base = stitched_eq
            for pt in oos_res.equity_curve:
                cur_eq = fold_base * max(0.0, float(pt.equity) / init_cap)
                if cur_eq > stitched_peak:
                    stitched_peak = cur_eq
                if stitched_peak > 0:
                    dd_pct = (stitched_peak - cur_eq) / stitched_peak * 100.0
                    stitched_max_dd_pct = max(stitched_max_dd_pct, dd_pct)
            stitched_eq = fold_base * max(0.0, float(oos_res.equity_curve[-1].equity) / init_cap)
        else:
            stitched_eq *= max(0.0, 1.0 + oos_res.metrics.total_return_pct / 100.0)
            stitched_peak = max(stitched_peak, stitched_eq)
            if stitched_peak > 0:
                stitched_max_dd_pct = max(
                    stitched_max_dd_pct, (stitched_peak - stitched_eq) / stitched_peak * 100.0
                )

        fold_results.append(
            WalkForwardFoldResult(
                fold_index=f_idx + 1,
                is_start=ordered.iloc[eval_base_idx]["timestamp"].to_pydatetime(),
                is_end=ordered.iloc[split_abs - 1]["timestamp"].to_pydatetime(),
                oos_start=oos_start_dt,
                oos_end=ordered.iloc[end_abs - 1]["timestamp"].to_pydatetime(),
                is_bars=split_abs - eval_base_idx,
                oos_bars=end_abs - split_abs,
                selected_params=best.params,
                is_metrics=best.is_metrics,
                oos_metrics=oos_res.metrics,
            )
        )

    oos_rets = [f.oos_metrics.total_return_pct for f in fold_results]
    comp = 1.0
    for r in oos_rets:
        comp *= max(0.0, 1.0 + r / 100.0)
    worst_dd = max(stitched_max_dd_pct, max(f.oos_metrics.max_drawdown_pct for f in fold_results))
    return WalkForwardSummary(
        fold_count=folds,
        positive_folds=sum(1 for r in oos_rets if r > 0),
        avg_oos_return_pct=round(statistics.mean(oos_rets), 4),
        compounded_oos_return_pct=round((comp - 1.0) * 100.0, 4),
        worst_fold_drawdown_pct=round(worst_dd, 4),
        folds=fold_results,
    )


def run_sweep_on_df(
    prepared_df: pd.DataFrame,
    code: str,
    instrument: InstrumentCode,
    timeframe: str,
    cost: TradingCostModel,
    combos: list[dict[str, Any]],
    objective: SweepObjective = "sharpe_ratio",
    min_trades: int = 10,
    oos_ratio: float = 0.3,
    top_oos_count: int = 5,
    close_on_end: bool = True,
    multi_start_count: int = 0,
    warmup_bars: int = 250,
    walk_forward_folds: int = 0,
    eval_start_time: datetime | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> SweepResult:
    """Run In-Sample sweep, OOS validation, and optional Multi-Start / Walk-Forward checks."""
    ordered = prepared_df.sort_values("timestamp").reset_index(drop=True)
    eval_base_idx = _find_eval_base_idx(ordered, eval_start_time)
    active_bars = len(ordered) - eval_base_idx
    if active_bars < 10:
        raise ValueError("Insufficient bars to run parameter sweep")

    oos_start_abs: int | None = None
    split_time = None
    if oos_ratio > 0:
        active_split = int(active_bars * (1.0 - oos_ratio))
        if active_split < 5 or (active_bars - active_split) < 5:
            raise ValueError("Dataset too short for the requested OOS split ratio")
        oos_start_abs = eval_base_idx + active_split
        is_df = ordered.iloc[:oos_start_abs].reset_index(drop=True)
        split_time = ordered.iloc[oos_start_abs]["timestamp"].to_pydatetime()
        is_bars_count = active_split
        oos_bars_count = active_bars - active_split
    else:
        is_df = ordered
        is_bars_count = active_bars
        oos_bars_count = 0

    is_trade_start = ordered.iloc[eval_base_idx]["timestamp"].to_pydatetime() if eval_base_idx > 0 else None
    trials = _evaluate_combos(
        bars_df=is_df,
        code=code,
        instrument=instrument,
        timeframe=timeframe,
        cost=cost,
        combos=combos,
        objective=objective,
        min_trades=min_trades,
        close_on_end=close_on_end,
        trade_start_time=is_trade_start,
        progress_cb=progress_cb,
    )

    strategy_cls = _cached_strategy_cls(code)
    if oos_start_abs is not None and trials:
        oos_slice_start = max(0, oos_start_abs - warmup_bars) if warmup_bars > 0 else oos_start_abs
        oos_df = ordered.iloc[oos_slice_start:].reset_index(drop=True)
        oos_trade_start = split_time if oos_slice_start < oos_start_abs else None
        for trial in trials[:top_oos_count]:
            oos_res, _, _ = run_backtest_from_df(
                bars_df=oos_df,
                strategy_cls=strategy_cls,
                instrument=instrument,
                timeframe=timeframe,
                cost=cost,
                user_params=trial.params,
                close_on_end=close_on_end,
                trade_start_time=oos_trade_start,
            )
            trial.oos_metrics = oos_res.metrics

    if multi_start_count >= 2 and trials:
        for trial in trials[:top_oos_count]:
            trial.multi_start = run_multi_start_on_df(
                prepared_df=ordered,
                code=code,
                instrument=instrument,
                timeframe=timeframe,
                cost=cost,
                params=trial.params,
                start_count=multi_start_count,
                warmup_bars=warmup_bars,
                close_on_end=close_on_end,
                eval_start_time=eval_start_time,
            )

    wf_summary: WalkForwardSummary | None = None
    if walk_forward_folds >= 2 and combos:
        wf_summary = run_walk_forward_on_df(
            ordered=ordered,
            code=code,
            instrument=instrument,
            timeframe=timeframe,
            cost=cost,
            combos=combos,
            objective=objective,
            min_trades=min_trades,
            folds=walk_forward_folds,
            warmup_bars=warmup_bars,
            close_on_end=close_on_end,
            eval_base_idx=eval_base_idx,
        )

    return SweepResult(
        total_bars=active_bars,
        is_bars=is_bars_count,
        oos_bars=oos_bars_count,
        split_time=split_time,
        trials=trials,
        walk_forward=wf_summary,
    )
