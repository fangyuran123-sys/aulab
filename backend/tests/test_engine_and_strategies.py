"""Deterministic tests for Next-Bar Open execution, margin/costs, AST checks, and builtin strategies."""

import inspect
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from aulab.api.routes import _builtin_to_summary
from aulab.domain import INSTRUMENT_PRESETS, InstrumentCode, TradingCostModel
from aulab.engine.runner import (
    StrategyValidationError,
    _compute_metrics,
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


@pytest.mark.parametrize("slippage,expected_buy,expected_sell", [(0.04, 0.04, 0.04), (4.0, 2.0, 0.0)])
def test_next_bar_open_execution_and_slippage(
    slippage: float, expected_buy: float, expected_sell: float,
) -> None:
    bars = pd.DataFrame(
        [
            {"timestamp": datetime(2026, 9, 1, 1, 0, tzinfo=UTC), "open": 600.0, "high": 602.0, "low": 599.0, "close": 601.0, "volume": 100.0},
            {"timestamp": datetime(2026, 9, 1, 1, 15, tzinfo=UTC), "open": 610.0, "high": 612.0, "low": 609.0, "close": 611.0, "volume": 100.0},
            {"timestamp": datetime(2026, 9, 1, 1, 30, tzinfo=UTC), "open": 612.0, "high": 615.0, "low": 611.0, "close": 614.0, "volume": 100.0},
            {"timestamp": datetime(2026, 9, 1, 1, 45, tzinfo=UTC), "open": 620.0, "high": 621.0, "low": 620.0 - expected_sell, "close": 620.0, "volume": 100.0},
        ]
    )
    cost = TradingCostModel(
        initial_capital=1_000_000.0,
        margin_rate=0.12,
        contract_size=1000.0,
        commission_mode="per_lot",
        commission_value=10.0,
        slippage_mode="price_tick",
        slippage_value=slippage / 0.02,  # AU tick size is 0.02 CNY/g.
    )
    result, _, _ = run_backtest_from_df(bars, SignalOnBarZeroStrategy, "AU", "15m", cost)
    assert len(result.executions) == 2
    buy_exec, sell_exec = result.executions
    assert buy_exec.side == "BUY"
    assert buy_exec.timestamp == datetime(2026, 9, 1, 1, 15, tzinfo=UTC)
    assert buy_exec.price == pytest.approx(610.0 + expected_buy)
    assert buy_exec.slippage_cost == pytest.approx(expected_buy * 1000.0)
    assert sell_exec.side == "SELL"
    assert sell_exec.timestamp == datetime(2026, 9, 1, 1, 45, tzinfo=UTC)
    assert sell_exec.price == pytest.approx(620.0 - expected_sell)
    assert sell_exec.slippage_cost == pytest.approx(expected_sell * 1000.0)
    assert len(result.trades) == 1
    assert abs(result.trades[0].commission - 20.0) < 1e-4


@pytest.mark.parametrize("equities,max_duration", [([100, 100, 100], 0), ([100, 90, 95, 100, 90], 2)])
def test_drawdown_duration_resets_at_running_peak(equities: list[int], max_duration: int) -> None:
    start = datetime(2026, 9, 1, 1, tzinfo=UTC)
    points = [(start + timedelta(minutes=i), eq, eq) for i, eq in enumerate(equities)]
    cost = INSTRUMENT_PRESETS["AU"].default_cost.model_copy(update={"initial_capital": 100.0})
    metrics, _ = _compute_metrics(points, [], [], cost, "AU", "1m")
    assert metrics.max_drawdown_duration_bars == max_duration


def test_fixed_margin_must_be_positive() -> None:
    cost = INSTRUMENT_PRESETS["AU"].default_cost
    with pytest.raises(ValidationError, match="fixed_margin must be greater than zero"):
        TradingCostModel.model_validate({**cost.model_dump(), "margin_mode": "fixed_per_lot"})


@pytest.mark.parametrize("instrument,hour,minute,day", [("AU", 13, 0, 2), ("GC", 21, 30, 1)])
def test_monthly_open_week_uses_instrument_trading_day(
    instrument: InstrumentCode, hour: int, minute: int, day: int,
) -> None:
    from aulab.strategies.builtin.monthly_open_week_ib import (
        MonthlyOpenWeekIbStrategy,
        _CompletedPeriods,
    )

    strategy = SimpleNamespace(
        p=SimpleNamespace(instrument=instrument),
        bar_datetime=lambda: datetime(2026, 9, 1, hour, minute, tzinfo=UTC),
        data=SimpleNamespace(open=[100], high=[101], low=[99], close=[100]),
        days=_CompletedPeriods(1),
        month=None,
        opening_week=[],
    )
    MonthlyOpenWeekIbStrategy.update_structure(strategy)
    assert strategy.days.key.day == day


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


def test_intraday_breakout_atr_breakeven_offset_locks_spread_buffer() -> None:
    bars = _synthetic_bars(16, start_px=3600.0)
    for col in ("open", "high", "low", "close"):
        bars[col] = 3600.0
    bars["high"] = 3601.0
    bars["low"] = 3599.0
    # Bar 6 breaks out above 3601 -> fills long on bar 7 open at 3602.0.
    bars.loc[6, "close"] = 3602.0
    bars.loc[7, ["open", "low", "close"]] = [3602.0, 3601.5, 3604.5]
    bars.loc[7, "high"] = 3609.0  # > 3602 + 2*ATR (~4.0), arms breakeven @ 3602 + 1.0 = 3603.0
    # Bar 8 closes at 3602.6 (above entry 3602.0, but below entry + breakeven_offset 3603.0).
    bars.loc[8, ["open", "high", "low", "close"]] = [3603.0, 3603.2, 3602.4, 3602.6]
    bars.loc[9, "open"] = 3602.5

    events: list[dict[str, object]] = []
    cost = TradingCostModel(
        initial_capital=10_000.0,
        margin_rate=0.05,
        contract_size=4.0,
        commission_mode="ratio",
        commission_value=0.0,
        slippage_mode="bps",
        slippage_value=0.0,
    )
    res, _, _ = run_backtest_from_df(
        bars,
        BUILTIN_STRATEGIES["builtin_intraday_breakout_atr"],
        "XAU",
        "15m",
        cost,
        {
            "lookback": 3,
            "max_trades_per_day": 1,
            "atr_period": 5,
            "atr_stop_mult": 2.5,
            "breakeven_atr": 2.0,
            "breakeven_offset": 1.0,
            "trail_atr": 0.0,
        },
        close_on_end=True,
        signal_events_out=events,
    )
    assert [(e["action"], e["timestamp"]) for e in events[:2]] == [
        ("BUY", bars.timestamp[6]),
        ("CLOSE", bars.timestamp[8]),
    ]
    assert "atr_long_exit @ 3603.00" in str(events[1]["reason"])
    assert len(res.trades) == 1
    assert res.trades[0].exit_price == pytest.approx(3602.5)


def test_intraday_breakout_atr_skips_monday_open_first_hour() -> None:
    # Build 15m XAU bars crossing Friday close -> Monday 07:00 Beijing (Sun 23:00 UTC).
    # First 8 bars are quiet Friday afternoon, then bar 8 is Mon 07:00 Beijing jumping +20.
    fri_start = datetime(2026, 12, 4, 19, 0, tzinfo=UTC)
    times = [fri_start + timedelta(minutes=15 * i) for i in range(8)]
    mon_start = datetime(2026, 12, 6, 23, 0, tzinfo=UTC)  # Mon 07:00 Beijing / Sun 18:00 EST
    times += [mon_start + timedelta(minutes=15 * i) for i in range(8)]

    rows = []
    for i, ts in enumerate(times):
        if i < 8:
            op, hi, lo, cl = 3790.0, 3791.0, 3789.0, 3790.0
        elif i == 8:
            # Monday 07:00 Beijing breakout spike (must be blocked when skip_monday_open_min=60)
            op, hi, lo, cl = 3791.0, 3818.0, 3790.0, 3810.0
        else:
            # Immediate pullback afterwards -> no later breakout
            op, hi, lo, cl = 3805.0, 3806.0, 3792.0, 3795.0
        rows.append(
            {
                "timestamp": ts,
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "volume": 100.0,
                "contract": "XAUUSD.OTC",
            }
        )
    bars = pd.DataFrame(rows)
    cost = TradingCostModel(
        initial_capital=10_000.0,
        margin_rate=0.05,
        contract_size=4.0,
        commission_mode="ratio",
        commission_value=0.0,
        slippage_mode="bps",
        slippage_value=0.0,
    )

    events_guarded: list[dict[str, object]] = []
    run_backtest_from_df(
        bars,
        BUILTIN_STRATEGIES["builtin_intraday_breakout_atr"],
        "XAU",
        "15m",
        cost,
        {"lookback": 3, "atr_period": 5, "skip_monday_open_min": 60},
        close_on_end=False,
        signal_events_out=events_guarded,
    )
    assert events_guarded == []

    events_unguarded: list[dict[str, object]] = []
    run_backtest_from_df(
        bars,
        BUILTIN_STRATEGIES["builtin_intraday_breakout_atr"],
        "XAU",
        "15m",
        cost,
        {"lookback": 3, "atr_period": 5, "skip_monday_open_min": 0},
        close_on_end=False,
        signal_events_out=events_unguarded,
    )
    assert len(events_unguarded) >= 1
    assert events_unguarded[0]["action"] == "BUY"
    assert events_unguarded[0]["timestamp"] == mon_start


def test_chan_zhongshu_strategy_builds_box_and_triggers_third_buy() -> None:
    from aulab.strategies.builtin import chan_zhongshu

    discovered = discover_builtin_strategies()
    assert "builtin_chan_zhongshu" in discovered
    # Must pass AST sandbox validation for Web/subprocess execution.
    loaded_cls = load_strategy_class(inspect.getsource(chan_zhongshu))
    assert loaded_cls.strategy_id == "builtin_chan_zhongshu"

    # Synthetic 3-stroke ZhongShu around [3605, 3615] -> upward break -> pullback bottom above ZG (3615).
    # Each leg uses 3 monotonic bars (min_bi_bars=2) separated cleanly without containment.
    path = (
        [3602, 3604, 3606, 3604, 3602]  # warm + initial bottom
        + [3606, 3612, 3618, 3615, 3612]  # up stroke to 3618, top fractal
        + [3608, 3604, 3608, 3612]  # down stroke to 3604, bottom fractal
        + [3616, 3620, 3616, 3612]  # up stroke to 3620 -> forms ZS [3604? wait lo=3604/3602, hi=3618]
        + [3605, 3610, 3618, 3628, 3635]  # breakout upward past ZG
        + [3630, 3624, 3620, 3625, 3632, 3638]  # pullback bottom above ZG + confirmation -> 3rd Buy
    )
    bars = _synthetic_bars(len(path), start_px=3600.0)
    bars["open"] = pd.Series(path, dtype=float)
    bars["close"] = bars["open"] + 0.2
    bars["high"] = bars["open"] + 1.0
    bars["low"] = bars["open"] - 1.0

    events: list[dict[str, object]] = []
    res, _, _ = run_backtest_from_df(
        bars,
        discovered["builtin_chan_zhongshu"],
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        {
            "min_bi_bars": 2,
            "break_atr": 0.5,
            "zs_tol_atr": 0.5,
            "stop_atr": 2.0,
            "trail_atr": 4.0,
            "atr_period": 5,
        },
        close_on_end=True,
        signal_events_out=events,
    )
    assert any(e["action"] == "BUY" for e in events)
    assert len(res.trades) >= 1


def test_smc_sweep_strategy_catches_bullish_liquidity_sweep() -> None:
    from aulab.strategies.builtin import smc_sweep

    discovered = discover_builtin_strategies()
    assert "builtin_smc_sweep" in discovered
    loaded_cls = load_strategy_class(inspect.getsource(smc_sweep))
    assert loaded_cls.strategy_id == "builtin_smc_sweep"

    # Steady uptrend so EMA(5) > EMA(12) and close > EMA(12), followed by a sweep below prior 5-bar low.
    bars = _synthetic_bars(24, start_px=3600.0)
    closes = [3600 + i * 1.5 for i in range(18)] + [3626.0, 3628.0, 3630.0, 3632.0, 3634.0, 3636.0]
    bars["close"] = pd.Series(closes, dtype=float)
    bars["open"] = bars["close"] - 0.5
    bars["high"] = bars["close"] + 1.0
    bars["low"] = bars["open"] - 0.5
    # Bar 18 sweeps below prior 5-bar low (~3619.5) to 3616.0 and closes bullish at 3626.0 > 3619.5.
    bars.loc[18, ["open", "high", "low", "close"]] = [3624.0, 3627.0, 3616.0, 3626.0]

    events: list[dict[str, object]] = []
    res, _, _ = run_backtest_from_df(
        bars,
        discovered["builtin_smc_sweep"],
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        {
            "sweep_lb": 5,
            "ema_fast": 5,
            "ema_slow": 12,
            "use_fvg": 0,
            "stop_atr": 2.0,
            "trail_atr": 4.5,
            "atr_period": 5,
        },
        close_on_end=True,
        signal_events_out=events,
    )
    assert any(e["action"] == "BUY" and e["timestamp"] == bars.timestamp[18] for e in events)
    assert len(res.trades) >= 1


def test_smc_sweep_fvg_scoring_and_killzone_filter() -> None:
    discovered = discover_builtin_strategies()
    cls = discovered["builtin_smc_sweep"]

    # Build an uptrending XAU 1h series during NY Killzone (13:00-17:00 UTC) with an explicit bullish FVG + pullback.
    base = datetime(2026, 9, 1, 1, 0, tzinfo=UTC)
    rows = []
    for i in range(25):
        c = 3600.0 + i * 2.0
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": c - 0.5,
                "high": c + 1.0,
                "low": c - 1.0,
                "close": c,
                "volume": 0.0,
            }
        )
    df = pd.DataFrame(rows)
    # Bar 18: prior candle (bearish OB), Bar 19: strong bullish impulse, Bar 20: gap above bar 18 high, Bar 21: pullback into FVG
    df.loc[18, ["open", "high", "low", "close"]] = [3638.0, 3638.5, 3634.0, 3635.0]
    df.loc[19, ["open", "high", "low", "close"]] = [3635.5, 3650.0, 3635.0, 3649.0]
    df.loc[20, ["open", "high", "low", "close"]] = [3649.0, 3653.0, 3645.0, 3652.0]
    df.loc[21, ["open", "high", "low", "close"]] = [3647.0, 3648.0, 3641.0, 3646.5]
    # Keep bar 21 in NY Killzone (2026-09-01 14:00 UTC -> set i=13 to 14:00 UTC? Wait: base=01:00 -> bar 21 is 22:00 UTC).
    # Shift timestamps by -8 hours so bar 21 is at 14:00 UTC (inside NY Killzone).
    df["timestamp"] = df["timestamp"] - timedelta(hours=8)

    base_params = {
        "sweep_lb": 5,
        "ema_fast": 5,
        "ema_slow": 12,
        "use_fvg": 1,
        "min_gap_atr": 0.2,
        "fvg_max_age": 10,
        "min_fvg_score": 50,
        "use_killzone": 1,
        "stop_atr": 2.0,
        "trail_atr": 4.5,
        "atr_period": 5,
    }
    res_pass, _, logs_pass = run_backtest_from_df(
        df, cls, "XAU", "1h", INSTRUMENT_PRESETS["XAU"].default_cost, base_params, close_on_end=True
    )
    assert any("FVG long score=" in line for line in logs_pass)
    assert len(res_pass.trades) >= 1

    # Raising min_fvg_score to 99 filters out the FVG entry.
    res_filtered, _, logs_filtered = run_backtest_from_df(
        df,
        cls,
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        {**base_params, "min_fvg_score": 99},
        close_on_end=True,
    )
    assert not any("FVG long score=" in line for line in logs_filtered)
    assert len(res_filtered.trades) == 0

    # Shifting bar 21 to 03:00 UTC (outside London/NY Killzones) blocks entry when use_killzone=1.
    df_off_hours = df.copy()
    df_off_hours["timestamp"] = df_off_hours["timestamp"] - timedelta(hours=11)
    res_off, _, logs_off = run_backtest_from_df(
        df_off_hours, cls, "XAU", "1h", INSTRUMENT_PRESETS["XAU"].default_cost, base_params, close_on_end=True
    )
    assert not any("FVG long score=" in line for line in logs_off)
    assert len(res_off.trades) == 0


