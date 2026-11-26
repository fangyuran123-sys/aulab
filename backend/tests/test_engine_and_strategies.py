"""Deterministic tests for Next-Bar Open execution, margin/costs, AST checks, and builtin strategies."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from aulab.domain import INSTRUMENT_PRESETS, TradingCostModel
from aulab.engine.runner import (
    StrategyValidationError,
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
    assert abs(res_closed.metrics.realized_pnl - (res_closed.metrics.final_equity - cost.initial_capital)) < 0.05
