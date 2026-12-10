"""Portfolio correlation matrix and multi-strategy equity curve overlay engine."""

from __future__ import annotations

import math
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from aulab.data.continuous import build_continuous_series
from aulab.data.session import (
    TIMEFRAME_MINUTES,
    add_trading_day_column,
    ensure_utc,
    resample_bars,
    validate_timeframe_order,
)
from aulab.db.market_pg import load_bars_df
from aulab.domain import (
    CurrencyCode,
    DataSourceMapping,
    EquityPoint,
    InstrumentCode,
    PortfolioAllocationMode,
    PortfolioAnalysisResponse,
    PortfolioCurvePoint,
    PortfolioLegSummary,
    PortfolioSummaryMetrics,
    TradingCostModel,
)
from aulab.engine.runner import load_strategy_class, run_backtest_from_df

MAX_CURVE_POINTS = 1000


@dataclass(slots=True)
class PortfolioLegInput:
    """Normalized inputs for one strategy leg entering portfolio aggregation."""

    label: str
    strategy_id: str
    strategy_name: str
    timeframe: str
    currency: CurrencyCode
    weight: float
    equity_curve: list[EquityPoint]
    total_trades: int = 0


def _dedup_labels(raw_labels: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    out: list[str] = []
    for raw in raw_labels:
        base = raw.strip() or "Leg"
        idx = counts.get(base, 0) + 1
        counts[base] = idx
        out.append(base if idx == 1 else f"{base} #{idx}")
    return out


def _daily_series_by_session(series: pd.Series, instrument: InstrumentCode) -> pd.Series:
    df = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(series.index, utc=True),
            "val": series.to_numpy(dtype=float),
        }
    )
    with_td = add_trading_day_column(df, instrument)
    return with_td.groupby("trading_day", sort=True)["val"].last().dropna()


def _daily_frame_by_session(frame: pd.DataFrame, instrument: InstrumentCode) -> pd.DataFrame:
    ts_df = pd.DataFrame({"timestamp": pd.to_datetime(frame.index, utc=True)})
    td = add_trading_day_column(ts_df, instrument)["trading_day"].to_numpy()
    grouped = frame.copy()
    grouped.index = pd.Index(td, name="trading_day")
    return grouped.groupby(level=0, sort=True).last().dropna()


def _curve_stats(
    series: pd.Series,
    instrument: InstrumentCode = "XAU",
) -> tuple[float, float, float, float | None, float | None, float | None, float | None]:
    """Compute return, annualized return, max drawdown, sharpe, sortino, calmar, and volatility."""
    start_val = float(series.iloc[0])
    end_val = float(series.iloc[-1])
    total_ret = (end_val - start_val) / start_val if start_val > 0 else 0.0

    elapsed_days = max(1.0, (series.index[-1] - series.index[0]).total_seconds() / 86400.0)
    if total_ret <= -1.0:
        ann_ret = -1.0
    else:
        log_ann = math.log1p(total_ret) * (365.0 / elapsed_days)
        ann_ret = math.expm1(min(log_ann, math.log(1001.0))) if log_ann > -20.0 else -1.0

    running_peak = series.cummax()
    dd_pct_series = ((running_peak - series) / running_peak.replace(0.0, np.nan)).fillna(0.0) * 100.0
    max_dd_pct = float(dd_pct_series.max())

    daily_eq = _daily_series_by_session(series, instrument)
    daily_rets = daily_eq.pct_change().dropna()

    sharpe: float | None = None
    sortino: float | None = None
    vol_pct: float | None = None
    if len(daily_rets) >= 2:
        mean_r = float(daily_rets.mean())
        std_r = float(daily_rets.std(ddof=1))
        if std_r > 1e-12:
            sharpe = round((mean_r / std_r) * math.sqrt(252.0), 4)
            vol_pct = round(std_r * math.sqrt(252.0) * 100.0, 2)
        if (daily_rets < 0).any():
            downside_sq = np.square(np.minimum(daily_rets.to_numpy(dtype=float), 0.0))
            d_std = float(np.sqrt(np.mean(downside_sq)))
            if d_std > 1e-12:
                sortino = round((mean_r / d_std) * math.sqrt(252.0), 4)

    calmar = round((ann_ret * 100.0) / max_dd_pct, 4) if max_dd_pct > 1e-9 else None
    return (
        round(total_ret * 100.0, 4),
        round(ann_ret * 100.0, 4),
        round(max_dd_pct, 4),
        sharpe,
        sortino,
        calmar,
        vol_pct,
    )