def test_adx_regime_dual_strategy_trades_and_loads_from_snapshot() -> None:
    from aulab.strategies.builtin import adx_regime_dual

    discovered = discover_builtin_strategies()
    assert "builtin_adx_regime_dual" in discovered
    loaded_cls = load_strategy_class(inspect.getsource(adx_regime_dual))
    assert loaded_cls.strategy_id == "builtin_adx_regime_dual"

    # Combine an oscillating segment (for Z-score MR) and a strong trend breakout segment (for ADX + Donchian).
    base = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    rows = []
    for i in range(180):
        if i < 110:
            px = 3600.0 + 18.0 * np.sin(i / 3.0)
            open_px = px - 1.0
            close_px = px + (1.0 if np.cos(i / 3.0) >= 0 else -1.0)
        else:
            step = i - 110
            open_px = 3605.0 + step * 3.5
            close_px = open_px + 2.5
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": float(open_px),
                "high": float(max(open_px, close_px) + 1.5),
                "low": float(min(open_px, close_px) - 1.5),
                "close": float(close_px),
                "volume": 200.0,
            }
        )
    bars = pd.DataFrame(rows)
    events: list[dict[str, object]] = []
    res, _, _ = run_backtest_from_df(
        bars,
        loaded_cls,
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        {
            "adx_period": 10,
            "adx_mr_max": 28.0,
            "adx_trend_min": 22.0,
            "di_diff_min": 3.0,
            "ema_period": 20,
            "donchian_period": 12,
            "z_period": 15,
            "z_entry": 1.4,
            "z_exit": 0.2,
            "atr_period": 10,
            "max_hold_bars": 24,
        },
        close_on_end=True,
        signal_events_out=events,
    )
    assert len(events) >= 2
    assert len(res.trades) >= 1


