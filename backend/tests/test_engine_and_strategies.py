"""Deterministic tests for Next-Bar Open execution, margin/costs, AST checks, and builtin strategies."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from aulab.api.routes import _builtin_to_summary
from aulab.domain import INSTRUMENT_PRESETS, InstrumentCode, TradingCostModel
from aulab.engine.runner import (
    StrategyValidationError,
    load_strategy_class,
    run_backtest_from_df,
    validate_strategy_source,
)
from aulab.sdk import BaseGoldStrategy
from aulab.strategies.builtin import BUILTIN_STRATEGIES, discover_builtin_strategies


def _synthetic_bars(n: int = 120, start_px: float = 600.0) -> pd.DataFrame:
    base = datetime(2026, 9, 1, 1, 0, tzinfo=UTC)
    rows = []
    for i in range(n):
        wave = 12.0 * np.sin(i / 6.0) + 0.25 * i
        open_px = start_px + wave
        close_px = open_px + (1.5 if np.cos(i / 6.0) >= 0 else -1.5)
        rows.append(
            {
                "timestamp": base + timedelta(minutes=15 * i),
                "open": float(open_px),
                "high": float(max(open_px, close_px) + 1.0),
                "low": float(min(open_px, close_px) - 1.0),
                "close": float(close_px),
                "volume": 500.0,
            }
        )
    return pd.DataFrame(rows)


class SignalOnBarZeroStrategy(BaseGoldStrategy):
    strategy_id = "test_signal_bar_zero"

    def on_bar(self) -> None:
        if len(self.data) == 1:
            self.open_long(size=1)
        elif len(self.data) == 3:
            self.close_position("exit")


def test_next_bar_open_execution_and_slippage() -> None:
    bars = pd.DataFrame(
        [
            {"timestamp": datetime(2026, 9, 1, 1, 0, tzinfo=UTC), "open": 600.0, "high": 602.0, "low": 599.0, "close": 601.0, "volume": 100.0},
            {"timestamp": datetime(2026, 9, 1, 1, 15, tzinfo=UTC), "open": 610.0, "high": 612.0, "low": 609.0, "close": 611.0, "volume": 100.0},
            {"timestamp": datetime(2026, 9, 1, 1, 30, tzinfo=UTC), "open": 612.0, "high": 615.0, "low": 611.0, "close": 614.0, "volume": 100.0},
            {"timestamp": datetime(2026, 9, 1, 1, 45, tzinfo=UTC), "open": 620.0, "high": 621.0, "low": 618.0, "close": 619.0, "volume": 100.0},
        ]
    )
    cost = TradingCostModel(
        initial_capital=1_000_000.0,
        margin_rate=0.12,
        contract_size=1000.0,
        commission_mode="per_lot",
        commission_value=10.0,
        slippage_mode="price_tick",
        slippage_value=2.0,  # 2 * 0.02 = 0.04 CNY/g
    )
    result, _, _ = run_backtest_from_df(bars, SignalOnBarZeroStrategy, "AU", "15m", cost)
    assert len(result.executions) == 2
    buy_exec, sell_exec = result.executions
    assert buy_exec.side == "BUY"
    assert buy_exec.timestamp == datetime(2026, 9, 1, 1, 15, tzinfo=UTC)
    assert abs(buy_exec.price - 610.04) < 1e-4
    assert sell_exec.side == "SELL"
    assert sell_exec.timestamp == datetime(2026, 9, 1, 1, 45, tzinfo=UTC)
    assert abs(sell_exec.price - 619.96) < 1e-4
    assert len(result.trades) == 1
    assert abs(result.trades[0].commission - 20.0) < 1e-4


def test_margin_rejection_when_capital_insufficient() -> None:
    bars = _synthetic_bars(10, start_px=600.0)
    tiny_cost = TradingCostModel(
        initial_capital=1000.0,  # AU 1 lot needs ~600 * 1000 * 0.12 = 72,000 CNY
        margin_rate=0.12,
        contract_size=1000.0,
        commission_mode="per_lot",
        commission_value=10.0,
        slippage_mode="price_tick",
        slippage_value=0.0,
    )
    result, _, logs = run_backtest_from_df(bars, SignalOnBarZeroStrategy, "AU", "15m", tiny_cost)
    assert len(result.executions) == 0
    assert any("Margin" in line for line in logs)


def test_all_builtin_strategies_run_cleanly() -> None:
    bars = _synthetic_bars(240, start_px=620.0)
    cost = INSTRUMENT_PRESETS["AU"].default_cost
    for strategy_id, cls in BUILTIN_STRATEGIES.items():
        result, compact_bars, _ = run_backtest_from_df(bars, cls, "AU", "15m", cost)
        assert result.metrics.currency == "CNY", strategy_id
        assert len(compact_bars) == 240


def test_ast_validation_blocks_disallowed_imports_and_calls() -> None:
    with pytest.raises(StrategyValidationError):
        validate_strategy_source("import os\nclass S:\n    pass\n")

    with pytest.raises(StrategyValidationError):
        validate_strategy_source("open('/etc/passwd')\n")


def test_discover_builtin_strategies_and_gc_session_close() -> None:
    discovered = discover_builtin_strategies()
    assert {
        "builtin_dual_ma_atr",
        "builtin_dual_ma_chandelier",
        "builtin_dual_ma_chandelier_reentry",
        "builtin_dual_ma_ema200",
        "builtin_dual_ma_split_exit",
        "builtin_bollinger_reversion",
        "builtin_intraday_breakout",
        "builtin_intraday_breakout_atr",
        "builtin_intraday_orb",
    } <= set(discovered)
    assert discovered["builtin_dual_ma_chandelier"].category == "趋势跟踪"
    assert discovered["builtin_dual_ma_split_exit"].category == "趋势跟踪"
    assert discovered["builtin_bollinger_reversion"].category == "均值回归"
    assert discovered["builtin_intraday_breakout"].category == "日内突破"

    class CloseProbeStrategy(BaseGoldStrategy):
        def on_init(self) -> None:
            self.closed_hits: list[datetime] = []

        def on_bar(self) -> None:
            if self.is_session_close_bar(minutes_before=10):
                self.closed_hits.append(self.bar_datetime())

    # GC 15m: 15:30 CT (20:30 UTC in CDT) ends at 15:45 CT; 15:45 CT ends at 16:00 CT close.
    # Even with minutes_before=10, effective_lead=max(10, 15)=15m catches 15:30 CT so exit fills on 15:45 open.
    gc_bars = pd.DataFrame(
        [
            {"timestamp": datetime(2026, 10, 12, 19, 0, tzinfo=UTC), "open": 2650.0, "high": 2652.0, "low": 2648.0, "close": 2651.0, "volume": 100.0},
            {"timestamp": datetime(2026, 10, 12, 20, 30, tzinfo=UTC), "open": 2651.0, "high": 2653.0, "low": 2650.0, "close": 2652.0, "volume": 100.0},
            {"timestamp": datetime(2026, 10, 12, 20, 45, tzinfo=UTC), "open": 2651.5, "high": 2653.0, "low": 2650.0, "close": 2652.5, "volume": 100.0},
            {"timestamp": datetime(2026, 10, 12, 22, 15, tzinfo=UTC), "open": 2652.0, "high": 2654.0, "low": 2651.0, "close": 2653.0, "volume": 100.0},
        ]
    )
    res, _, _ = run_backtest_from_df(
        gc_bars, CloseProbeStrategy, "GC", "15m", INSTRUMENT_PRESETS["GC"].default_cost
    )
    assert res.metrics.currency == "USD"

    # Verify AU 15m triggers 14:30 CST (06:30 UTC) -> fills 14:45 open before 15:00 close
    class ExitBeforeCloseStrat(BaseGoldStrategy):
        def on_bar(self) -> None:
            if self.is_session_close_bar(minutes_before=10):
                self.close_position("flat")
            elif self.get_position() == 0:
                self.open_long(size=1)

    au_bars = pd.DataFrame(
        [
            {"timestamp": datetime(2026, 10, 13, 6, 0, tzinfo=UTC), "open": 600.0, "high": 601.0, "low": 599.0, "close": 600.5, "volume": 100.0},
            {"timestamp": datetime(2026, 10, 13, 6, 15, tzinfo=UTC), "open": 601.0, "high": 602.0, "low": 600.0, "close": 601.5, "volume": 100.0},
            {"timestamp": datetime(2026, 10, 13, 6, 30, tzinfo=UTC), "open": 602.0, "high": 603.0, "low": 601.0, "close": 602.5, "volume": 100.0},
            {"timestamp": datetime(2026, 10, 13, 6, 45, tzinfo=UTC), "open": 603.0, "high": 604.0, "low": 602.0, "close": 603.5, "volume": 100.0},
            {"timestamp": datetime(2026, 10, 13, 13, 0, tzinfo=UTC), "open": 604.0, "high": 605.0, "low": 603.0, "close": 604.5, "volume": 100.0},
        ]
    )
    au_res, _, _ = run_backtest_from_df(
        au_bars, ExitBeforeCloseStrat, "AU", "15m", INSTRUMENT_PRESETS["AU"].default_cost
    )
    assert len(au_res.trades) == 1
    assert au_res.trades[0].exit_time == datetime(2026, 10, 13, 6, 45, tzinfo=UTC)


def test_fixed_margin_per_lot_mode() -> None:
    bars = _synthetic_bars(10, start_px=4000.0)
    fixed_cost = TradingCostModel(
        initial_capital=100_000.0,
        margin_mode="fixed_per_lot",
        margin_rate=0.2,
        fixed_margin=20_000.0,
        contract_size=100.0,
        commission_mode="per_lot",
        commission_value=2.5,
        slippage_mode="price_tick",
        slippage_value=0.0,
    )
    result, _, logs = run_backtest_from_df(bars, SignalOnBarZeroStrategy, "GC", "15m", fixed_cost)
    assert len(result.executions) == 2
    assert not any("Margin" in line for line in logs)
    assert abs(result.executions[0].value - 20_000.0) < 1e-4


def test_close_on_end_forces_final_settlement() -> None:
    bars = _synthetic_bars(8, start_px=600.0)

    class HoldUntilEndStrategy(BaseGoldStrategy):
        def on_bar(self) -> None:
            if len(self.data) == 1:
                self.open_long(size=1)

    cost = INSTRUMENT_PRESETS["AU"].default_cost
    res_open, _, _ = run_backtest_from_df(bars, HoldUntilEndStrategy, "AU", "15m", cost, close_on_end=False)
    assert len(res_open.trades) == 0
    assert res_open.metrics.realized_pnl == 0.0
    assert res_open.metrics.unrealized_pnl != 0.0

    res_closed, _, _ = run_backtest_from_df(bars, HoldUntilEndStrategy, "AU", "15m", cost, close_on_end=True)
    assert len(res_closed.trades) == 1
    assert abs(res_closed.metrics.unrealized_pnl) < 1e-4
    assert (
        abs(
            res_closed.metrics.realized_pnl
            - (res_closed.metrics.final_equity - cost.initial_capital)
        )
        < 0.05
    )


@pytest.mark.parametrize("instrument", ["AU", "GC", "XAU"])
@pytest.mark.parametrize(
    "strategy_id",
    [
        "builtin_kama_chandelier",
        "builtin_keltner_breakout",
        "builtin_turtle_breakout",
        "builtin_rsrs_timing",
        "builtin_llt_trend",
        "builtin_kalman_hurst_regime",
        "builtin_rsrs_keltner_dual",
    ],
)
def test_resource_strategies_trade_from_snapshot(
    strategy_id: str, instrument: InstrumentCode
) -> None:
    summary = _builtin_to_summary(strategy_id)
    strategy = load_strategy_class(summary.code)
    bars = _synthetic_bars(360)
    # Changing wick lengths give the high-on-low regression a nonconstant slope.
    bars["high"] += 0.7 * (1 + np.sin(np.arange(len(bars)) / 8))
    events = []
    result, _, _ = run_backtest_from_df(
        bars,
        strategy,
        instrument,
        summary.default_timeframe,
        INSTRUMENT_PRESETS[instrument].default_cost,
        close_on_end=True,
        signal_events_out=events,
    )
    assert {trade.direction for trade in result.trades} == {"LONG", "SHORT"}
    times = bars.set_index("timestamp").index
    signal_times = {event["timestamp"] for event in events}
    assert all(
        times[times.get_loc(fill.timestamp) - 1] in signal_times for fill in result.executions
    )


@pytest.mark.parametrize("side", [1, -1])
def test_turtle_sizes_adds_from_fills_and_closes_all_layers(side: int) -> None:
    offsets = np.array([0] * 12 + [4, 17, 18, 19, 20, 22, 24, 26, 28, 30, 16, 15])
    bars = _synthetic_bars(len(offsets))
    bars["open"] = bars["close"] = 100 + side * offsets
    bars["high"] = bars["close"] + 1
    bars["low"] = bars["close"] - 1
    cost = INSTRUMENT_PRESETS["AU"].default_cost.model_copy(
        update={"initial_capital": 1e6, "slippage_value": 0}
    )
    strategy = BUILTIN_STRATEGIES["builtin_turtle_breakout"]
    params = {"atr_period": 2, "entry_period": 3, "exit_period": 10}
    result, _, logs = run_backtest_from_df(bars, strategy, "AU", "1d", cost, params)
    # Signal ATR = 3.5, so floor(1,000,000 * 1% / (3.5 * 1000)) = 2 lots per layer.
    assert [fill.size for fill in result.executions] == [2, 2, 2, 2, 8]
    assert [fill.price for fill in result.executions] == list(
        100 + side * np.array([17, 20, 24, 28, 15])
    )
    assert result.trades[0].size == 8
    assert result.trades[0].exit_price == result.executions[-1].price
    assert any("turtle_atr_stop" in line for line in logs)

    params["risk_pct"] = 0.05
    result, _, _ = run_backtest_from_df(bars, strategy, "AU", "1d", cost, params)
    assert result.executions == []


def test_rsrs_matches_weighted_regression_and_volume_fallback() -> None:
    strategy = BUILTIN_STRATEGIES["builtin_rsrs_timing"]
    bars = _synthetic_bars(65)
    bars["high"] += 4 * (1 + np.sin(np.arange(len(bars)) / 3))
    period, history, threshold = 5, 9, 0.75
    params = {"period": period, "history": history, "threshold": threshold, "atr_stop_mult": 0.0}
    cost = INSTRUMENT_PRESETS["XAU"].default_cost
    for volume in [np.where(np.arange(len(bars)) % 4 == 0, 50, 1), np.zeros(len(bars))]:
        bars["volume"] = volume
        expected = []
        direction = 0
        slopes, volatilities = [], []
        for end in range(period, len(bars)):
            window = bars.iloc[end - period + 1 : end + 1]
            weights = window.volume.to_numpy() if volume.any() else np.ones(period)
            x, y = window.low.to_numpy(), window.high.to_numpy()
            design = np.column_stack((x, np.ones(period)))
            beta, intercept = np.linalg.lstsq(
                design * np.sqrt(weights[:, None]), y * np.sqrt(weights), rcond=None
            )[0]
            slopes.append(beta)
            volatilities.append(
                bars.close.iloc[end - period : end + 1].pct_change().dropna().std(ddof=0)
            )
            if len(slopes) < history:
                continue
            r2 = 1 - sum(weights * (y - beta * x - intercept) ** 2) / sum(
                weights * (y - np.average(y, weights=weights)) ** 2
            )
            rank = pd.Series(volatilities[-history:]).rank(pct=True).iloc[-1]
            sample = slopes[-history:]
            score = (beta - np.mean(sample)) / np.std(sample) * beta * r2 ** (2 * rank)
            signal = 1 if score > threshold else -1 if score < -threshold else 0
            if signal and signal != direction:
                direction = signal
                expected.append((bars.timestamp.iloc[end], "BUY" if signal > 0 else "SELL"))
        events = []
        run_backtest_from_df(bars, strategy, "XAU", "1h", cost, params, signal_events_out=events)
        assert expected
        assert [(e["timestamp"], e["action"]) for e in events] == expected


@pytest.mark.parametrize(
    "strategy_id",
    [
        "builtin_kama_chandelier",
        "builtin_rsrs_timing",
        "builtin_llt_trend",
        "builtin_kalman_hurst_regime",
        "builtin_rsrs_keltner_dual",
    ],
)
def test_flat_market_has_no_signal(strategy_id: str) -> None:
    bars = _synthetic_bars(240)
    bars[["open", "high", "low", "close"]] = 600.0
    bars["volume"] = 0.0
    result, _, _ = run_backtest_from_df(
        bars, BUILTIN_STRATEGIES[strategy_id], "XAU", "1h", INSTRUMENT_PRESETS["XAU"].default_cost
    )
    assert result.executions == []


@pytest.mark.parametrize("side", [1, -1])
def test_keltner_reentry_requires_fresh_breakout_after_stop(side: int) -> None:
    offsets = np.array([0] * 8 + [10, 20, 13, 17, 19, 23, 24])
    bars = _synthetic_bars(len(offsets))
    bars["open"] = bars["close"] = 100 + side * offsets
    bars["high"] = bars["close"] + 1
    bars["low"] = bars["close"] - 1
    events = []
    run_backtest_from_df(
        bars,
        BUILTIN_STRATEGIES["builtin_keltner_breakout"],
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        {"period": 2, "atr_period": 2, "stop_mult": 0.5, "channel_mult": 0.1, "reentry_bars": 4},
        signal_events_out=events,
    )
    enter = "BUY" if side > 0 else "SELL"
    assert [(e["action"], e["timestamp"]) for e in events] == [
        (enter, bars.timestamp[8]),
        ("CLOSE", bars.timestamp[10]),
        (enter, bars.timestamp[13]),
    ]


def test_rsrs_recovers_from_flat_nan_bar_and_enforces_atr_stop() -> None:
    strategy = BUILTIN_STRATEGIES["builtin_rsrs_timing"]
    bars = _synthetic_bars(80)
    bars["high"] += 4 * (1 + np.sin(np.arange(len(bars)) / 3))
    # Inject a flat zero-range window (ptp(low) == 0 -> NaN beta) mid-history; must not freeze all 20 bars.
    bars.loc[20:26, ["open", "high", "low", "close"]] = float(bars.loc[19, "close"])
    # Sharp drop right after bar 40 to force ATR stop-loss on an open long (or spike for short).
    bars.loc[45:48, ["open", "high", "low", "close"]] -= 35.0
    events = []
    result, _, _ = run_backtest_from_df(
        bars,
        strategy,
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        {"period": 5, "history": 15, "threshold": 0.6, "atr_period": 5, "atr_stop_mult": 1.5},
        close_on_end=True,
        signal_events_out=events,
    )
    assert len(result.trades) >= 1
    assert any(e["action"] == "CLOSE" and "atr_stop" in e["reason"] for e in events)


def test_futures_placeholder_bar_skipped_and_min_lots_override() -> None:
    bars = _synthetic_bars(60, start_px=600.0)
    bars["volume"] = 0.0
    # On AU/GC, zero-volume placeholder bars must be skipped (even with min_lots=1).
    au_res, _, _ = run_backtest_from_df(
        bars,
        BUILTIN_STRATEGIES["builtin_kama_chandelier"],
        "AU",
        "1h",
        INSTRUMENT_PRESETS["AU"].default_cost,
        {"min_lots": 1},
    )
    assert au_res.executions == []

    # With active volume on AU and tiny risk_pct=0.05, min_lots=1 still allows Turtle to trade.
    offsets = np.array([0] * 12 + [4, 17, 18, 19, 20, 22, 24, 26, 28, 30, 16, 15])
    active_bars = _synthetic_bars(len(offsets))
    active_bars["open"] = active_bars["close"] = 100 + offsets
    active_bars["high"] = active_bars["close"] + 1
    active_bars["low"] = active_bars["close"] - 1
    turtle_res, _, _ = run_backtest_from_df(
        active_bars,
        BUILTIN_STRATEGIES["builtin_turtle_breakout"],
        "AU",
        "1d",
        INSTRUMENT_PRESETS["AU"].default_cost,
        {"atr_period": 2, "entry_period": 3, "exit_period": 10, "risk_pct": 0.05, "min_lots": 1},
    )
    assert len(turtle_res.trades) >= 1
    assert all(fill.size >= 1 for fill in turtle_res.executions)