def _downsample_indices(length: int, dd_idx: int, max_points: int = MAX_CURVE_POINTS) -> list[int]:
    if length <= max_points:
        return list(range(length))
    # Reserve 1 slot for the exact max-drawdown trough if not already in the evenly spaced grid.
    grid_count = max(2, max_points - 1)
    indices = {int(i) for i in np.linspace(0, length - 1, grid_count, dtype=int)}
    indices.add(0)
    indices.add(length - 1)
    if 0 <= dd_idx < length:
        indices.add(dd_idx)
    return sorted(indices)


def _solve_shrunk_erc_weights(returns_window: np.ndarray) -> np.ndarray:
    """Solve Equal Risk Contribution weights on 85% sample + 15% diagonal shrunk covariance."""
    n = returns_window.shape[1]
    if returns_window.shape[0] < 2:
        return np.full(n, 1.0 / n, dtype=float)
    sample = np.cov(returns_window, rowvar=False, ddof=1)
    sample = np.atleast_2d(np.nan_to_num(sample, nan=0.0, posinf=0.0, neginf=0.0))
    diag_vals = np.maximum(np.diag(sample), 1e-10)
    cov = 0.85 * sample + 0.15 * np.diag(diag_vals)
    cov = 0.5 * (cov + cov.T)
    np.fill_diagonal(cov, np.maximum(np.diag(cov), 1e-10))

    inv_vol = 1.0 / np.sqrt(np.diag(cov))
    w = inv_vol / float(inv_vol.sum())
    for _ in range(400):
        mrc = cov @ w
        rc = w * mrc
        total_var = float(rc.sum())
        if total_var <= 1e-18:
            return np.full(n, 1.0 / n, dtype=float)
        target = total_var / n
        w_next = w * np.sqrt(target / np.maximum(rc, 1e-18))
        w_next = np.clip(w_next, 1e-6, 1.0)
        w_next /= float(w_next.sum())
        if float(np.max(np.abs(w_next - w))) < 1e-10:
            return w_next
        w = w_next
    return w


def _apply_deadband(
    w_curr: np.ndarray,
    w_target: np.ndarray,
    deadband_frac: float,
) -> np.ndarray:
    """Trade only sleeves whose drift exceeds deadband_frac, redistributing residual mass."""
    if deadband_frac <= 0.0:
        return w_target.copy()
    breached = np.abs(w_target - w_curr) >= deadband_frac
    if not breached.any():
        return w_curr.copy()
    w_new = w_curr.copy()
    residual = max(0.0, 1.0 - float(w_curr[~breached].sum()))
    target_breached_sum = float(w_target[breached].sum())
    if target_breached_sum > 1e-12:
        w_new[breached] = residual * (w_target[breached] / target_breached_sum)
    else:
        w_new[breached] = residual / int(breached.sum())
    total = float(w_new.sum())
    return w_new / total if total > 1e-12 else w_target.copy()