def test_hawkes_exhaustion_strategy_catches_cascade_and_loads_from_snapshot() -> None:
    from aulab.strategies.builtin import hawkes_exhaustion

    discovered = discover_builtin_strategies()
    assert "builtin_hawkes_exhaustion" in discovered
    loaded_cls = load_strategy_class(inspect.getsource(hawkes_exhaustion))
    assert loaded_cls.strategy_id == "builtin_hawkes_exhaustion"

    base = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    rows = []
    # 35 quiet oscillating bars followed by a 3-bar bearish cascade and lower-wick exhaustion rebound.
    for i in range(35):
        c = 3600.0 + (1.0 if i % 2 == 0 else -1.0)
        rows.append(
            {
                "timestamp": base + timedelta(minutes=15 * i),
                "open": c - 0.5,
                "high": c + 1.2,
                "low": c - 1.2,
                "close": c,
                "volume": 120.0,
            }
        )
    cascade = [
        (3599.0, 3600.0, 3585.0, 3586.0),
        (3586.0, 3587.0, 3566.0, 3568.0),
        (3568.0, 3569.0, 3544.0, 3546.0),
        # Exhaustion pinbar: deep lower wick sweep + strong bullish rejection close
        (3546.0, 3553.0, 3530.0, 3552.0),
    ] + [(3552.0 + j * 4.0, 3555.0 + j * 4.0, 3551.0 + j * 4.0, 3555.0 + j * 4.0) for j in range(1, 10)]
    for k, (o, h, l_px, c) in enumerate(cascade):
        rows.append(
            {
                "timestamp": base + timedelta(minutes=15 * (35 + k)),
                "open": o,
                "high": h,
                "low": l_px,
                "close": c,
                "volume": 250.0,
            }
        )

    bars = pd.DataFrame(rows)
    events: list[dict[str, object]] = []
    res, _, logs = run_backtest_from_df(
        bars,
        loaded_cls,
        "XAU",
        "15m",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        {
            "ema_slow": 0,
            "decay_half_life": 4.0,
            "shock_atr": 0.7,
            "intensity_thr": 1.0,
            "cluster_window": 2,
            "wick_ratio": 0.35,
            "swing_lb": 8,
            "atr_period": 10,
            "stop_atr": 1.5,
            "tp_atr": 2.5,
        },
        close_on_end=True,
        signal_events_out=events,
    )
    assert any(e["action"] == "BUY" for e in events)
    assert any("Hawkes bear sweep long" in line for line in logs)
    assert len(res.trades) >= 1


