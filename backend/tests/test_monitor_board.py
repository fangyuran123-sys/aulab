"""Deterministic unit tests for the 4x4 Monitor Homepage engine and market synthesis."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd

from aulab.domain import (
    INSTRUMENT_PRESETS,
    LeaderboardEntry,
    MonitorScoutItem,
    MonitorTileItem,
    PerformanceMetrics,
)
from aulab.engine.monitor_board import (
    _apply_family_dedup,
    build_market_summary,
    build_monitor_board,
    clear_monitor_cache,
    select_monitored_entries,
)


def _make_entry(
    strategy_id: str,
    name: str,
    sharpe: float,
    ret_pct: float,
    mdd_pct: float,
    pf: float = 1.5,
    timeframe: str = "1h",
) -> LeaderboardEntry:
    now = datetime.now(UTC)
    return LeaderboardEntry(
        entry_id=f"arena:{strategy_id}",
        source_type="arena",
        label=name,
        strategy_id=strategy_id,
        strategy_name=name,
        instrument="XAU",
        datasource_id="xau-market-1m",
        contract="XAUUSD.OTC",
        timeframe=timeframe,
        start_time=now - timedelta(days=365),
        end_time=now,
        params={},
        cost=INSTRUMENT_PRESETS["XAU"].default_cost,
        metrics=PerformanceMetrics(
            currency="USD",
            initial_capital=100_000.0,
            final_equity=100_000.0 * (1 + ret_pct / 100.0),
            total_return_pct=ret_pct,
            annualized_return_pct=ret_pct / 3.0,
            max_drawdown_pct=mdd_pct,
            max_drawdown_abs=100_000.0 * mdd_pct / 100.0,
            max_drawdown_duration_bars=24,
            sharpe_ratio=sharpe,
            win_rate_pct=42.0,
            profit_factor=pf,
            total_trades=120,
            avg_trade_pnl=50.0,
            avg_bars_held=12.0,
            total_commission=200.0,
        ),
    )


def _synthetic_trending_1h_bars(n: int = 360) -> pd.DataFrame:
    """Create a realistic trending XAUUSD 1h DataFrame ending 10 minutes ago."""
    end_ts = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    times = [end_ts - timedelta(hours=n - 1 - i) for i in range(n)]
    rng = np.random.default_rng(42)
    # Build gentle oscillation followed by a clear upward trend so strategies trigger cleanly
    base = 3500.0 + np.linspace(0.0, 220.0, n) + 18.0 * np.sin(np.linspace(0.0, 14.0, n))
    noise = rng.normal(0.0, 3.0, n)
    closes = base + noise
    opens = np.concatenate(([closes[0]], closes[:-1]))
    highs = np.maximum(opens, closes) + rng.uniform(2.0, 8.0, n)
    lows = np.minimum(opens, closes) - rng.uniform(2.0, 8.0, n)
    return pd.DataFrame(
        {
            "timestamp": pd.to_datetime(times, utc=True),
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": np.full(n, 500.0),
            "contract": ["XAUUSD.OTC"] * n,
        }
    )


def test_select_monitored_entries_filters_sa_and_unlimited() -> None:
    entries = [
        _make_entry(f"s_{i}", f"Strat {i}", sharpe=0.95 - i * 0.02, ret_pct=100 - i * 2, mdd_pct=12.0, pf=1.6)
        for i in range(25)
    ] + [
        _make_entry("bad_neg", "Losing Strat", sharpe=-0.4, ret_pct=-15.0, mdd_pct=30.0, pf=0.7),
        _make_entry("weak_low", "Weak Strat", sharpe=0.1, ret_pct=2.0, mdd_pct=15.0, pf=1.02),
    ]

    # Unlimited default returns ALL qualifying S/A strategies (can exceed 16)
    picked_all = select_monitored_entries(entries, min_tier="A")
    assert len(picked_all) >= 12
    assert all(tier in ("S", "A") for _rk, tier, _sc, _rm, _pin, _e in picked_all)
    picked_ids = {e.strategy_id for *_, e in picked_all}
    assert "bad_neg" not in picked_ids
    assert "weak_low" not in picked_ids

    # Pinned lower-tier strategy is appended with pinned=True
    picked_pinned = select_monitored_entries(entries, min_tier="A", include_ids=["weak_low"])
    assert any(e.strategy_id == "weak_low" and pin is True and tier == "C" for _rk, tier, _sc, _rm, pin, e in picked_pinned)

    # min_tier="B" includes B-tier strategies as well
    picked_b = select_monitored_entries(entries, min_tier="B")
    assert len(picked_b) > len(picked_all)
    assert all(tier in ("S", "A", "B") for _rk, tier, _sc, _rm, _pin, _e in picked_b)

    # Optional explicit cap still works
    picked_cap = select_monitored_entries(entries, min_tier="A", max_items=5)
    assert len(picked_cap) == 5
    scores = [sc for _rk, _t, sc, _rm, _pin, _e in picked_all]
    assert scores == sorted(scores, reverse=True)


def test_build_monitor_board_and_cache_refresh() -> None:
    clear_monitor_cache()
    df = _synthetic_trending_1h_bars(360)
    entries = [
        _make_entry("builtin_awesome_oscillator_trend", "AO 零轴动量", 0.90, 86.7, 17.7, 1.39),
        _make_entry("builtin_adaptive_regime_trend", "KAMA 宏观", 0.88, 125.1, 16.4, 1.39),
        _make_entry("builtin_smc_sweep", "SMC 流动性扫荡", 0.83, 28.1, 5.0, 1.99),
        _make_entry("builtin_supertrend_state_break", "Supertrend 突破", 0.73, 61.1, 21.6, 1.32),
        _make_entry("builtin_bollinger_reversion", "布林回归(对照)", -0.5, -20.0, 30.0, 0.8),
    ]

    board1 = build_monitor_board(
        raw_df=df,
        datasource_id="xau-test-1h",
        instrument="XAU",
        contract="XAUUSD.OTC",
        source_timeframe="1h",
        leaderboard_entries=entries,
        arena_id="arena-test-1",
        min_tier="A",
        max_items=16,
        ea_strategy_ids={"builtin_awesome_oscillator_trend", "builtin_smc_sweep"},
    )
    assert board1.cached is False
    assert len(board1.tiles) >= 3
    assert board1.summary.total_count == len(board1.tiles)
    assert (
        board1.summary.long_count + board1.summary.short_count + board1.summary.flat_count
        == board1.summary.total_count
    )
    assert -100.0 <= board1.summary.weighted_consensus <= 100.0
    assert len(board1.summary.archetypes) >= 2
    assert len(board1.summary.takeaways) >= 1

    # Second call with identical closed bar should hit cache and update live price/PnL
    df_bump = df.copy()
    df_bump.loc[df_bump.index[-1], "close"] = float(df["close"].iloc[-1]) + 10.0
    board2 = build_monitor_board(
        raw_df=df_bump,
        datasource_id="xau-test-1h",
        instrument="XAU",
        contract="XAUUSD.OTC",
        source_timeframe="1h",
        leaderboard_entries=entries,
        arena_id="arena-test-1",
        min_tier="A",
        max_items=16,
    )
    assert board2.cached is True
    assert round(board2.last_price - board1.last_price, 2) == 10.0


def test_build_market_summary_detects_strong_bull_and_divergence() -> None:
    tiles = [
        MonitorTileItem(
            rank=1,
            tier="S",
            composite_score=92.0,
            strategy_id="builtin_awesome_oscillator_trend",
            strategy_name="AO 零轴动量",
            archetype="macro_trend",
            archetype_label="宏观趋势派",
            timeframe="1h",
            sharpe=0.9,
            total_return_pct=86.7,
            max_drawdown_pct=17.7,
            ret_mdd=4.9,
            position_state="LONG",
            entry_price=3680.0,
            unrealized_pts=30.0,
            unrealized_pct=0.82,
            bars_held=6,
            suggested_sl=3645.0,
            has_ea=True,
        ),
        MonitorTileItem(
            rank=2,
            tier="S",
            composite_score=89.0,
            strategy_id="builtin_adaptive_regime_trend",
            strategy_name="KAMA 宏观",
            archetype="macro_trend",
            archetype_label="宏观趋势派",
            timeframe="1h",
            sharpe=0.88,
            total_return_pct=125.1,
            max_drawdown_pct=16.4,
            ret_mdd=7.6,
            position_state="LONG",
            entry_price=3690.0,
            unrealized_pts=20.0,
            unrealized_pct=0.54,
            bars_held=4,
            suggested_sl=3655.0,
            has_ea=True,
        ),
        MonitorTileItem(
            rank=3,
            tier="A",
            composite_score=74.0,
            strategy_id="builtin_smc_sweep",
            strategy_name="SMC 流动性扫荡",
            archetype="liquidity_sweep",
            archetype_label="微观扫损 / 流动性派",
            timeframe="1h",
            sharpe=0.83,
            total_return_pct=28.1,
            max_drawdown_pct=5.0,
            ret_mdd=5.6,
            position_state="FLAT",
            has_ea=True,
        ),
    ]
    summary = build_market_summary(tiles, [], last_price=3710.0)
    assert summary.regime_code == "STRONG_BULL"
    assert summary.crowding_level == "FRESH"
    assert summary.profitable_count == 2
    assert summary.long_sl_cluster is not None
    assert summary.long_sl_cluster.count == 2
    assert any("流派提示" in line for line in summary.takeaways)

    # Dual-frequency early pullback warning when 1h is strongly bullish but 15m/30m scouts flip short
    scouts = [
        MonitorScoutItem(
            strategy_id="builtin_intraday_breakout_atr",
            strategy_name="日内突破",
            short_label="日内突破",
            timeframe="15m",
            position_state="SHORT",
            entry_price=3715.0,
            unrealized_pts=5.0,
            bars_held=2,
        ),
        MonitorScoutItem(
            strategy_id="builtin_hawkes_exhaustion",
            strategy_name="Hawkes",
            short_label="Hawkes 扫损",
            timeframe="15m",
            position_state="SHORT",
            entry_price=3718.0,
            unrealized_pts=8.0,
            bars_held=1,
            is_fresh_signal=True,
        ),
        MonitorScoutItem(
            strategy_id="builtin_smc_sweep",
            strategy_name="SMC",
            short_label="SMC 扫荡",
            timeframe="15m",
            position_state="FLAT",
        ),
    ]
    summary_warn = build_market_summary(tiles, [], last_price=3710.0, scouts=scouts, scouts_available=True)
    assert summary_warn.short_term_radar is not None
    assert summary_warn.short_term_radar.alignment_code == "EARLY_PULLBACK"
    assert summary_warn.short_term_radar.short_count == 2


def test_family_dedup_equalizes_votes_reorders_siblings_and_attaches_risk_alerts() -> None:
    def _tile(sid: str, name: str, rank: int, score: float, state: str) -> MonitorTileItem:
        return MonitorTileItem(
            rank=rank,
            tier="S",
            composite_score=score,
            strategy_id=sid,
            strategy_name=name,
            archetype="macro_trend",
            archetype_label="宏观趋势派",
            timeframe="1h",
            sharpe=1.0,
            total_return_pct=100.0,
            max_drawdown_pct=10.0,
            ret_mdd=10.0,
            position_state=state,  # type: ignore[arg-type]
        )

    # 5 isomorphic IAR clones all LONG + 1 independent strategy FLAT (equal score=80.0).
    # Without dedup: 5/6 LONG -> +83.3 (STRONG_BULL).
    # With dedup: family counts as 1 vote vs 1 independent FLAT -> +50.0 (BULL_BIAS).
    raw_tiles = [
        _tile("builtin_chande_qstick_trend", "Qstick", 1, 80.0, "LONG"),
        _tile("builtin_bop_vr4_commitment", "BOP", 2, 80.0, "LONG"),
        _tile("builtin_clv_tr_drift", "CLV", 3, 80.0, "LONG"),
        _tile("builtin_ehlers_rvi_vigor", "RVI", 4, 80.0, "LONG"),
        _tile("builtin_vr4_tr_drift", "VR4", 5, 80.0, "LONG"),
        _tile("builtin_range_filter_pullback", "Range Filter", 6, 80.0, "FLAT"),
    ]
    deduped = _apply_family_dedup(raw_tiles)

    # Primary + independent stay ahead of the 4 sibling clones
    assert [t.strategy_id for t in deduped[:2]] == [
        "builtin_chande_qstick_trend",
        "builtin_range_filter_pullback",
    ]
    assert deduped[0].family_role == "PRIMARY"
    assert deduped[0].vote_weight == 0.2
    assert all(t.family_role == "SIBLING" and t.vote_weight == 0.2 for t in deduped[2:])

    summary = build_market_summary(
        deduped,
        [],
        last_price=3770.0,
        now_utc=datetime(2026, 12, 4, 13, 25, tzinfo=UTC),  # First Friday NFP window
        instrument="XAU",
    )
    assert summary.weighted_consensus == 50.0
    assert summary.regime_code == "BULL_BIAS"
    assert summary.family_dedup_count == 4
    assert summary.effective_strategy_count == 2
    assert any("同构降权" in line for line in summary.takeaways)
    assert [a.code for a in summary.risk_alerts] == ["US_NFP"]