def _simulate_wf_erc_curve(
    norm_df: pd.DataFrame,
    initial_weights: list[float],
    session_inst: InstrumentCode,
    allocation_mode: PortfolioAllocationMode,
    erc_lookback_days: int,
    deadband_pct: float,
    rebalance_turnover_bps: float,
) -> tuple[pd.Series, list[float], float, int, float]:
    """Strictly causal monthly Walk-Forward ERC (+ optional deadband) aligned onto bar timestamps."""
    daily_norm = _daily_frame_by_session(norm_df, session_inst)
    first_leg_vals = norm_df.iloc[0].to_numpy(dtype=float)
    daily_rets = daily_norm.pct_change().fillna(0.0)
    daily_rets.iloc[0] = daily_norm.iloc[0].to_numpy(dtype=float) / first_leg_vals - 1.0
    n_days, n_legs = daily_rets.shape

    w_curr = np.array(initial_weights, dtype=float)
    w_curr = w_curr / float(w_curr.sum())
    min_fit_days = min(60, erc_lookback_days)
    band_frac = (deadband_pct / 100.0) if allocation_mode == "wf_erc_deadband" else 0.0
    cost_rate = rebalance_turnover_bps / 10000.0

    nav = 1.0
    total_turnover = 0.0
    rebalance_count = 0
    eff_ns: list[float] = []
    last_ym: tuple[int, int] | None = None

    day_start_nav: dict[Any, float] = {}
    day_start_weights: dict[Any, np.ndarray] = {}
    day_prev_leg_nav: dict[Any, np.ndarray] = {}
    prev_leg_vals = first_leg_vals

    for i, td in enumerate(daily_rets.index):
        ym = (td.year, td.month)
        if last_ym is not None and ym != last_ym and i >= min_fit_days:
            hist_start = max(0, i - erc_lookback_days)
            hist_window = daily_rets.iloc[hist_start:i].to_numpy(dtype=float)
            w_target = _solve_shrunk_erc_weights(hist_window)
            w_new = _apply_deadband(w_curr, w_target, band_frac)
            turnover = float(np.abs(w_new - w_curr).sum())
            if turnover > 1e-9:
                nav *= max(1e-6, 1.0 - turnover * cost_rate)
                total_turnover += turnover
                rebalance_count += 1
                w_curr = w_new
        last_ym = ym

        day_start_nav[td] = nav
        day_start_weights[td] = w_curr.copy()
        day_prev_leg_nav[td] = prev_leg_vals.copy()

        r_day = daily_rets.iloc[i].to_numpy(dtype=float)
        port_r = float(np.dot(w_curr, r_day))
        nav *= max(1e-6, 1.0 + port_r)
        grown = w_curr * np.maximum(1e-6, 1.0 + r_day)
        g_sum = float(grown.sum())
        if g_sum > 1e-12:
            w_curr = grown / g_sum
        eff_ns.append(1.0 / max(1e-12, float(np.sum(w_curr**2))))
        prev_leg_vals = daily_norm.iloc[i].to_numpy(dtype=float)

    # Project daily-marked causal WF-ERC NAV smoothly onto each bar timestamp.
    ts_df = pd.DataFrame({"timestamp": pd.to_datetime(norm_df.index, utc=True)})
    bar_tds = add_trading_day_column(ts_df, session_inst)["trading_day"].to_numpy()
    norm_vals = norm_df.to_numpy(dtype=float)
    bar_nav = np.empty(len(norm_df), dtype=float)
    fallback_w = w_curr
    for idx, td in enumerate(bar_tds):
        s_nav = day_start_nav.get(td, nav)
        s_w = day_start_weights.get(td, fallback_w)
        p_leg = day_prev_leg_nav.get(td, norm_vals[idx])
        rel = np.where(p_leg > 1e-12, norm_vals[idx] / p_leg - 1.0, 0.0)
        bar_nav[idx] = max(1e-6, s_nav * (1.0 + float(np.dot(s_w, rel))))

    ann_turnover_pct = round((total_turnover / max(1, n_days)) * 252.0 * 100.0, 2)
    eff_n = round(float(np.mean(eff_ns)) if eff_ns else float(n_legs), 2)
    return (
        pd.Series(bar_nav, index=norm_df.index),
        [float(x) for x in w_curr],
        ann_turnover_pct,
        rebalance_count,
        eff_n,
    )