def test_rough_vol_hjb_strategy_triggers_cluster_breakout_and_hjb_exit() -> None:
    from aulab.strategies.builtin import rough_vol_hjb

    discovered = discover_builtin_strategies()
    assert "builtin_rough_vol_hjb" in discovered
    loaded_cls = load_strategy_class(inspect.getsource(rough_vol_hjb))
    assert loaded_cls.strategy_id == "builtin_rough_vol_hjb"

    base = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    rows = []
    # Quiet consolidation followed by a high-volatility breakout cluster, then sideways stall for HJB exit.
    for i in range(42):
        c = 3600.0 + (0.6 if i % 2 == 0 else -0.6)
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": c - 0.3,
                "high": c + 0.8,
                "low": c - 0.8,
                "close": c,
                "volume": 100.0,
            }
        )
    for j in range(6):
        o = 3601.0 + j * 6.0
        c = o + 5.5
        rows.append(
            {
                "timestamp": base + timedelta(hours=42 + j),
                "open": o,
                "high": c + 1.5,
                "low": o - 1.0,
                "close": c,
                "volume": 240.0,
            }
        )
    stall_base = 3636.0
    for k in range(20):
        c = stall_base + (0.5 if k % 2 == 0 else -0.5)
        rows.append(
            {
                "timestamp": base + timedelta(hours=48 + k),
                "open": c - 0.2,
                "high": c + 0.7,
                "low": c - 0.7,
                "close": c,
                "volume": 100.0,
            }
        )

    bars = pd.DataFrame(rows)
    events: list[dict[str, object]] = []
    res, _, logs = run_backtest_from_df(
        bars,
        loaded_cls,
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        {
            "rv_fast": 4,
            "rv_slow": 24,
            "er_period": 10,
            "er_min": 0.30,
            "ema_fast": 8,
            "ema_slow": 20,
            "dc_lb": 10,
            "breakout_vol_ratio": 1.15,
            "atr_period": 10,
            "init_stop_atr": 2.0,
            "init_trail_atr": 3.5,
            "min_trail_atr": 1.0,
            "time_decay_rate": 0.15,
            "max_hold_bars": 12,
            "min_progress_atr": 3.0,
        },
        close_on_end=True,
        signal_events_out=events,
    )
    assert any(e["action"] == "BUY" for e in events)
    assert any("RoughVol breakout long" in line for line in logs)
    assert any("hjb_" in line for line in logs)
    assert len(res.trades) >= 1


