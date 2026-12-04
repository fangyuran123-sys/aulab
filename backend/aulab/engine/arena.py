"""Multi-strategy Arena benchmark runner for side-by-side parameter ranking."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from aulab.data.continuous import build_continuous_series
from aulab.data.session import TIMEFRAME_MINUTES, ensure_utc, resample_bars
from aulab.db.market_pg import load_bars_df
from aulab.domain import (
    DataSourceMapping,
    InstrumentCode,
    LeaderboardEntry,
    MultiStartReport,
    TradingCostModel,
)
from aulab.engine.runner import load_strategy_class, run_backtest_from_df
from aulab.engine.sweep import run_multi_start_on_df
from aulab.strategies.builtin import BUILTIN_STRATEGIES


def build_arena_candidates(
    custom_drafts: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Collect built-in strategies, tuned presets, and user drafts for uniform benchmarking."""
    candidates: list[dict[str, Any]] = [
        {
            "label": "日内突破通道 · 每日1次(稳健冠军)",
            "strategy_id": "builtin_intraday_breakout_atr",
            "timeframe": "15m",
            "params": {
                "lookback": 12,
                "max_trades_per_day": 1,
                "close_before_min": 15,
                "atr_period": 14,
                "atr_stop_mult": 2.5,
                "breakeven_atr": 2.0,
                "breakeven_offset": 1.0,
                "trail_atr": 0.0,
                "lots": 1,
            },
        },
        {
            "label": "日内突破通道 · 每日3次(偏高频)",
            "strategy_id": "builtin_intraday_breakout_atr",
            "timeframe": "15m",
            "params": {
                "lookback": 12,
                "max_trades_per_day": 3,
                "close_before_min": 15,
                "atr_period": 14,
                "atr_stop_mult": 2.5,
                "breakeven_atr": 0.0,
                "trail_atr": 0.0,
                "lots": 1,
            },
        },
        {
            "label": "EMA200宏观趋势 · 10/40/200(调优)",
            "strategy_id": "builtin_dual_ma_ema200",
            "timeframe": "1h",
            "params": {
                "fast_period": 10,
                "slow_period": 40,
                "ema_filter_period": 200,
                "reentry_lookback": 10,
                "cooldown_bars": 2,
                "atr_period": 14,
                "chandelier_mult": 3.5,
                "breakeven_atr": 1.5,
                "lots": 1,
            },
        },
        {
            "label": "SMC 流动性扫荡 + FVG融合 (10/15/50)",
            "strategy_id": "builtin_smc_sweep",
            "timeframe": "1h",
            "params": {
                "sweep_lb": 10,
                "ema_fast": 15,
                "ema_slow": 50,
                "use_fvg": 1,
                "min_gap_atr": 0.25,
                "fvg_max_age": 24,
                "min_fvg_score": 0,
                "use_killzone": 0,
                "stop_atr": 2.0,
                "be_atr": 0.0,
                "trail_atr": 3.5,
                "atr_period": 14,
                "lots": 1,
                "risk_pct": 0.0,
            },
        },
        {
            "label": "SMC 扫荡 + FVG五维评分 (15m高夏普)",
            "strategy_id": "builtin_smc_sweep",
            "timeframe": "15m",
            "params": {
                "sweep_lb": 10,
                "ema_fast": 15,
                "ema_slow": 50,
                "use_fvg": 1,
                "min_gap_atr": 0.25,
                "fvg_max_age": 24,
                "min_fvg_score": 55,
                "use_killzone": 0,
                "stop_atr": 2.0,
                "be_atr": 0.0,
                "trail_atr": 3.5,
                "atr_period": 14,
                "lots": 1,
                "risk_pct": 0.0,
            },
        },
        {
            "label": "ADX 状态切换 · 纯趋势突破腿 (#9稳健)",
            "strategy_id": "builtin_adx_regime_dual",
            "timeframe": "1h",
            "params": {
                "adx_period": 14,
                "adx_mr_max": 20.0,
                "adx_trend_min": 25.0,
                "di_diff_min": 5.0,
                "ema_period": 50,
                "donchian_period": 30,
                "z_period": 20,
                "z_entry": 2.4,
                "z_exit": 0.3,
                "atr_period": 14,
                "mr_stop_atr": 2.0,
                "mr_trail_atr": 1.5,
                "trend_trail_atr": 5.5,
                "max_hold_bars": 36,
                "mr_lots": 0,
                "trend_lots": 1,
            },
        },
    ]

    for sid, cls in BUILTIN_STRATEGIES.items():
        mod = inspect.getmodule(cls)
        code = inspect.getsource(mod) if mod is not None else inspect.getsource(cls)
        defaults = {spec.name: spec.default for spec in cls.param_specs}
        candidates.append(
            {
                "label": f"{cls.strategy_name} (默认参数)",
                "strategy_id": sid,
                "strategy_name": cls.strategy_name,
                "code": code,
                "timeframe": cls.default_timeframe,
                "params": defaults,
            }
        )

    # Backfill code and strategy_name onto curated presets cleanly.
    for item in candidates:
        if "code" not in item:
            cls = BUILTIN_STRATEGIES[item["strategy_id"]]
            mod = inspect.getmodule(cls)
            item["code"] = inspect.getsource(mod) if mod is not None else inspect.getsource(cls)
            item["strategy_name"] = cls.strategy_name

    for draft in custom_drafts or []:
        try:
            cls = load_strategy_class(draft["code"])
            defaults = {spec.name: spec.default for spec in cls.param_specs}
            candidates.append(
                {
                    "label": f"{draft['name']} (自研策略)",
                    "strategy_id": draft["id"],
                    "strategy_name": draft["name"],
                    "code": draft["code"],
                    "timeframe": draft.get("default_timeframe") or cls.default_timeframe,
                    "params": defaults,
                }
            )
        except Exception:
            continue

    return candidates