def analyze_portfolio_legs(
    legs: list[PortfolioLegInput],
    base_capital: float = 10000.0,
    instrument: InstrumentCode | None = None,
    allocation_mode: PortfolioAllocationMode = "fixed_weights",
    erc_lookback_days: int = 252,
    deadband_pct: float = 3.0,
    rebalance_turnover_bps: float = 5.0,
) -> PortfolioAnalysisResponse:
    """Align equity curves over their common overlap window and compute correlation & overlay."""
    if len(legs) < 2:
        raise ValueError("Portfolio analysis requires at least 2 strategy legs")

    currencies = {leg.currency for leg in legs}
    if len(currencies) > 1:
        raise ValueError(
            f"Cannot mix currencies in a single portfolio ({', '.join(sorted(currencies))})"
        )
    currency = legs[0].currency
    session_inst: InstrumentCode = instrument or ("AU" if currency == "CNY" else "XAU")

    total_weight = sum(leg.weight for leg in legs)
    if total_weight <= 0:
        raise ValueError("Total portfolio weight must be positive")
    norm_weights = [leg.weight / total_weight for leg in legs]
    labels = _dedup_labels([leg.label for leg in legs])

    series_map: dict[str, pd.Series] = {}
    for label, leg in zip(labels, legs, strict=True):
        if len(leg.equity_curve) < 2:
            raise ValueError(f"Leg '{label}' has insufficient equity curve points")
        ts_idx = pd.DatetimeIndex([ensure_utc(pt.timestamp) for pt in leg.equity_curve])
        vals = [float(pt.equity) for pt in leg.equity_curve]
        s = pd.Series(vals, index=ts_idx).sort_index()
        s = s[~s.index.duplicated(keep="last")]
        if (s <= 0).any():
            s = s.clip(lower=1e-6)
        series_map[label] = s

    overlap_start = max(s.index[0] for s in series_map.values())
    overlap_end = min(s.index[-1] for s in series_map.values())
    if overlap_start >= overlap_end:
        raise ValueError("Selected strategy legs do not share an overlapping time window")

    all_series = list(series_map.values())
    union_idx = all_series[0].index
    for s in all_series[1:]:
        union_idx = union_idx.union(s.index)
    union_idx = pd.DatetimeIndex(pd.to_datetime(union_idx, utc=True))
    union_idx = union_idx[(union_idx >= overlap_start) & (union_idx <= overlap_end)].sort_values()

    aligned = pd.DataFrame(index=union_idx)
    for label, s in series_map.items():
        # Include the last value at or before overlap_start so forward-fill covers the start cleanly.
        extended_idx = pd.DatetimeIndex(pd.to_datetime(s.index.union(union_idx), utc=True)).sort_values()
        filled = s.reindex(extended_idx).ffill().reindex(union_idx)
        aligned[label] = filled

    aligned = aligned.dropna()
    aligned.index = pd.DatetimeIndex(pd.to_datetime(aligned.index, utc=True))
    if len(aligned) < 2:
        raise ValueError("Insufficient overlapping timestamps across selected legs")

    norm_df = aligned.divide(aligned.iloc[0], axis=1)
    ann_turnover_pct: float | None = None
    rebalance_count = 0
    effective_n: float | None = round(1.0 / max(1e-12, sum(w * w for w in norm_weights)), 2)

    if allocation_mode == "fixed_weights":
        portfolio_norm = pd.Series(0.0, index=norm_df.index)
        for label, w in zip(labels, norm_weights, strict=True):
            portfolio_norm = portfolio_norm + norm_df[label] * w
        effective_weights = norm_weights
    else:
        (
            portfolio_norm,
            effective_weights,
            ann_turnover_pct,
            rebalance_count,
            effective_n,
        ) = _simulate_wf_erc_curve(
            norm_df=norm_df,
            initial_weights=norm_weights,
            session_inst=session_inst,
            allocation_mode=allocation_mode,
            erc_lookback_days=erc_lookback_days,
            deadband_pct=deadband_pct,
            rebalance_turnover_bps=rebalance_turnover_bps,
        )
    portfolio_equity = portfolio_norm * base_capital

    p_ret, p_ann, p_dd, p_sharpe, p_sortino, p_calmar, p_vol = _curve_stats(
        portfolio_equity, session_inst
    )

    leg_summaries: list[PortfolioLegSummary] = []
    for label, leg, w in zip(labels, legs, effective_weights, strict=True):
        leg_eq = norm_df[label] * base_capital
        l_ret, l_ann, l_dd, l_sharpe, _, l_calmar, l_vol = _curve_stats(leg_eq, session_inst)
        leg_summaries.append(
            PortfolioLegSummary(
                label=label,
                strategy_id=leg.strategy_id,
                strategy_name=leg.strategy_name,
                timeframe=leg.timeframe,
                weight=round(leg.weight, 4),
                normalized_weight=round(w, 6),
                total_return_pct=l_ret,
                annualized_return_pct=l_ann,
                max_drawdown_pct=l_dd,
                sharpe_ratio=l_sharpe,
                calmar_ratio=l_calmar,
                volatility_pct=l_vol,
                total_trades=leg.total_trades,
            )
        )

    weighted_avg_dd = sum(
        ls.max_drawdown_pct * w for ls, w in zip(leg_summaries, effective_weights, strict=True)
    )
    dd_reduction = round(weighted_avg_dd - p_dd, 4)

    # Trading-session daily return Pearson correlation matrix
    daily_norm = _daily_frame_by_session(norm_df, session_inst)
    daily_rets = daily_norm.pct_change().dropna()
    corr_days = len(daily_rets)
    if corr_days >= 2:
        corr_raw = daily_rets.corr()
        corr_matrix: list[list[float]] = []
        off_diag: list[float] = []
        for i, li in enumerate(labels):
            row_vals: list[float] = []
            for j, lj in enumerate(labels):
                if i == j:
                    row_vals.append(1.0)
                    continue
                raw_val = float(corr_raw.loc[li, lj])
                if math.isfinite(raw_val):
                    val = round(max(-1.0, min(1.0, raw_val)), 4)
                    if i < j:
                        off_diag.append(val)
                else:
                    val = 0.0
                row_vals.append(val)
            corr_matrix.append(row_vals)
        avg_corr = round(sum(off_diag) / len(off_diag), 4) if off_diag else None
    else:
        n = len(labels)
        corr_matrix = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
        avg_corr = None

    peak_series = portfolio_equity.cummax()
    dd_pct_series = ((peak_series - portfolio_equity) / peak_series.replace(0.0, np.nan)).fillna(0.0) * 100.0
    dd_abs_max = float((peak_series - portfolio_equity).max())
    dd_peak_pos = int(np.argmax(dd_pct_series.to_numpy()))
    keep_idx = _downsample_indices(len(portfolio_equity), dd_peak_pos)

    curve_points: list[PortfolioCurvePoint] = []
    for idx in keep_idx:
        ts = portfolio_equity.index[idx].to_pydatetime()
        p_eq_val = float(portfolio_equity.iloc[idx])
        p_ret_val = (p_eq_val / base_capital - 1.0) * 100.0
        p_dd_val = float(dd_pct_series.iloc[idx])
        leg_rets = {
            label: round((float(norm_df[label].iloc[idx]) - 1.0) * 100.0, 4)
            for label in labels
        }
        curve_points.append(
            PortfolioCurvePoint(
                timestamp=ts,
                portfolio_equity=round(p_eq_val, 2),
                portfolio_return_pct=round(p_ret_val, 4),
                portfolio_drawdown_pct=round(p_dd_val, 4),
                leg_returns_pct=leg_rets,
            )
        )

    metrics = PortfolioSummaryMetrics(
        currency=currency,
        base_capital=round(base_capital, 2),
        final_equity=round(float(portfolio_equity.iloc[-1]), 2),
        total_return_pct=p_ret,
        annualized_return_pct=p_ann,
        max_drawdown_abs=round(dd_abs_max, 2),
        max_drawdown_pct=p_dd,
        sharpe_ratio=p_sharpe,
        sortino_ratio=p_sortino,
        calmar_ratio=p_calmar,
        volatility_pct=p_vol,
        weighted_avg_drawdown_pct=round(weighted_avg_dd, 4),
        drawdown_reduction_pct=dd_reduction,
        avg_pairwise_correlation=avg_corr,
        overlap_start=overlap_start.to_pydatetime(),
        overlap_end=overlap_end.to_pydatetime(),
        sample_bars=len(portfolio_equity),
        correlation_days=corr_days,
        allocation_mode=allocation_mode,
        annualized_turnover_pct=ann_turnover_pct,
        rebalance_count=rebalance_count,
        effective_n=effective_n,
    )
    return PortfolioAnalysisResponse(
        metrics=metrics,
        legs=leg_summaries,
        correlation_labels=labels,
        correlation_matrix=corr_matrix,
        curve=curve_points,
    )