def test_kobe_7in1_strategy_three_line_alignment_and_snapshot() -> None:
    from aulab.engine.live_signal import build_live_chart_snapshot
    from aulab.strategies.builtin import kobe_7in1

    discovered = discover_builtin_strategies()
    assert "builtin_kobe_7in1" in discovered
    src = inspect.getsource(kobe_7in1)
    loaded_cls = load_strategy_class(src)
    assert loaded_cls.strategy_id == "builtin_kobe_7in1"
    assert loaded_cls.strategy_name == "小科比7合1"

    base = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    rows = []
    px = 3500.0
    # Flat warmup -> sustained rally (triggers 3-line bullish alignment) -> sustained selloff (triggers 3-line bearish)
    for i in range(130):
        if i < 35:
            delta = 0.4 if i % 2 == 0 else -0.4
        elif i < 82:
            delta = 6.0
        else:
            delta = -6.5
        o = px
        c = px + delta
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": o,
                "high": max(o, c) + 1.5,
                "low": min(o, c) - 1.5,
                "close": c,
                "volume": 100.0,
            }
        )
        px = c

    bars = pd.DataFrame(rows)
    events: list[dict[str, object]] = []
    res, _, logs = run_backtest_from_df(
        bars,
        loaded_cls,
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        close_on_end=True,
        signal_events_out=events,
    )
    assert any(e["action"] == "BUY" for e in events)
    assert any(e["action"] == "SELL" for e in events)
    assert any("机器人v4.1 多" in line for line in logs)
    assert any("机器人v4.1 空" in line for line in logs)
    assert len(res.trades) >= 2

    snap = build_live_chart_snapshot(
        bars,
        strategy_code=src,
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="1h",
        source_timeframe="1h",
        now_utc=base + timedelta(hours=131),
    )
    overlay_names = [o.name for o in snap.overlays]
    assert any("四合1" in n for n in overlay_names)
    assert any("四合2" in n for n in overlay_names)
    assert any("四合3" in n for n in overlay_names)