def _resolve_target_timeframe(
    candidate_tf: str,
    timeframe_mode: str,
    source_timeframe: str,
) -> str:
    chosen = candidate_tf if timeframe_mode == "auto" else timeframe_mode
    src_min = TIMEFRAME_MINUTES.get(source_timeframe, 1)
    if TIMEFRAME_MINUTES.get(chosen, 15) < src_min:
        return source_timeframe
    return chosen


def run_arena_job(
    job: dict[str, Any],
    progress_cb: Callable[[int, int], None] | None = None,
) -> list[dict[str, Any]]:
    """Run all Arena strategy+parameter candidates on shared prepared market data."""
    mapping = DataSourceMapping(**job["datasource"])
    cost = TradingCostModel(**job["cost"])
    instrument: InstrumentCode = job["instrument"]
    contract_mode = job["contract_mode"]
    contract = job.get("contract")
    roll_adjust = job.get("roll_adjust", "backward_additive")
    timeframe_mode = job.get("timeframe_mode", "auto")
    start_time = ensure_utc(datetime.fromisoformat(job["start_time"]))
    end_time = ensure_utc(datetime.fromisoformat(job["end_time"]))
    warmup_bars = int(job.get("warmup_bars", 250) or 0)
    multi_start_count = int(job.get("multi_start_count", 0) or 0)
    close_on_end = bool(job.get("close_on_end", True))
    candidates: list[dict[str, Any]] = job["candidates"]

    resolved_tfs = sorted(
        {
            _resolve_target_timeframe(c["timeframe"], timeframe_mode, mapping.source_timeframe)
            for c in candidates
        },
        key=lambda tf: TIMEFRAME_MINUTES.get(tf, 15),
    )
    max_bar_min = max(TIMEFRAME_MINUTES.get(tf, 15) for tf in resolved_tfs) if resolved_tfs else 15
    fetch_start = (
        start_time - timedelta(minutes=max_bar_min * warmup_bars * 3 + 5 * 1440)
        if warmup_bars > 0
        else start_time
    )

    raw_df = load_bars_df(
        mapping=mapping,
        default_dsn=job["default_pg_dsn"],
        start_time=fetch_start,
        end_time=end_time,
        contract=contract if contract_mode == "single" else None,
    )
    if raw_df.empty:
        raise ValueError("No historical bars matched the selected datasource, contract, and date range")

    if contract_mode == "continuous" and instrument in ("AU", "GC"):
        base_df, _ = build_continuous_series(raw_df, instrument, adjust_method=roll_adjust)
    else:
        base_df = raw_df.sort_values("timestamp").reset_index(drop=True)
        if "contract" not in base_df.columns:
            base_df["contract"] = (
                base_df["symbol"] if "symbol" in base_df.columns else (contract or instrument)
            )

    tf_frames: dict[str, pd.DataFrame] = {}
    for tf in resolved_tfs:
        tf_df = (
            base_df
            if tf == mapping.source_timeframe
            else resample_bars(base_df, instrument, tf)
        )
        tf_frames[tf] = tf_df

    entries: list[LeaderboardEntry] = []
    total = len(candidates)
    for idx, cand in enumerate(candidates, start=1):
        target_tf = _resolve_target_timeframe(
            cand["timeframe"], timeframe_mode, mapping.source_timeframe
        )
        df = tf_frames[target_tf]
        has_warmup = (
            warmup_bars > 0
            and (pd.to_datetime(df["timestamp"], utc=True) < pd.Timestamp(start_time)).any()
        )
        trade_start = start_time if has_warmup else None
        try:
            cls = load_strategy_class(cand["code"])
            res, _, _ = run_backtest_from_df(
                bars_df=df,
                strategy_cls=cls,
                instrument=instrument,
                timeframe=target_tf,
                cost=cost,
                user_params=cand["params"],
                close_on_end=close_on_end,
                trade_start_time=trade_start,
            )
            ms: MultiStartReport | None = None
            if multi_start_count >= 2:
                ms = run_multi_start_on_df(
                    prepared_df=df,
                    code=cand["code"],
                    instrument=instrument,
                    timeframe=target_tf,
                    cost=cost,
                    params=cand["params"],
                    start_count=multi_start_count,
                    warmup_bars=warmup_bars,
                    close_on_end=close_on_end,
                    eval_start_time=start_time,
                )
            entries.append(
                LeaderboardEntry(
                    entry_id=f"arena_{idx}_{cand['strategy_id']}_{target_tf}",
                    source_type="arena",
                    label=cand["label"],
                    strategy_id=cand["strategy_id"],
                    strategy_name=cand.get("strategy_name", cls.strategy_name),
                    instrument=instrument,
                    datasource_id=mapping.id or "",
                    contract_mode=contract_mode,
                    contract=contract,
                    roll_adjust=roll_adjust,
                    timeframe=target_tf,
                    start_time=start_time,
                    end_time=end_time,
                    params=cand["params"],
                    cost=cost,
                    metrics=res.metrics,
                    multi_start=ms,
                )
            )
        except Exception:
            # Skip candidates incompatible with a given dataset length (e.g., short 1d series).
            pass
        if progress_cb:
            progress_cb(idx, total)

    # Keep one optimal (timeframe, params) winner per strategy_id so each strategy
    # occupies exactly one row in the Arena leaderboard.
    def _rank_key(e: LeaderboardEntry) -> tuple[int, float, float, float]:
        has_trades = 1 if e.metrics.total_trades >= 5 else 0
        sharpe = e.metrics.sharpe_ratio if e.metrics.sharpe_ratio is not None else -1e9
        ret_mdd = (
            e.metrics.total_return_pct / e.metrics.max_drawdown_pct
            if e.metrics.max_drawdown_pct > 1e-9
            else e.metrics.total_return_pct
        )
        return (has_trades, sharpe, ret_mdd, e.metrics.total_return_pct)

    best_by_strategy: dict[str, LeaderboardEntry] = {}
    for entry in entries:
        existing = best_by_strategy.get(entry.strategy_id)
        if existing is None or _rank_key(entry) > _rank_key(existing):
            best_by_strategy[entry.strategy_id] = entry

    deduped = sorted(best_by_strategy.values(), key=_rank_key, reverse=True)
    return [e.model_dump(mode="json") for e in deduped]