def _run_portfolio_leg_task(
    args: tuple[
        pd.DataFrame,
        str,
        InstrumentCode,
        str,
        TradingCostModel,
        dict[str, Any],
        bool,
        datetime | None,
    ],
) -> tuple[list[EquityPoint], int, CurrencyCode]:
    bars_df, code, instrument, timeframe, cost, params, close_on_end, trade_start = args
    cls = load_strategy_class(code)
    result, _, _ = run_backtest_from_df(
        bars_df=bars_df,
        strategy_cls=cls,
        instrument=instrument,
        timeframe=timeframe,
        cost=cost,
        user_params=params,
        close_on_end=close_on_end,
        trade_start_time=trade_start,
    )
    return result.equity_curve, result.metrics.total_trades, result.metrics.currency


def run_portfolio_simulation_job(job: dict[str, Any]) -> dict[str, Any]:
    """Execute multiple strategy legs on shared market data and combine them into one portfolio."""
    mapping = DataSourceMapping(**job["datasource"])
    cost = TradingCostModel(**job["cost"])
    instrument: InstrumentCode = job["instrument"]
    contract_mode = job["contract_mode"]
    contract = job.get("contract")
    roll_adjust = job.get("roll_adjust", "backward_additive")
    start_time = ensure_utc(datetime.fromisoformat(job["start_time"]))
    end_time = ensure_utc(datetime.fromisoformat(job["end_time"]))
    warmup_bars = int(job.get("warmup_bars", 250) or 0)
    close_on_end = bool(job.get("close_on_end", True))
    base_capital = float(job.get("base_capital", cost.initial_capital))
    legs_cfg: list[dict[str, Any]] = job["legs"]

    resolved_tfs = sorted(
        {str(leg["timeframe"]) for leg in legs_cfg},
        key=lambda tf: TIMEFRAME_MINUTES.get(tf, 15),
    )
    max_bar_min = max(TIMEFRAME_MINUTES.get(tf, 15) for tf in resolved_tfs)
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

    tf_frames: dict[str, pd.DataFrame] = {}
    tf_starts: dict[str, datetime | None] = {}
    for tf in resolved_tfs:
        validate_timeframe_order(mapping.source_timeframe, tf)
        tf_df = base_df if tf == mapping.source_timeframe else resample_bars(base_df, instrument, tf)
        if warmup_bars > 0:
            ts_series = pd.to_datetime(tf_df["timestamp"], utc=True)
            pre_mask = ts_series < pd.Timestamp(start_time)
            pre_indices = tf_df.index[pre_mask]
            if len(pre_indices) > warmup_bars:
                cutoff_pos = int(pre_indices[-warmup_bars])
                tf_df = tf_df.loc[cutoff_pos:].reset_index(drop=True)
        tf_frames[tf] = tf_df
        has_warmup = (
            warmup_bars > 0
            and (pd.to_datetime(tf_df["timestamp"], utc=True) < pd.Timestamp(start_time)).any()
        )
        tf_starts[tf] = start_time if has_warmup else None

    tasks = [
        (
            tf_frames[leg["timeframe"]],
            leg["code"],
            instrument,
            leg["timeframe"],
            cost,
            leg.get("params", {}),
            close_on_end,
            tf_starts[leg["timeframe"]],
        )
        for leg in legs_cfg
    ]

    workers = min(len(tasks), max(1, (os.cpu_count() or 2) - 1), 6)
    if workers > 1:
        with ProcessPoolExecutor(
            max_workers=workers, mp_context=multiprocessing.get_context("spawn")
        ) as pool:
            outputs = list(pool.map(_run_portfolio_leg_task, tasks))
    else:
        outputs = [_run_portfolio_leg_task(t) for t in tasks]

    leg_inputs: list[PortfolioLegInput] = []
    for leg, (eq_curve, trades_cnt, currency) in zip(legs_cfg, outputs, strict=True):
        leg_inputs.append(
            PortfolioLegInput(
                label=leg["label"],
                strategy_id=leg["strategy_id"],
                strategy_name=leg["strategy_name"],
                timeframe=leg["timeframe"],
                currency=currency,
                weight=float(leg["weight"]),
                equity_curve=eq_curve,
                total_trades=trades_cnt,
            )
        )

    analysis = analyze_portfolio_legs(
        leg_inputs,
        base_capital=base_capital,
        instrument=instrument,
        allocation_mode=job.get("allocation_mode", "fixed_weights"),
        erc_lookback_days=int(job.get("erc_lookback_days", 252)),
        deadband_pct=float(job.get("deadband_pct", 3.0)),
        rebalance_turnover_bps=float(job.get("rebalance_turnover_bps", 5.0)),
    )
    return {"portfolio": analysis.model_dump(mode="json")}