def test_fourteen_new_gold_alpha_strategies_discover_load_and_trade() -> None:
    """Verify new gold alpha strategies auto-discover, pass AST loading, and trade."""
    discovered = discover_builtin_strategies()
    new_ids = (
        "builtin_london_ny_momentum",
        "builtin_gold_skew_cta",
        "builtin_vortex_vol_expansion",
        "builtin_rolling_vwap_band",
        "builtin_clv_pressure_flow",
        "builtin_adaptive_regime_trend",
        "builtin_session_risk_momentum",
        "builtin_vortex_risk_expansion",
        "builtin_cci_macro_trend",
        "builtin_supertrend_state_break",
        "builtin_awesome_oscillator_trend",
        "builtin_coppock_symmetric_trend",
        "builtin_regression_trend_quality",
        "builtin_dpo_macro_swing",
    )
    for sid in new_ids:
        assert sid in discovered

    # Synthetic 420-bar 1h gold series: warmup chop -> strong uptrend -> sharp reversal downtrend
    base = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    rows = []
    px = 3400.0
    for i in range(420):
        if i < 210:
            delta = 1.2 if (i % 4) in (0, 1) else -1.1
        elif i < 330:
            delta = 4.5 if i % 5 != 0 else -1.5
        else:
            delta = -5.0 if i % 5 != 0 else 1.5
        o = px
        c = px + delta
        hi = max(o, c) + 2.0
        lo = min(o, c) - 2.0
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": o,
                "high": hi,
                "low": lo,
                "close": c,
                "volume": 200.0 + (i % 10) * 15.0,
            }
        )
        px = c
    bars = pd.DataFrame(rows)

    for sid in new_ids:
        cls = discovered[sid]
        mod = inspect.getmodule(cls)
        assert mod is not None
        loaded_cls = load_strategy_class(inspect.getsource(mod))
        assert loaded_cls.strategy_id == sid
        strategy_bars = bars
        if sid == "builtin_awesome_oscillator_trend":
            ao_rows = []
            px = 3400.0
            for i in range(420):
                delta = 5.0 if i < 150 or 180 <= i < 330 else -0.3 if i < 180 else -5.0
                close = px + delta
                ao_rows.append(
                    {
                        "timestamp": base + timedelta(hours=i),
                        "open": px,
                        "high": max(px, close) + 2.0,
                        "low": min(px, close) - 2.0,
                        "close": close,
                        "volume": 200.0,
                    }
                )
                px = close
            strategy_bars = pd.DataFrame(ao_rows)
        elif sid == "builtin_coppock_symmetric_trend":
            coppock_rows = []
            px = 3400.0
            for i in range(420):
                delta = 5.0 if i < 150 or 170 <= i < 330 else -1.0 if i < 170 else -5.0
                close = px + delta
                coppock_rows.append(
                    {
                        "timestamp": base + timedelta(hours=i),
                        "open": px,
                        "high": max(px, close) + 2.0,
                        "low": min(px, close) - 2.0,
                        "close": close,
                        "volume": 200.0,
                    }
                )
                px = close
            strategy_bars = pd.DataFrame(coppock_rows)
        events: list[dict[str, object]] = []
        res, _, _ = run_backtest_from_df(
            strategy_bars,
            loaded_cls,
            "XAU",
            "1h",
            INSTRUMENT_PRESETS["XAU"].default_cost,
            close_on_end=True,
            signal_events_out=events,
        )
        assert len(events) >= 1, f"{sid} emitted no signals"
        assert len(res.trades) >= 1, f"{sid} produced no trades"


def test_dynamic_margin_rate_does_not_distort_open_bar_equity_or_drawdown() -> None:
    """In margin_mode='rate', open-bar equity must equal initial_capital + exact mark-to-market PnL."""

    class LongOnceStrategy(BaseGoldStrategy):
        def on_bar(self) -> None:
            bar_idx = len(self.data)
            if bar_idx == 1:
                self.open_long(size=1)
            elif bar_idx == 3:
                self.close_position("exit")

    class ShortOnceStrategy(BaseGoldStrategy):
        def on_bar(self) -> None:
            bar_idx = len(self.data)
            if bar_idx == 1:
                self.open_short(size=1)
            elif bar_idx == 3:
                self.close_position("exit")

    base = datetime(2026, 6, 1, 1, 0, tzinfo=UTC)
    prices = [2000.0, 2000.0, 2200.0, 2200.0, 2200.0]
    bars = pd.DataFrame(
        [
            {
                "timestamp": base + timedelta(hours=i),
                "open": p,
                "high": p,
                "low": p,
                "close": p,
                "volume": 100.0,
            }
            for i, p in enumerate(prices)
        ]
    )
    cost = TradingCostModel(
        initial_capital=100_000.0,
        contract_size=100.0,
        margin_mode="rate",
        margin_rate=0.10,
        commission_mode="per_lot",
        commission_value=0.0,
        slippage_mode="bps",
        slippage_value=0.0,
    )

    long_res, _, _ = run_backtest_from_df(bars, LongOnceStrategy, "GC", "1h", cost)
    # Bar 0: 100k, Bar 1 (filled @2000): 100k, Bar 2 (close 2200): 120k (NOT 122k!), Bar 3..4: 120k
    assert [pt.equity for pt in long_res.equity_curve] == [100000.0, 100000.0, 120000.0, 120000.0, 120000.0]
    assert long_res.metrics.max_drawdown_abs == 0.0
    assert long_res.metrics.final_equity == 120000.0

    short_res, _, _ = run_backtest_from_df(bars, ShortOnceStrategy, "GC", "1h", cost)
    # Bar 2 (close 2200): 80k (NOT 82k!), Bar 3..4: 80k
    assert [pt.equity for pt in short_res.equity_curve] == [100000.0, 100000.0, 80000.0, 80000.0, 80000.0]
    assert short_res.metrics.max_drawdown_abs == 20000.0
    assert short_res.metrics.final_equity == 80000.0


