"""Parameter Sweep expansion, IS/OOS splitting, and parallel evaluation engine."""

from __future__ import annotations

import itertools
import os
import random
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, as_completed
from decimal import Decimal
from functools import lru_cache
from typing import Any

import pandas as pd

from aulab.domain import (
    InstrumentCode,
    ParamAxisSpec,
    ParamSpec,
    PerformanceMetrics,
    SweepMethod,
    SweepObjective,
    SweepResult,
    SweepTrialResult,
    TradingCostModel,
)
from aulab.engine.runner import load_strategy_class, run_backtest_from_df

HARD_MAX_TRIALS = 500


def _cast_param_value(raw: Any, spec: ParamSpec) -> int | float | bool | str:
    if spec.type == "int":
        return int(round(float(raw)))
    if spec.type == "float":
        return round(float(raw), 8)
    if spec.type == "bool":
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


def _run_trial_task(args: tuple[int, pd.DataFrame, str, InstrumentCode, str, TradingCostModel, dict[str, Any], bool, SweepObjective, int]) -> SweepTrialResult:
    idx, df, code, instrument, timeframe, cost, params, close_on_end, objective, min_trades = args
    cls = _cached_strategy_cls(code)
    result, _, _ = run_backtest_from_df(
        bars_df=df,
        strategy_cls=cls,
        instrument=instrument,
        timeframe=timeframe,
        cost=cost,
        user_params=params,
        close_on_end=close_on_end,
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
    progress_cb: Callable[[int, int], None] | None = None,
) -> SweepResult:
    """Run In-Sample sweep across parameter combinations and validate top performers Out-of-Sample."""
    ordered = prepared_df.sort_values("timestamp").reset_index(drop=True)
    total_bars = len(ordered)
    if total_bars < 10:
        raise ValueError("Insufficient bars to run parameter sweep")

    oos_df: pd.DataFrame | None = None
    split_time = None
    if oos_ratio > 0:
        split_idx = int(total_bars * (1.0 - oos_ratio))
        if split_idx < 5 or (total_bars - split_idx) < 5:
            raise ValueError("Dataset too short for the requested OOS split ratio")
        is_df = ordered.iloc[:split_idx].reset_index(drop=True)
        oos_df = ordered.iloc[split_idx:].reset_index(drop=True)
        split_time = oos_df.iloc[0]["timestamp"].to_pydatetime()
    else:
        is_df = ordered

    total_trials = len(combos)
    tasks = [
        (idx, is_df, code, instrument, timeframe, cost, p, close_on_end, objective, min_trades)
        for idx, p in enumerate(combos)
    ]

    trials: list[SweepTrialResult] = []
    if total_trials <= 6:
        for done, t_args in enumerate(tasks, start=1):
            trials.append(_run_trial_task(t_args))
            if progress_cb:
                progress_cb(done, total_trials)
    else:
        max_workers = min(os.cpu_count() or 4, 8, total_trials)
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_run_trial_task, t_args) for t_args in tasks]
            for done, fut in enumerate(as_completed(futures), start=1):
                trials.append(fut.result())
                if progress_cb:
                    progress_cb(done, total_trials)

    trials.sort(key=lambda r: (r.passed_min_trades, r.score), reverse=True)

    if oos_df is not None and trials:
        strategy_cls = _cached_strategy_cls(code)
        for trial in trials[:top_oos_count]:
            oos_res, _, _ = run_backtest_from_df(
                bars_df=oos_df,
                strategy_cls=strategy_cls,
                instrument=instrument,
                timeframe=timeframe,
                cost=cost,
                user_params=trial.params,
                close_on_end=close_on_end,
            )
            trial.oos_metrics = oos_res.metrics

    return SweepResult(
        total_bars=total_bars,
        is_bars=len(is_df),
        oos_bars=len(oos_df) if oos_df is not None else 0,
        split_time=split_time,
        trials=trials,
    )