def test_sortino_uses_total_days_denominator_and_cagr_is_bounded() -> None:
    from aulab.engine.runner import _compute_metrics

    cost = INSTRUMENT_PRESETS["XAU"].default_cost
    base = datetime(2026, 6, 1, 14, 0, tzinfo=UTC)
    # 19 positive days (+1%/day) and 1 negative day (-0.5%) -> total N=20 daily returns.
    eq = 100_000.0
    points = []
    for d in range(20):
        ret = -0.005 if d == 10 else 0.01
        eq *= 1.0 + ret
        points.append((base + timedelta(days=d), eq, eq))

    metrics, _ = _compute_metrics(points, [], [], cost, "XAU", "1d")
    assert metrics.sortino_ratio is not None
    # With N=20, target downside dev = sqrt((0.005^2) / 20) ~= 0.001118 -> Sortino >> 50.
    # The old buggy formula divided by len(downside)=1 -> d_std = 0.005 -> Sortino ~= 29.
    assert metrics.sortino_ratio > 100.0

    # 1-day +50% run must not overflow annualized_return_pct.
    short_pts = [(base, 100_000.0, 100_000.0), (base + timedelta(hours=4), 150_000.0, 150_000.0)]
    short_m, _ = _compute_metrics(short_pts, [], [], cost, "XAU", "1h")
    assert np.isfinite(short_m.annualized_return_pct)
    assert short_m.annualized_return_pct <= 100_000.0


def test_reversal_margin_guard_closes_instead_of_trapping_position() -> None:
    """When equity drops below reverse margin, open_short must close the existing long rather than fail."""

    class ReverseAfterDropStrategy(BaseGoldStrategy):
        def on_bar(self) -> None:
            idx = len(self.data)
            if idx == 1:
                self.open_long(size=2)
            elif idx == 3:
                self.open_short(size=2)

    base = datetime(2026, 6, 1, 1, 0, tzinfo=UTC)
    # Entry @4000 (2 lots, mult=100, mr=0.1 -> margin=80k on 100k cap).
    # Drop to 3650 -> PnL = 2 * (-350) * 100 = -70k -> equity = 30k (< 36.5k needed for 1 lot!).
    prices = [4000.0, 4000.0, 3650.0, 3650.0, 3500.0]
    bars = pd.DataFrame(
        [
            {
                "timestamp": base + timedelta(hours=i),
                "open": p,
                "high": p,
                "low": p,
                "close": p,
                "volume": 100.0,
            }
            for i, p in enumerate(prices)
        ]
    )
    cost = TradingCostModel(
        initial_capital=100_000.0,
        contract_size=100.0,
        margin_mode="rate",
        margin_rate=0.10,
        commission_mode="per_lot",
        commission_value=0.0,
        slippage_mode="bps",
        slippage_value=0.0,
    )
    res, _, logs = run_backtest_from_df(bars, ReverseAfterDropStrategy, "GC", "1h", cost)
    # Must have closed the +2 long @3650 (preserving $30k equity instead of holding to $3500 and wiping out).
    assert not any("Order Margin" in line for line in logs)
    assert any("margin_insufficient_reverse_close" in line for line in logs)
    assert len(res.trades) == 1
    assert res.metrics.final_equity == 30_000.0


def test_atr_unit_size_caps_by_available_margin() -> None:
    """Low-ATR bars must not request more lots than account margin can afford."""

    class LowAtrSizeStrategy(BaseGoldStrategy):
        def on_bar(self) -> None:
            if len(self.data) == 1:
                # Tiny ATR=1.0 with 1% risk on $100k (mult=10) would want 100 lots (margin $200k > $100k).
                lots = self.atr_unit_size(atr=1.0, risk_pct=1.0)
                self.open_long(size=lots)

    base = datetime(2026, 6, 1, 1, 0, tzinfo=UTC)
    bars = pd.DataFrame(
        [
            {
                "timestamp": base + timedelta(hours=i),
                "open": 4000.0,
                "high": 4001.0,
                "low": 3999.0,
                "close": 4000.0,
                "volume": 100.0,
            }
            for i in range(5)
        ]
    )
    cost = TradingCostModel(
        initial_capital=100_000.0,
        contract_size=10.0,
        margin_mode="rate",
        margin_rate=0.05,  # 1 lot = $2,000 margin -> max affordable = floor(95k / 2k) = 47 lots
        commission_mode="per_lot",
        commission_value=0.0,
        slippage_mode="bps",
        slippage_value=0.0,
    )
    res, _, logs = run_backtest_from_df(bars, LowAtrSizeStrategy, "XAU", "1h", cost, close_on_end=True)
    assert not any("Order Margin" in line for line in logs)
    assert len(res.executions) == 2
    assert res.executions[0].size == 47.0


def test_range_filter_pullback_strategy_sandbox_and_execution() -> None:
    """Professionally refactored Range Filter Pullback strategy passes sandbox, executes, and leaves Kobe7in1 intact."""
    from aulab.strategies.builtin import range_filter_pullback

    discovered = discover_builtin_strategies()
    assert "builtin_kobe_7in1" in discovered
    assert "builtin_range_filter_pullback" in discovered

    code = inspect.getsource(range_filter_pullback)
    loaded_cls = load_strategy_class(code)
    assert loaded_cls.strategy_id == "builtin_range_filter_pullback"

    # Build a synthetic trending + periodic pullback series so pullback-bounce triggers cleanly.
    base = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    rows = []
    px = 3200.0
    for i in range(420):
        # Smooth upward trend with shallow dip-and-bounce every 20 bars, then downward phase.
        if i < 280:
            if i % 20 == 12:
                o, lo, c, h = px, px - 22.0, px + 4.0, px + 6.0
            else:
                o, c = px, px + 2.5
                lo, h = min(o, c) - 3.0, max(o, c) + 3.0
        else:
            if i % 20 == 12:
                o, h, c, lo = px, px + 22.0, px - 4.0, px - 6.0
            else:
                o, c = px, px - 3.0
                lo, h = min(o, c) - 3.0, max(o, c) + 3.0
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 200.0,
            }
        )
        px = c

    df = pd.DataFrame(rows)
    res, _, logs = run_backtest_from_df(
        df,
        loaded_cls,
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        close_on_end=True,
    )
    assert not any("Order Margin" in line for line in logs)
    assert len(res.trades) >= 1


def test_weekly_twap_retest_strategy_sandbox_and_execution() -> None:
    """Weekly TWAP Retest passes sandbox, works across instruments, and executes clean retest trades."""
    from aulab.strategies.builtin import weekly_twap_retest

    discovered = discover_builtin_strategies()
    assert "builtin_weekly_twap_retest" in discovered

    code = inspect.getsource(weekly_twap_retest)
    loaded_cls = load_strategy_class(code)
    assert loaded_cls.strategy_id == "builtin_weekly_twap_retest"

    # Build 3 full trading weeks of 1h bars: Week 1 ~3200, Week 2 trending up ~3260 with mid-week dip retests.
    base = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)  # Monday
    rows = []
    px = 3200.0
    for i in range(420):
        day_idx = i // 24
        if day_idx < 5:
            o, c = px, px + 0.2
            lo, h = min(o, c) - 2.0, max(o, c) + 2.0
        elif day_idx < 12:
            if i % 16 == 8:
                o, lo, c, h = px, px - 25.0, px + 5.0, px + 7.0
            else:
                o, c = px, px + 2.0
                lo, h = min(o, c) - 2.5, max(o, c) + 2.5
        else:
            if i % 16 == 8:
                o, h, c, lo = px, px + 25.0, px - 5.0, px - 7.0
            else:
                o, c = px, px - 2.5
                lo, h = min(o, c) - 2.5, max(o, c) + 2.5
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 0.0,  # Must work cleanly on zero-volume OTC feeds too
            }
        )
        px = c

    df = pd.DataFrame(rows)
    res, _, logs = run_backtest_from_df(
        df,
        loaded_cls,
        "XAU",
        "1h",
        INSTRUMENT_PRESETS["XAU"].default_cost,
        close_on_end=True,
    )
    assert not any("Order Margin" in line for line in logs)
    assert len(res.trades) >= 1


def test_tv_mining_cohort_12_builtin_strategies_sandbox_zero_volume_and_overlays() -> None:
    """All 12 promoted TV-mining builtin strategies pass AST sandbox, zero-volume backtest, and LiveChart overlays."""
    from aulab.engine.live_signal import build_live_chart_snapshot

    expected_ids = (
        "builtin_dorsey_rvi_donchian",
        "builtin_atr_ratio_bulge",
        "builtin_swingarm_fib_pullback",
        "builtin_robust_mad_channel",
        "builtin_chop_donchian",
        "builtin_dorsey_mass_index",
        "builtin_wavetrend_pullback",
        "builtin_madrid_ribbon_pullback",
        "builtin_demark_rei_retest",
        "builtin_cci100_regime_hook",
        "builtin_variance_ratio_donchian",
        "builtin_runs_test_donchian",
    )
    discovered = discover_builtin_strategies()
    for sid in expected_ids:
        assert sid in discovered, f"Missing promoted builtin strategy {sid}"

    # Deterministic 320-bar zero-volume dataset covering consolidation -> uptrend -> pullback -> downtrend.
    base = datetime(2026, 2, 2, 0, 0, tzinfo=UTC)
    rows = []
    px = 3400.0
    for i in range(320):
        if i < 60:
            delta = 1.2 if i % 2 == 0 else -1.1
            spread = 3.0
        elif i < 190:
            delta = -6.0 if i % 15 == 10 else 4.2
            spread = 11.0 if i % 15 == 10 else 4.5
        else:
            delta = 6.0 if i % 15 == 10 else -4.5
            spread = 11.0 if i % 15 == 10 else 4.5
        o = px
        c = px + delta
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "open": o,
                "high": max(o, c) + spread,
                "low": min(o, c) - spread,
                "close": c,
                "volume": 0.0,
            }
        )
        px = c
    df = pd.DataFrame(rows)

    for sid in expected_ids:
        cls = discovered[sid]
        mod = inspect.getmodule(cls)
        assert mod is not None
        code = inspect.getsource(mod)
        loaded_cls = load_strategy_class(code)
        assert loaded_cls.strategy_id == sid

        res, _, logs = run_backtest_from_df(
            df,
            loaded_cls,
            "XAU",
            "1h",
            INSTRUMENT_PRESETS["XAU"].default_cost,
            close_on_end=True,
        )
        assert not any("Order Margin" in line for line in logs), f"{sid} hit margin error"
        assert res.metrics is not None

        snap = build_live_chart_snapshot(
            raw_df=df,
            strategy_code=code,
            instrument="XAU",
            contract="XAUUSD.OTC",
            timeframe="1h",
            source_timeframe="1h",
            now_utc=base + timedelta(hours=321),
        )
        assert len(snap.overlays) >= 1, f"{sid} produced no LiveChart overlays"
