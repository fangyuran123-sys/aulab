"""Monitor Homepage engine: batch-evaluate top S/A strategies and synthesize market consensus."""

from __future__ import annotations

import hashlib
import threading
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

import numpy as np
import pandas as pd

from aulab.data.macro_calendar import evaluate_macro_guard
from aulab.data.session import (
    TIMEFRAME_MINUTES,
    assign_trading_day,
    ensure_utc,
    is_monday_open_blackout,
    resample_bars,
)
from aulab.domain import (
    INSTRUMENT_PRESETS,
    InstrumentCode,
    LeaderboardEntry,
    MacroGuardLevel,
    MonitorArchetypeSummary,
    MonitorBoardResponse,
    MonitorMarketSummary,
    MonitorPriceCluster,
    MonitorScoutItem,
    MonitorShortTermRadar,
    MonitorTileItem,
    MonitorTransitionEvent,
    TradingCostModel,
)
from aulab.engine.live_signal import _extract_overlays_and_hints, _wilder_atr
from aulab.engine.runner import load_strategy_class, run_backtest_from_df
from aulab.strategies.builtin import BUILTIN_STRATEGIES

# Heterogeneous strategy archetype taxonomy for right-side consensus breakdown.
_ARCHETYPE_META: dict[str, tuple[str, int]] = {
    "macro_trend": ("宏观趋势派", 1),
    "liquidity_sweep": ("微观扫损 / 流动性派", 2),
    "vol_breakout": ("波动率 / 通道突破派", 3),
    "regime_switch": ("状态切换 / 偏度派", 4),
    "session_momentum": ("时段动量派", 5),
}

_STRATEGY_ARCHETYPE_MAP: dict[str, str] = {
    "builtin_coppock_symmetric_trend": "macro_trend",
    "builtin_dpo_macro_swing": "macro_trend",
    "builtin_regression_trend_quality": "macro_trend",
    "builtin_awesome_oscillator_trend": "macro_trend",
    "builtin_adaptive_regime_trend": "macro_trend",
    "builtin_kama_chandelier": "macro_trend",
    "builtin_supertrend_state_break": "macro_trend",
    "builtin_cci_macro_trend": "macro_trend",
    "builtin_llt_trend": "macro_trend",
    "builtin_dual_ma_ema200": "macro_trend",
    "builtin_dual_ma_atr": "macro_trend",
    "builtin_dual_ma_chandelier": "macro_trend",
    "builtin_dual_ma_chandelier_reentry": "macro_trend",
    "builtin_dual_ma_split_exit": "macro_trend",
    "builtin_kobe_7in1": "macro_trend",
    "builtin_wavetrend_pullback": "macro_trend",
    "builtin_madrid_ribbon_pullback": "macro_trend",
    "builtin_range_filter_pullback": "liquidity_sweep",
    "builtin_swingarm_fib_pullback": "liquidity_sweep",
    "builtin_smc_sweep": "liquidity_sweep",
    "builtin_hawkes_exhaustion": "liquidity_sweep",
    "builtin_chan_zhongshu": "liquidity_sweep",
    "builtin_clv_pressure_flow": "liquidity_sweep",
    "builtin_rsrs_keltner_dual": "vol_breakout",
    "builtin_rsrs_timing": "vol_breakout",
    "builtin_keltner_breakout": "vol_breakout",
    "builtin_vortex_risk_expansion": "vol_breakout",
    "builtin_vortex_vol_expansion": "vol_breakout",
    "builtin_rolling_vwap_band": "vol_breakout",
    "builtin_weekly_twap_retest": "vol_breakout",
    "builtin_dorsey_rvi_donchian": "vol_breakout",
    "builtin_robust_mad_channel": "vol_breakout",
    "builtin_chop_donchian": "vol_breakout",
    "builtin_turtle_breakout": "vol_breakout",
    "builtin_adx_regime_dual": "regime_switch",
    "builtin_kalman_hurst_regime": "regime_switch",
    "builtin_gold_skew_cta": "regime_switch",
    "builtin_rough_vol_hjb": "regime_switch",
    "builtin_rsi_bb_reversion": "regime_switch",
    "builtin_bollinger_reversion": "regime_switch",
    "builtin_safe_martingale": "regime_switch",
    "builtin_atr_ratio_bulge": "regime_switch",
    "builtin_dorsey_mass_index": "regime_switch",
    "builtin_demark_rei_retest": "regime_switch",
    "builtin_cci100_regime_hook": "regime_switch",
    "builtin_variance_ratio_donchian": "regime_switch",
    "builtin_runs_test_donchian": "regime_switch",
    "builtin_chande_qstick_trend": "liquidity_sweep",
    "builtin_monthly_open_week_ib": "session_momentum",
    "builtin_soldiers_elder_power": "liquidity_sweep",
    "builtin_clv_tr_drift": "liquidity_sweep",
    "builtin_tr_drift_parabolic_sar": "vol_breakout",
    "builtin_vr4_tr_drift": "regime_switch",
    "builtin_calm_atr_qstick": "regime_switch",
    "builtin_supertrend_iar_trend": "macro_trend",
    "builtin_bop_vr4_commitment": "regime_switch",
    "builtin_ehlers_rvi_vigor": "macro_trend",
    "builtin_first2h_ib_clv_st": "session_momentum",
    "builtin_contango_tr_drift_chand": "vol_breakout",
    "builtin_contango_tr_drift_st": "vol_breakout",
    "builtin_calm_l1_median_st": "regime_switch",
    "builtin_mtf_6h_calm_qstick_st": "macro_trend",
    "builtin_mtf_6h_stoch_lock_st": "macro_trend",
    "builtin_mtf_8h_ehlers_rvi_sar": "macro_trend",
    "builtin_mtf_8h_contango_qstick_st": "vol_breakout",
    "builtin_mtf_12h_dual_clv_wicksar": "macro_trend",
    "builtin_mtf_1d_wick_sar": "macro_trend",
    "builtin_mtf_1d_dual_clv_wicksar": "macro_trend",
    "builtin_session_risk_momentum": "session_momentum",
    "builtin_london_ny_momentum": "session_momentum",
    "builtin_intraday_breakout_atr": "session_momentum",
    "builtin_intraday_orb": "session_momentum",
    "builtin_intraday_breakout": "session_momentum",
}

# Strategies sharing an identical execution skeleton (entry/exit/risk frame) are grouped
# into one family so sibling clones cannot inflate consensus or crowd the top rows.
_STRATEGY_FAMILY_MAP: dict[str, tuple[str, str]] = {
    "builtin_chande_qstick_trend": ("iar_sma48_chandelier", "OHLC 动能·IAR 吊灯族"),
    "builtin_bop_vr4_commitment": ("iar_sma48_chandelier", "OHLC 动能·IAR 吊灯族"),
    "builtin_clv_tr_drift": ("iar_sma48_chandelier", "OHLC 动能·IAR 吊灯族"),
    "builtin_ehlers_rvi_vigor": ("iar_sma48_chandelier", "OHLC 动能·IAR 吊灯族"),
    "builtin_vr4_tr_drift": ("iar_sma48_chandelier", "OHLC 动能·IAR 吊灯族"),
    "builtin_calm_atr_qstick": ("iar_sma48_chandelier", "OHLC 动能·IAR 吊灯族"),
    "builtin_contango_tr_drift_chand": ("contango_tr_drift_family", "波动率升水·TR漂移族"),
    "builtin_contango_tr_drift_st": ("contango_tr_drift_family", "波动率升水·TR漂移族"),
    "builtin_mtf_1d_wick_sar": ("mtf_daily_wicksar_family", "1d 影线抛物线族"),
    "builtin_mtf_1d_dual_clv_wicksar": ("mtf_daily_wicksar_family", "1d 影线抛物线族"),
    "builtin_adaptive_regime_trend": ("kama_chandelier_family", "KAMA 自适应趋势族"),
    "builtin_kama_chandelier": ("kama_chandelier_family", "KAMA 自适应趋势族"),
    "builtin_session_risk_momentum": ("eu_us_session_family", "欧美时段突破族"),
    "builtin_london_ny_momentum": ("eu_us_session_family", "欧美时段突破族"),
}


# Flagship 5-leg production core pool & their WF-ERC stressed risk-parity target weights (%).
_CORE5_WEIGHTS_PCT: dict[str, float] = {
    "builtin_london_ny_momentum": 25.5,
    "builtin_first2h_ib_clv_st": 24.3,
    "builtin_soldiers_elder_power": 19.5,
    "builtin_chande_qstick_trend": 15.8,
    "builtin_range_filter_pullback": 14.9,
}


def _annotate_tile_chase_guard(
    tile: MonitorTileItem,
    last_price: float,
    atr_value: float,
    macro_guard_level: MacroGuardLevel,
) -> MonitorTileItem:
    """Compute real-time anti-chase status, ATR drift, and SL distance for one monitor tile."""
    is_core5 = tile.strategy_id in _CORE5_WEIGHTS_PCT
    core5_w = _CORE5_WEIGHTS_PCT.get(tile.strategy_id)

    if tile.position_state == "FLAT" or tile.entry_price is None or tile.entry_price <= 0:
        return tile.model_copy(
            update={
                "is_core5": is_core5,
                "core5_weight_pct": core5_w,
                "drift_atr": None,
                "sl_distance_pts": None,
                "sl_distance_atr": None,
                "chase_status": "FLAT",
                "chase_label": "空仓待机",
                "chase_reason": "",
            }
        )

    sign = 1.0 if tile.position_state == "LONG" else -1.0
    u_pts = round(sign * (last_price - tile.entry_price), 2)
    u_pct = round((u_pts / tile.entry_price) * 100.0, 2)
    safe_atr = atr_value if atr_value > 1e-6 else 0.0
    drift_atr = round(u_pts / safe_atr, 2) if safe_atr > 0 else None

    sl_dist_pts: float | None = None
    sl_dist_atr: float | None = None
    if tile.suggested_sl is not None:
        sl_dist_pts = round(sign * (last_price - tile.suggested_sl), 2)
        if safe_atr > 0:
            sl_dist_atr = round(sl_dist_pts / safe_atr, 2)

    if macro_guard_level == "RED":
        chase_status = "MACRO_BLOCKED"
        chase_label = "红灯禁追"
        chase_reason = "高危宏观数据红灯窗口，禁止手动新开仓或追单"
    elif tile.bars_held <= 2 and (drift_atr is None or abs(drift_atr) <= 0.65):
        chase_status = "FRESH_ENTRY"
        if macro_guard_level == "YELLOW":
            chase_label = "黄灯轻仓"
            chase_reason = (
                f"刚触发 {tile.bars_held} 根（偏离 {drift_atr:+.2f} ATR），宏观黄灯窗口建议半仓"
                if drift_atr is not None
                else f"刚触发 {tile.bars_held} 根，宏观黄灯窗口建议半仓"
            )
        else:
            chase_label = "可跟买点"
            chase_reason = (
                f"刚触发 {tile.bars_held} 根 · 距入场仅 {drift_atr:+.2f} ATR，可按风控手数入场"
                if drift_atr is not None
                else f"刚触发 {tile.bars_held} 根，可按风控手数入场"
            )
    elif (
        tile.bars_held <= 6
        and drift_atr is not None
        and -0.85 <= drift_atr <= 0.35
        and (sl_dist_atr is None or sl_dist_atr >= 0.8)
    ):
        chase_status = "PULLBACK_OK"
        chase_label = "黄灯轻仓" if macro_guard_level == "YELLOW" else "回踩可轻仓"
        chase_reason = f"持仓 {tile.bars_held} 根且价格仍在入场价附近（{drift_atr:+.2f} ATR），未走远可轻仓"
    else:
        chase_status = "DO_NOT_CHASE"
        chase_label = "存量禁追"
        if drift_atr is not None and drift_atr > 0.65:
            chase_reason = (
                f"已在 {tile.entry_price:.1f} 入场 {tile.bars_held} 根（已跑 +{drift_atr:.1f} ATR），切勿追尾"
            )
        elif drift_atr is not None and drift_atr < -0.85:
            chase_reason = (
                f"已反向回撤 {drift_atr:.1f} ATR，距止损偏近，切勿逆势接飞刀"
            )
        else:
            chase_reason = f"存量持仓已运行 {tile.bars_held} 根 K 线，已过买点，禁止追单"

    return tile.model_copy(
        update={
            "is_core5": is_core5,
            "core5_weight_pct": core5_w,
            "unrealized_pts": u_pts,
            "unrealized_pct": u_pct,
            "drift_atr": drift_atr,
            "sl_distance_pts": sl_dist_pts,
            "sl_distance_atr": sl_dist_atr,
            "chase_status": chase_status,
            "chase_label": chase_label,
            "chase_reason": chase_reason,
        }
    )


def _apply_family_dedup(tiles: list[MonitorTileItem]) -> list[MonitorTileItem]:
    """Equalize consensus vote weight within isomorphic families and place clones after primaries."""
    family_counts: dict[str, int] = {}
    for tile in tiles:
        fam = _STRATEGY_FAMILY_MAP.get(tile.strategy_id)
        if fam is not None:
            family_counts[fam[0]] = family_counts.get(fam[0], 0) + 1

    seen_primary: set[str] = set()
    primaries: list[MonitorTileItem] = []
    siblings: list[MonitorTileItem] = []

    for tile in tiles:
        fam = _STRATEGY_FAMILY_MAP.get(tile.strategy_id)
        if fam is None or family_counts.get(fam[0], 0) <= 1:
            primaries.append(
                tile.model_copy(
                    update={
                        "family_key": fam[0] if fam else None,
                        "family_label": fam[1] if fam else None,
                        "family_role": None,
                        "vote_weight": 1.0,
                    }
                )
            )
            continue

        fkey, flabel = fam
        k = family_counts[fkey]
        weight = round(1.0 / k, 4)
        if fkey not in seen_primary:
            seen_primary.add(fkey)
            primaries.append(
                tile.model_copy(
                    update={
                        "family_key": fkey,
                        "family_label": flabel,
                        "family_role": "PRIMARY",
                        "vote_weight": weight,
                    }
                )
            )
        else:
            siblings.append(
                tile.model_copy(
                    update={
                        "family_key": fkey,
                        "family_label": flabel,
                        "family_role": "SIBLING",
                        "vote_weight": weight,
                    }
                )
            )

    return primaries + siblings


# Proven 15m / 30m early-warning scout strategies (fast turn radar ahead of 1h).
_SHORT_TERM_SCOUTS: tuple[tuple[str, str, str], ...] = (
    ("builtin_intraday_breakout_atr", "日内突破", "15m"),
    ("builtin_hawkes_exhaustion", "Hawkes 扫损", "15m"),
    ("builtin_smc_sweep", "SMC 扫荡", "15m"),
    ("builtin_awesome_oscillator_trend", "AO 动量", "30m"),
    ("builtin_adaptive_regime_trend", "KAMA 宏观", "30m"),
    ("builtin_kobe_7in1", "小科比7合1", "30m"),
)

# Thread-safe in-memory caches split between primary strategy tiles (1h) and short-term scouts (15m/30m)
# so 15m scout closes never force re-evaluation of all 1h strategies.
_BOARD_CACHE_LOCK = threading.Lock()
_BOARD_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_SCOUT_CACHE: dict[tuple[Any, ...], tuple[list[MonitorScoutItem], bool]] = {}
_MAX_CACHE_ENTRIES = 8


def clear_monitor_cache() -> None:
    """Clear cached closed-bar monitor evaluations (primarily for tests)."""
    with _BOARD_CACHE_LOCK:
        _BOARD_CACHE.clear()
        _SCOUT_CACHE.clear()


def _is_bar_forming(
    latest_bar_time: datetime,
    now: datetime,
    timeframe: str,
    instrument: InstrumentCode,
    source_timeframe: str,
    latest_raw_ts: datetime,
    was_resampled: bool = False,
) -> tuple[bool, datetime]:
    """Determine if the latest bar is still forming, handling 1d right-labeled bars and PG lag."""
    tf_min = TIMEFRAME_MINUTES.get(timeframe, 60)
    if timeframe == "1d":
        bar_close_time = latest_bar_time + timedelta(minutes=tf_min)
        forming = assign_trading_day(latest_bar_time, instrument) == assign_trading_day(now, instrument)
        return forming, bar_close_time
    bar_close_time = latest_bar_time + timedelta(minutes=tf_min)
    forming = now < bar_close_time
    src_min = TIMEFRAME_MINUTES.get(source_timeframe, 1)
    if not forming and was_resampled and src_min < tf_min:
        expected_last_subbar = bar_close_time - timedelta(minutes=src_min)
        if latest_raw_ts < expected_last_subbar and (now - bar_close_time) <= timedelta(seconds=60):
            forming = True
    return forming, bar_close_time


def _percentile_score(values: list[float], target: float) -> float:
    if len(values) <= 1:
        return 50.0
    less = sum(1 for v in values if v < target)
    equal = sum(1 for v in values if v == target)
    return ((less + 0.5 * equal) / len(values)) * 100.0


def _calc_ret_mdd(entry: LeaderboardEntry) -> float:
    mdd = abs(entry.metrics.max_drawdown_pct)
    ret = entry.metrics.total_return_pct
    if mdd <= 0.0001:
        return ret if ret > 0 else 0.0
    return ret / mdd


def _assign_tier(score: float, ret_pct: float, sharpe: float) -> str:
    if ret_pct <= 0 or sharpe <= 0:
        return "C"
    if score >= 78.0 and sharpe >= 0.6:
        return "S"
    if score >= 55.0 and sharpe >= 0.35:
        return "A"
    if score >= 30.0:
        return "B"
    return "C"


def _clean_strategy_name(entry: LeaderboardEntry) -> str:
    base = (entry.strategy_name or entry.label or entry.strategy_id).strip()
    if base.endswith("(默认参数)"):
        base = base[: -len("(默认参数)")].strip()
    return base


def select_monitored_entries(
    entries: list[LeaderboardEntry],
    min_tier: str = "A",
    max_items: int | None = None,
    include_ids: list[str] | None = None,
) -> list[tuple[int, str, float, float, bool, LeaderboardEntry]]:
    """Score, deduplicate, and select qualifying strategies plus any user-pinned strategy IDs.

    Returns list of (rank, tier, composite_score, ret_mdd, pinned, entry).
    """
    if not entries:
        return []

    sharpes = [float(e.metrics.sharpe_ratio or 0.0) for e in entries]
    returns = [float(e.metrics.total_return_pct) for e in entries]
    ret_mdds = [_calc_ret_mdd(e) for e in entries]
    pfs = [
        float(e.metrics.profit_factor)
        if e.metrics.profit_factor is not None and np.isfinite(e.metrics.profit_factor)
        else 0.0
        for e in entries
    ]

    scored: list[tuple[str, float, float, LeaderboardEntry]] = []
    for e, shp, ret, rm, pf in zip(entries, sharpes, returns, ret_mdds, pfs, strict=True):
        comp = (
            0.40 * _percentile_score(sharpes, shp)
            + 0.30 * _percentile_score(ret_mdds, rm)
            + 0.20 * _percentile_score(returns, ret)
            + 0.10 * _percentile_score(pfs, pf)
        )
        tier = _assign_tier(comp, ret, shp)
        scored.append((tier, round(comp, 1), round(rm, 2), e))

    # Deduplicate by strategy_id keeping best composite score
    best_by_sid: dict[str, tuple[str, float, float, LeaderboardEntry]] = {}
    for row in scored:
        sid = row[3].strategy_id
        prev = best_by_sid.get(sid)
        if prev is None or row[1] > prev[1]:
            best_by_sid[sid] = row

    ordered = sorted(
        best_by_sid.values(),
        key=lambda x: (x[1], float(x[3].metrics.sharpe_ratio or -99.0)),
        reverse=True,
    )
    overall_rank = {row[3].strategy_id: idx for idx, row in enumerate(ordered, start=1)}

    if min_tier == "S":
        allowed_tiers = {"S"}
    elif min_tier == "B":
        allowed_tiers = {"S", "A", "B"}
    else:
        allowed_tiers = {"S", "A"}

    pinned_set = {s.strip() for s in (include_ids or []) if s and s.strip()}
    picked = [r for r in ordered if r[0] in allowed_tiers]
    if max_items is not None and max_items > 0:
        picked = picked[:max_items]

    picked_sids = {r[3].strategy_id for r in picked}
    result: list[tuple[int, str, float, float, bool, LeaderboardEntry]] = [
        (overall_rank[entry.strategy_id], tier, comp, rm, entry.strategy_id in pinned_set, entry)
        for tier, comp, rm, entry in picked
    ]

    # Append explicitly pinned strategies that sit below min_tier (e.g., 小科比7合1)
    for row in ordered:
        sid = row[3].strategy_id
        if sid in pinned_set and sid not in picked_sids:
            tier, comp, rm, entry = row
            result.append((overall_rank[sid], tier, comp, rm, True, entry))

    return result


def _resolve_archetype(strategy_id: str, fallback_category: str = "") -> tuple[str, str]:
    key = _STRATEGY_ARCHETYPE_MAP.get(strategy_id)
    if key is None:
        if "突破" in fallback_category or "日内" in fallback_category:
            key = "session_momentum"
        elif "回归" in fallback_category:
            key = "regime_switch"
        else:
            key = "macro_trend"
    return key, _ARCHETYPE_META[key][0]


def _build_sl_cluster(
    side: str,
    sl_prices: list[float],
    last_price: float,
) -> MonitorPriceCluster | None:
    if not sl_prices:
        return None
    arr = sorted(sl_prices)
    if len(arr) >= 4:
        q25 = float(np.percentile(arr, 25))
        q75 = float(np.percentile(arr, 75))
    else:
        q25 = arr[0]
        q75 = arr[-1]
    med = float(median(arr))
    dist = (last_price - med) if side == "LONG" else (med - last_price)
    return MonitorPriceCluster(
        side=side,  # type: ignore[arg-type]
        count=len(arr),
        min_price=round(q25, 2),
        max_price=round(q75, 2),
        median_price=round(med, 2),
        distance_pts=round(dist, 2),
    )


def _build_short_term_radar(
    scouts: list[MonitorScoutItem],
    macro_consensus: float,
    available: bool = True,
    note: str = "",
) -> MonitorShortTermRadar:
    """Compare 15m/30m scout consensus against 1h macro consensus for dual-frequency warning."""
    if not available:
        return MonitorShortTermRadar(
            available=False,
            note=note or "当前数据源粒度 ≥ 1h，切换为 XAU 1m 实盘源即可启用 15m/30m 先遣雷达。",
            alignment_code="WAIT",
            alignment_label="需 1m 数据源",
            diagnosis=note or "请切换为 XAU 1m 实盘数据源以启用短周期先遣雷达。",
            scouts=[],
        )

    total = len(scouts)
    lc = sum(1 for s in scouts if s.position_state == "LONG")
    sc = sum(1 for s in scouts if s.position_state == "SHORT")
    fc = sum(1 for s in scouts if s.position_state == "FLAT")

    if lc > sc and lc >= 2:
        short_bias = "BULLISH"
    elif sc > lc and sc >= 2:
        short_bias = "BEARISH"
    elif lc > 0 and sc > 0:
        short_bias = "MIXED"
    else:
        short_bias = "NEUTRAL"

    macro_bull = macro_consensus >= 25.0
    macro_bear = macro_consensus <= -25.0

    if macro_bull and short_bias == "BULLISH":
        code, label = "RESONANCE_BULL", "大小周期多头共振"
        diag = f"1h 主趋势偏多，且 15m/30m 已有 {lc}/{total} 个先遣哨兵同步看多，顺势结构健康，回踩低吸为主。"
    elif macro_bull and short_bias == "BEARISH":
        code, label = "EARLY_PULLBACK", "短线回调 / 见顶预警"
        diag = f"1h 仍处多头，但 15m/30m 已有 {sc}/{total} 个先遣哨兵率先翻空，提前 15–45 分钟预警冲高回落，暂勿追多、注意保护盈利。"
    elif macro_bear and short_bias == "BEARISH":
        code, label = "RESONANCE_BEAR", "大小周期空头共振"
        diag = f"1h 主趋势偏空，且 15m/30m 已有 {sc}/{total} 个先遣哨兵同步看空，下行惯性较强，反弹受阻偏空应对。"
    elif macro_bear and short_bias == "BULLISH":
        code, label = "EARLY_BOUNCE", "短线止跌 / 反弹试探"
        diag = f"1h 仍偏空，但 15m/30m 已有 {lc}/{total} 个先遣哨兵率先翻多，警惕急跌反抽扫损，空单宜移动止盈。"
    elif not macro_bull and not macro_bear and short_bias in ("BULLISH", "BEARISH"):
        code = "EARLY_BREAKOUT"
        dir_txt = "偏多" if short_bias == "BULLISH" else "偏空"
        cnt = lc if short_bias == "BULLISH" else sc
        label = f"短周期抢先{dir_txt}"
        diag = f"1h 尚在震荡分歧中，但 15m/30m 先遣哨兵已率先{dir_txt}（{cnt}/{total}），关注能否向上传导成 1h 突破。"
    else:
        code, label = "WAIT", "短线观望 / 蓄势"
        diag = f"15m/30m 先遣哨兵暂无单边压倒优势（{lc} 多 / {sc} 空 / {fc} 平），等待下一根 15m/30m 收盘表态。"

    return MonitorShortTermRadar(
        available=True,
        note="",
        long_count=lc,
        short_count=sc,
        flat_count=fc,
        total_count=total,
        short_bias=short_bias,  # type: ignore[arg-type]
        alignment_code=code,  # type: ignore[arg-type]
        alignment_label=label,
        diagnosis=diag,
        scouts=scouts,
    )


def _evaluate_short_term_scouts(
    ordered_raw: pd.DataFrame,
    instrument: InstrumentCode,
    source_timeframe: str,
    now: datetime,
    last_price: float,
    signal_cost: TradingCostModel,
) -> tuple[list[MonitorScoutItem], bool, int]:
    """Run the 5 proven 15m/30m scout strategies on recent bars.

    Returns (scout_items, available, latest_15m_closed_unix).
    """
    src_min = TIMEFRAME_MINUTES.get(source_timeframe, 60)
    if src_min > 15 or ordered_raw.empty:
        return [], False, 0

    latest_ts = ordered_raw["timestamp"].iloc[-1].to_pydatetime()
    # 12 days of 15m/30m bars is plenty for EMA200(30m) & ATR14/Hawkes/SMC(15m) while staying <0.25s
    sub_15m_raw = ordered_raw[ordered_raw["timestamp"] >= latest_ts - timedelta(days=10)]
    sub_30m_raw = ordered_raw[ordered_raw["timestamp"] >= latest_ts - timedelta(days=16)]

    df_15m = (
        sub_15m_raw.copy()
        if source_timeframe == "15m"
        else resample_bars(sub_15m_raw, instrument, "15m")
    ).sort_values("timestamp").reset_index(drop=True)
    df_30m = resample_bars(sub_30m_raw, instrument, "30m").sort_values("timestamp").reset_index(drop=True)

    scout_dfs: dict[str, pd.DataFrame] = {"15m": df_15m, "30m": df_30m}
    scout_closed_info: dict[str, tuple[pd.DataFrame, dict[int, int], int]] = {}
    for tf, df_tf in scout_dfs.items():
        if df_tf.empty:
            scout_closed_info[tf] = (df_tf, {}, 0)
            continue
        tf_min = TIMEFRAME_MINUTES[tf]
        lt = ensure_utc(df_tf["timestamp"].iloc[-1].to_pydatetime())
        forming = now < (lt + timedelta(minutes=tf_min))
        closed_tf = df_tf.iloc[:-1].reset_index(drop=True) if forming and len(df_tf) > 1 else df_tf
        unix_list = [int(ts.timestamp()) for ts in pd.to_datetime(closed_tf["timestamp"], utc=True)]
        scout_closed_info[tf] = (
            closed_tf,
            {u: idx for idx, u in enumerate(unix_list)},
            unix_list[-1] if unix_list else 0,
        )

    latest_15m_closed = scout_closed_info["15m"][2]
    items: list[MonitorScoutItem] = []

    for sid, short_label, tf in _SHORT_TERM_SCOUTS:
        cls = BUILTIN_STRATEGIES.get(sid)
        if cls is None:
            continue
        closed_tf, unix_to_idx, lc_unix = scout_closed_info[tf]
        eff_params = {spec.name: spec.default for spec in cls.param_specs}
        raw_signals: list[dict[str, Any]] = []
        if len(closed_tf) >= 2:
            try:
                run_backtest_from_df(
                    bars_df=closed_tf,
                    strategy_cls=cls,
                    instrument=instrument,
                    timeframe=tf,
                    cost=signal_cost,
                    user_params=eff_params,
                    close_on_end=False,
                    signal_events_out=raw_signals,
                )
            except Exception:
                raw_signals = []

        pos_state = "FLAT"
        entry_price: float | None = None
        entry_unix: int | None = None
        last_action_time: datetime | None = None
        is_fresh = False

        for ev in raw_signals:
            ev_ts = ensure_utc(ev["timestamp"])
            ev_unix = int(ev_ts.timestamp())
            action = str(ev["action"])
            px = float(ev["price"])
            last_action_time = ev_ts
            if ev_unix == lc_unix:
                is_fresh = True
            if action == "BUY":
                pos_state = "LONG"
                entry_price = round(px, 2)
                entry_unix = ev_unix
            elif action == "SELL":
                pos_state = "SHORT"
                entry_price = round(px, 2)
                entry_unix = ev_unix
            else:
                pos_state = "FLAT"
                entry_price = None
                entry_unix = None

        bars_held = 0
        u_pts: float | None = None
        if pos_state != "FLAT" and entry_price is not None and entry_price > 0:
            sign = 1.0 if pos_state == "LONG" else -1.0
            u_pts = round(sign * (last_price - entry_price), 2)
            if entry_unix is not None and entry_unix in unix_to_idx:
                bars_held = max(1, len(closed_tf) - unix_to_idx[entry_unix])
            else:
                bars_held = 1

        items.append(
            MonitorScoutItem(
                strategy_id=sid,
                strategy_name=cls.strategy_name,
                short_label=short_label,
                timeframe=tf,  # type: ignore[arg-type]
                position_state=pos_state,  # type: ignore[arg-type]
                entry_price=entry_price,
                unrealized_pts=u_pts,
                bars_held=bars_held,
                last_action_time=last_action_time,
                is_fresh_signal=is_fresh,
                params=eff_params,
            )
        )

    return items, True, latest_15m_closed


def build_market_summary(
    tiles: list[MonitorTileItem],
    transitions: list[MonitorTransitionEvent],
    last_price: float,
    scouts: list[MonitorScoutItem] | None = None,
    scouts_available: bool = True,
    now_utc: datetime | None = None,
    instrument: InstrumentCode = "XAU",
) -> MonitorMarketSummary:
    """Synthesize the 6-layer deterministic market judgment panel from live tiles."""
    total = len(tiles)
    long_tiles = [t for t in tiles if t.position_state == "LONG"]
    short_tiles = [t for t in tiles if t.position_state == "SHORT"]
    flat_tiles = [t for t in tiles if t.position_state == "FLAT"]
    family_dedup_count = sum(1 for t in tiles if t.family_role == "SIBLING")
    effective_strategy_count = max(0, total - family_dedup_count)

    # 1. Score-weighted consensus in [-100, +100] with isomorphic family vote equalization
    weight_sum = sum(max(1.0, t.composite_score) * max(0.0, t.vote_weight) for t in tiles)
    if weight_sum > 0:
        signed_sum = sum(
            max(1.0, t.composite_score)
            * max(0.0, t.vote_weight)
            * (1.0 if t.position_state == "LONG" else (-1.0 if t.position_state == "SHORT" else 0.0))
            for t in tiles
        )
        consensus = round((signed_sum / weight_sum) * 100.0, 1)
    else:
        consensus = 0.0

    if consensus >= 65.0:
        regime_code, regime_label = "STRONG_BULL", "极强多头共振"
    elif consensus >= 25.0:
        regime_code, regime_label = "BULL_BIAS", "偏多主导"
    elif consensus <= -65.0:
        regime_code, regime_label = "STRONG_BEAR", "极强空头共振"
    elif consensus <= -25.0:
        regime_code, regime_label = "BEAR_BIAS", "偏空主导"
    else:
        regime_code, regime_label = "MIXED_CHOP", "多空分歧 / 震荡观望"

    s_tiles = [t for t in tiles if t.tier == "S"]
    s_long = sum(1 for t in s_tiles if t.position_state == "LONG")
    s_short = sum(1 for t in s_tiles if t.position_state == "SHORT")
    s_flat = sum(1 for t in s_tiles if t.position_state == "FLAT")

    # 2. Crowding / freshness & floating PnL health
    holding = [t for t in tiles if t.position_state != "FLAT"]
    holding_count = len(holding)
    profitable_count = sum(
        1 for t in holding if t.unrealized_pts is not None and t.unrealized_pts > 0
    )
    avg_bars = (
        round(sum(t.bars_held for t in holding) / holding_count, 1)
        if holding_count > 0
        else 0.0
    )
    if holding_count == 0:
        crowding_level, crowding_label = "IDLE", "全线空仓待机"
    elif avg_bars <= 8.0:
        crowding_level, crowding_label = "FRESH", "启动初期 · 持仓新鲜"
    elif avg_bars <= 28.0:
        crowding_level, crowding_label = "HEALTHY", "趋势中段 · 结构健康"
    else:
        crowding_level, crowding_label = "CROWDED", "持仓偏久 · 防获利回吐"

    # 3. 5-archetype heterogeneous resonance breakdown
    grouped: dict[str, list[MonitorTileItem]] = {}
    for t in tiles:
        grouped.setdefault(t.archetype, []).append(t)

    archetypes: list[MonitorArchetypeSummary] = []
    for key, (label, _order) in sorted(_ARCHETYPE_META.items(), key=lambda kv: kv[1][1]):
        grp = grouped.get(key, [])
        if not grp:
            continue
        lc = sum(1 for t in grp if t.position_state == "LONG")
        sc = sum(1 for t in grp if t.position_state == "SHORT")
        fc = sum(1 for t in grp if t.position_state == "FLAT")
        n = len(grp)
        if lc > 0 and sc > 0:
            bias = "MIXED"
            insight = f"{lc}多/{sc}空内部分歧"
        elif lc > 0 and lc >= n / 2:
            bias = "BULLISH"
            insight = "全线做多共振" if lc == n else f"偏多 ({lc}/{n} 持多)"
        elif sc > 0 and sc >= n / 2:
            bias = "BEARISH"
            insight = "全线做空共振" if sc == n else f"偏空 ({sc}/{n} 持空)"
        elif lc > 0:
            bias = "BULLISH"
            insight = f"轻度试多 ({lc}/{n})"
        elif sc > 0:
            bias = "BEARISH"
            insight = f"轻度试空 ({sc}/{n})"
        else:
            bias = "NEUTRAL"
            insight = "空仓观望等待信号"
        archetypes.append(
            MonitorArchetypeSummary(
                key=key,
                label=label,
                long_count=lc,
                short_count=sc,
                flat_count=fc,
                total_count=n,
                bias=bias,  # type: ignore[arg-type]
                insight=insight,
            )
        )

    # 4. Protective stop-loss clusters
    long_sls = [t.suggested_sl for t in long_tiles if t.suggested_sl is not None]
    short_sls = [t.suggested_sl for t in short_tiles if t.suggested_sl is not None]
    long_cluster = _build_sl_cluster("LONG", long_sls, last_price)
    short_cluster = _build_sl_cluster("SHORT", short_sls, last_price)
    forming_alerts = sum(1 for t in tiles if t.forming_hint)

    # 5. Deterministic actionable takeaways
    takeaways: list[str] = []
    arch_by_key = {a.key: a for a in archetypes}
    macro_a = arch_by_key.get("macro_trend")
    sweep_a = arch_by_key.get("liquidity_sweep")
    regime_a = arch_by_key.get("regime_switch")

    if regime_code == "STRONG_BULL":
        takeaways.append(
            f"多头高度一致（加权共识 {consensus:+.1f}，{len(long_tiles)}/{total} 持多，S 级 {s_long}/{len(s_tiles)} 多），大方向顺势偏多，切忌逆势摸顶做空。"
        )
    elif regime_code == "BULL_BIAS":
        takeaways.append(
            f"盘面偏多主导（共识 {consensus:+.1f}，{len(long_tiles)} 多 / {len(short_tiles)} 空 / {len(flat_tiles)} 平），回踩支撑低吸胜率优于高位追多。"
        )
    elif regime_code == "STRONG_BEAR":
        takeaways.append(
            f"空头高度一致（加权共识 {consensus:+.1f}，{len(short_tiles)}/{total} 持空，S 级 {s_short}/{len(s_tiles)} 空），弱势下行结构明确，反弹受阻顺势偏空。"
        )
    elif regime_code == "BEAR_BIAS":
        takeaways.append(
            f"盘面偏空主导（共识 {consensus:+.1f}，{len(short_tiles)} 空 / {len(long_tiles)} 多），逢反弹轻仓偏空，暂不急于左侧抄底。"
        )
    else:
        takeaways.append(
            f"策略共识偏低（{consensus:+.1f}，{len(long_tiles)} 多 / {len(short_tiles)} 空 / {len(flat_tiles)} 空仓），市场处于分歧或震荡区间，宜降低仓位耐心等突破。"
        )

    # Cross-archetype divergence check
    if macro_a and sweep_a:
        if macro_a.bias == "BULLISH" and sweep_a.bias in ("NEUTRAL", "BEARISH"):
            takeaways.append(
                f"流派提示：宏观趋势派偏多（{macro_a.long_count}/{macro_a.total_count}），但微观扫损派暂未跟进（{sweep_a.insight}），警惕冲高洗盘，等回踩确认更稳。"
            )
        elif macro_a.bias == "BEARISH" and sweep_a.bias in ("NEUTRAL", "BULLISH"):
            takeaways.append(
                f"流派提示：宏观趋势派偏空（{macro_a.short_count}/{macro_a.total_count}），但微观扫损派未同步追空（{sweep_a.insight}），防范急跌后的反抽扫损。"
            )
        elif macro_a.bias == sweep_a.bias and macro_a.bias in ("BULLISH", "BEARISH"):
            dir_txt = "多头" if macro_a.bias == "BULLISH" else "空头"
            takeaways.append(
                f"流派共振：宏观趋势派与微观流动性扫损派方向一致偏{dir_txt}，大周期与机构资金结构同步，趋势健康度高。"
            )
    elif regime_a and regime_a.bias == "MIXED":
        takeaways.append("状态切换派内部出现多空分歧，说明波动率结构正在切换，注意控制单笔风险。")

    # Crowding & floating PnL health warning
    if holding_count > 0:
        profit_ratio = profitable_count / holding_count
        if profit_ratio < 0.45:
            takeaways.append(
                f"浮亏预警：当前持仓策略仅 {profitable_count}/{holding_count} 处于浮盈，说明盘面刚经历反向冲击，谨防触发集体止损加速。"
            )
        elif crowding_level == "CROWDED":
            takeaways.append(
                f"拥挤度提醒：持仓均值已达 {avg_bars:.0f} 根 K 线（{profitable_count}/{holding_count} 浮盈），趋势进入中后段，已有盈利宜移动保护、新仓勿重手追高。"
            )
        elif crowding_level == "FRESH":
            takeaways.append(
                f"新鲜度极佳：平均持仓仅 {avg_bars:.1f} 根 K 线（{profitable_count}/{holding_count} 浮盈），属于刚启动的新鲜波段，盈亏比空间较充裕。"
            )

    # Stop-loss cluster & forming alert
    if long_cluster and len(long_tiles) >= len(short_tiles):
        takeaways.append(
            f"多头集中防守带：{long_cluster.min_price:.2f} ~ {long_cluster.max_price:.2f}（中位 {long_cluster.median_price:.2f}，距现价 {long_cluster.distance_pts:+.1f} 点），跌破该区可能引发 {long_cluster.count} 套策略集中平多。"
        )
    elif short_cluster:
        takeaways.append(
            f"空头集中防守带：{short_cluster.min_price:.2f} ~ {short_cluster.max_price:.2f}（中位 {short_cluster.median_price:.2f}，距现价 {short_cluster.distance_pts:+.1f} 点），上破该区可能触发 {short_cluster.count} 套策略集中回补。"
        )

    if forming_alerts > 0:
        takeaways.append(
            f"盘中异动雷达：当前未收盘 K 线有 {forming_alerts} 套策略正在试探触发边界，重点关注整点收盘确认。"
        )
    if family_dedup_count > 0:
        takeaways.append(
            f"同构降权：已将 {family_dedup_count} 套同骨架策略折算合并为家族单票并后置，等效 {effective_strategy_count} 套独立策略投票，防止假共振。"
        )

    if now_utc is not None:
        monday_open = is_monday_open_blackout(now_utc, instrument, blackout_minutes=60)
        (
            macro_guard_level,
            macro_guard_title,
            macro_guard_detail,
            upcoming_macro_events,
            risk_alerts,
        ) = evaluate_macro_guard(now_utc, instrument, monday_open_active=monday_open)
    else:
        macro_guard_level = "GREEN"
        macro_guard_title = "宏观窗口正常 · 可按风控执行"
        macro_guard_detail = ""
        upcoming_macro_events = []
        risk_alerts = []

    fresh_actionable_count = sum(
        1 for t in tiles if t.chase_status in ("FRESH_ENTRY", "PULLBACK_OK")
    )
    do_not_chase_count = sum(
        1 for t in tiles if t.chase_status in ("DO_NOT_CHASE", "MACRO_BLOCKED")
    )

    core5_tiles = [t for t in tiles if t.is_core5 or t.strategy_id in _CORE5_WEIGHTS_PCT]
    core5_long = sum(1 for t in core5_tiles if t.position_state == "LONG")
    core5_short = sum(1 for t in core5_tiles if t.position_state == "SHORT")
    core5_flat = sum(1 for t in core5_tiles if t.position_state == "FLAT")
    core5_w_sum = sum(_CORE5_WEIGHTS_PCT.get(t.strategy_id, 0.0) for t in core5_tiles)
    if core5_w_sum > 0:
        core5_signed = sum(
            _CORE5_WEIGHTS_PCT.get(t.strategy_id, 0.0)
            * (1.0 if t.position_state == "LONG" else (-1.0 if t.position_state == "SHORT" else 0.0))
            for t in core5_tiles
        )
        core5_net_exposure_pct = round((core5_signed / core5_w_sum) * 100.0, 1)
    else:
        core5_net_exposure_pct = 0.0

    # Prepend top-priority safety guard takeaways (macro guard + anti-chase reality check)
    priority_takeaways: list[str] = []
    if macro_guard_level == "RED":
        priority_takeaways.append(f"🚨 {macro_guard_title}：{macro_guard_detail}")
    elif macro_guard_level == "YELLOW":
        priority_takeaways.append(f"⚠️ {macro_guard_title}：{macro_guard_detail}")
    if holding_count > 0 and do_not_chase_count > 0 and fresh_actionable_count == 0:
        priority_takeaways.append(
            f"防追单提醒：当前 {holding_count} 套持仓策略全部为存量老单（0 套新鲜买点），看到一片同向切勿现价追单。"
        )
    takeaways = (priority_takeaways + takeaways)[:6]

    radar = (
        _build_short_term_radar(scouts, consensus, available=scouts_available)
        if scouts is not None
        else None
    )

    return MonitorMarketSummary(
        total_count=total,
        long_count=len(long_tiles),
        short_count=len(short_tiles),
        flat_count=len(flat_tiles),
        weighted_consensus=consensus,
        regime_code=regime_code,  # type: ignore[arg-type]
        regime_label=regime_label,
        s_tier_total=len(s_tiles),
        s_tier_long=s_long,
        s_tier_short=s_short,
        s_tier_flat=s_flat,
        avg_bars_held=avg_bars,
        crowding_level=crowding_level,  # type: ignore[arg-type]
        crowding_label=crowding_label,
        holding_count=holding_count,
        profitable_count=profitable_count,
        archetypes=archetypes,
        long_sl_cluster=long_cluster,
        short_sl_cluster=short_cluster,
        forming_alert_count=forming_alerts,
        recent_transitions=transitions[:8],
        takeaways=takeaways,
        short_term_radar=radar,
        effective_strategy_count=effective_strategy_count,
        family_dedup_count=family_dedup_count,
        risk_alerts=risk_alerts,
        macro_guard_level=macro_guard_level,
        macro_guard_title=macro_guard_title,
        macro_guard_detail=macro_guard_detail,
        upcoming_macro_events=upcoming_macro_events,
        fresh_actionable_count=fresh_actionable_count,
        do_not_chase_count=do_not_chase_count,
        core5_total_count=len(core5_tiles),
        core5_long_count=core5_long,
        core5_short_count=core5_short,
        core5_flat_count=core5_flat,
        core5_net_exposure_pct=core5_net_exposure_pct,
    )


def _refresh_cached_board(
    cached_payload: dict[str, Any],
    now: datetime,
    last_price: float,
    latest_bar_time: datetime,
    bar_close_time: datetime,
    change_24h_pct: float | None,
    atr_value: float,
) -> MonitorBoardResponse:
    """Refresh live price & unrealized PnL on cached closed-bar strategy states (<10ms)."""
    base_tiles: list[MonitorTileItem] = cached_payload["tiles"]
    transitions: list[MonitorTransitionEvent] = cached_payload["transitions"]
    base_scouts: list[MonitorScoutItem] = cached_payload.get("scouts", [])
    scouts_available: bool = bool(cached_payload.get("scouts_available", False))

    inst: InstrumentCode = cached_payload["instrument"]
    monday_open = is_monday_open_blackout(now, inst, blackout_minutes=60)
    macro_level, _, _, _, _ = evaluate_macro_guard(now, inst, monday_open_active=monday_open)

    updated_tiles: list[MonitorTileItem] = [
        _annotate_tile_chase_guard(t, last_price, atr_value, macro_level)
        for t in base_tiles
    ]

    updated_scouts: list[MonitorScoutItem] = []
    for sc in base_scouts:
        if sc.position_state != "FLAT" and sc.entry_price is not None and sc.entry_price > 0:
            sign = 1.0 if sc.position_state == "LONG" else -1.0
            updated_scouts.append(
                sc.model_copy(update={"unrealized_pts": round(sign * (last_price - sc.entry_price), 2)})
            )
        else:
            updated_scouts.append(sc)

    summary = build_market_summary(
        updated_tiles,
        transitions,
        last_price,
        scouts=updated_scouts,
        scouts_available=scouts_available,
        now_utc=now,
        instrument=cached_payload["instrument"],
    )
    return MonitorBoardResponse(
        datasource_id=cached_payload["datasource_id"],
        instrument=cached_payload["instrument"],
        contract=cached_payload["contract"],
        server_time=now,
        latest_bar_time=latest_bar_time,
        bar_close_time=bar_close_time,
        last_price=round(last_price, 2),
        change_24h_pct=change_24h_pct,
        atr_value=round(atr_value, 2),
        arena_id=cached_payload["arena_id"],
        cached=True,
        tiles=updated_tiles,
        summary=summary,
    )


def build_monitor_board(
    raw_df: pd.DataFrame,
    datasource_id: str,
    instrument: InstrumentCode,
    contract: str,
    source_timeframe: str,
    leaderboard_entries: list[LeaderboardEntry],
    arena_id: str | None = None,
    min_tier: str = "A",
    max_items: int | None = None,
    include_ids: list[str] | None = None,
    custom_code_by_id: dict[str, str] | None = None,
    ea_strategy_ids: set[str] | None = None,
    force_refresh: bool = False,
) -> MonitorBoardResponse:
    """Evaluate qualifying + pinned strategies on one shared market DataFrame."""
    if raw_df.empty:
        raise ValueError("当前数据源暂无实时行情数据")

    ordered_raw = raw_df.sort_values("timestamp").reset_index(drop=True)
    ordered_raw["timestamp"] = pd.to_datetime(ordered_raw["timestamp"], utc=True)

    now = datetime.now(UTC)
    last_price = float(ordered_raw["close"].iloc[-1])

    # Compute 24h change from raw series
    latest_raw_ts = ordered_raw["timestamp"].iloc[-1].to_pydatetime()
    cutoff_24h = latest_raw_ts - timedelta(hours=24)
    prior_24h = ordered_raw[ordered_raw["timestamp"] <= cutoff_24h]
    change_24h_pct: float | None = None
    if not prior_24h.empty:
        ref_px = float(prior_24h["close"].iloc[-1])
        if ref_px > 0:
            change_24h_pct = round(((last_price - ref_px) / ref_px) * 100.0, 2)

    # Pick qualifying strategies + user-pinned extras
    norm_include = tuple(sorted({s.strip() for s in (include_ids or []) if s and s.strip()}))
    picked = select_monitored_entries(
        leaderboard_entries,
        min_tier=min_tier,
        max_items=max_items,
        include_ids=list(norm_include),
    )

    # Determine primary bar timeframe for header countdown & ATR(14)
    primary_tf = picked[0][5].timeframe if picked else "1h"
    if primary_tf not in TIMEFRAME_MINUTES:
        primary_tf = "1h"
    src_min = TIMEFRAME_MINUTES.get(source_timeframe, 1)
    if TIMEFRAME_MINUTES[primary_tf] < src_min:
        primary_tf = source_timeframe

    # Resample once per unique timeframe needed
    needed_tfs = {primary_tf}
    for _rank, _tier, _comp, _rm, _pinned, entry in picked:
        tf = entry.timeframe if entry.timeframe in TIMEFRAME_MINUTES else primary_tf
        if TIMEFRAME_MINUTES[tf] < src_min:
            tf = source_timeframe
        needed_tfs.add(tf)

    resampled_by_tf: dict[str, pd.DataFrame] = {}
    for tf in needed_tfs:
        if tf == source_timeframe:
            df_tf = ordered_raw.copy()
        else:
            df_tf = resample_bars(ordered_raw, instrument, tf)
        df_tf = df_tf.sort_values("timestamp").reset_index(drop=True)
        resampled_by_tf[tf] = df_tf

    primary_df = resampled_by_tf[primary_tf]
    latest_bar_time = ensure_utc(primary_df["timestamp"].iloc[-1].to_pydatetime())
    is_primary_forming, bar_close_time = _is_bar_forming(
        latest_bar_time,
        now,
        primary_tf,
        instrument,
        source_timeframe,
        latest_raw_ts,
        was_resampled=(len(ordered_raw) > len(primary_df)),
    )
    primary_closed_df = (
        primary_df.iloc[:-1].reset_index(drop=True)
        if is_primary_forming and len(primary_df) > 1
        else primary_df
    )
    last_closed_unix = (
        int(pd.to_datetime(primary_closed_df["timestamp"], utc=True).iloc[-1].timestamp())
        if not primary_closed_df.empty
        else 0
    )
    primary_atr_series = _wilder_atr(primary_df, 14)
    primary_atr = (
        float(primary_atr_series.iloc[-1])
        if not primary_atr_series.empty and pd.notna(primary_atr_series.iloc[-1])
        else 0.0
    )

    # Track 15m bar close timestamp separately so scout radar refreshes every 15m without invalidating 1h tiles.
    scout_closed_unix = 0
    if src_min <= 15:
        latest_15m_bucket = int(latest_raw_ts.timestamp()) // 900 * 900
        if int(now.timestamp()) < latest_15m_bucket + 900:
            scout_closed_unix = latest_15m_bucket - 900
        else:
            scout_closed_unix = latest_15m_bucket

    custom_map = custom_code_by_id or {}
    custom_sig = hashlib.sha256(
        "".join(f"{k}:{custom_map[k]}" for k in sorted(custom_map)).encode("utf-8")
    ).hexdigest()[:12] if custom_map else ""

    cache_key = (
        datasource_id,
        contract,
        last_closed_unix,
        arena_id or "",
        min_tier,
        max_items,
        norm_include,
        custom_sig,
    )
    scout_key = (datasource_id, contract, scout_closed_unix, source_timeframe)

    preset = INSTRUMENT_PRESETS[instrument]
    signal_cost = TradingCostModel(
        initial_capital=1_000_000.0,
        margin_mode="rate",
        margin_rate=0.01,
        contract_size=1.0,
        commission_mode=preset.default_cost.commission_mode,
        commission_value=0.0,
        slippage_mode="bps",
        slippage_value=0.0,
    )

    with _BOARD_CACHE_LOCK:
        cached_payload = None if force_refresh else _BOARD_CACHE.get(cache_key)
        cached_scouts = None if force_refresh else _SCOUT_CACHE.get(scout_key)

    if cached_payload is not None:
        if cached_scouts is not None:
            sc_items, sc_avail = cached_scouts
        else:
            sc_items, sc_avail, _ = _evaluate_short_term_scouts(
                ordered_raw=ordered_raw,
                instrument=instrument,
                source_timeframe=source_timeframe,
                now=now,
                last_price=last_price,
                signal_cost=signal_cost,
            )
            with _BOARD_CACHE_LOCK:
                if len(_SCOUT_CACHE) >= _MAX_CACHE_ENTRIES:
                    _SCOUT_CACHE.pop(next(iter(_SCOUT_CACHE)), None)
                _SCOUT_CACHE[scout_key] = (sc_items, sc_avail)
        refreshed_payload = {
            **cached_payload,
            "scouts": sc_items,
            "scouts_available": sc_avail,
        }
        return _refresh_cached_board(
            refreshed_payload,
            now=now,
            last_price=last_price,
            latest_bar_time=latest_bar_time,
            bar_close_time=bar_close_time,
            change_24h_pct=change_24h_pct,
            atr_value=primary_atr,
        )

    ea_sids = ea_strategy_ids or set()
    tiles: list[MonitorTileItem] = []
    all_transitions: list[MonitorTransitionEvent] = []

    # Precompute ATR & timestamp unix per timeframe
    tf_meta: dict[str, tuple[pd.DataFrame, pd.Series, pd.Series, dict[int, int], int, bool]] = {}
    for tf, df_tf in resampled_by_tf.items():
        lt = ensure_utc(df_tf["timestamp"].iloc[-1].to_pydatetime())
        forming, _ = _is_bar_forming(
            lt,
            now,
            tf,
            instrument,
            source_timeframe,
            latest_raw_ts,
            was_resampled=(len(ordered_raw) > len(df_tf)),
        )
        closed_tf = (
            df_tf.iloc[:-1].reset_index(drop=True)
            if forming and len(df_tf) > 1
            else df_tf
        )
        ts_unix_full = pd.Series(
            [int(ts.timestamp()) for ts in pd.to_datetime(df_tf["timestamp"], utc=True)],
            dtype="int64",
        )
        atr_s = _wilder_atr(df_tf, 14)
        closed_unix_list = (
            [int(ts.timestamp()) for ts in pd.to_datetime(closed_tf["timestamp"], utc=True)]
            if not closed_tf.empty
            else []
        )
        unix_to_idx = {u: idx for idx, u in enumerate(closed_unix_list)}
        lc_unix = closed_unix_list[-1] if closed_unix_list else 0
        tf_meta[tf] = (closed_tf, ts_unix_full, atr_s, unix_to_idx, lc_unix, forming)

    for rank, tier, comp_score, ret_mdd, is_pinned, entry in picked:
        sid = entry.strategy_id
        strategy_cls = BUILTIN_STRATEGIES.get(sid)
        if strategy_cls is None:
            code = custom_map.get(sid)
            if not code:
                continue
            try:
                strategy_cls = load_strategy_class(code)
            except Exception:
                continue

        tf = entry.timeframe if entry.timeframe in resampled_by_tf else primary_tf
        df_tf = resampled_by_tf[tf]
        closed_tf, ts_unix_full, atr_full, unix_to_idx, lc_unix, is_forming = tf_meta[tf]

        eff_params = {spec.name: spec.default for spec in strategy_cls.param_specs}
        eff_params.update(entry.params or {})

        # Extract strategy-specific SL multiplier & forming-bar hint (lightweight, last 2 bars only)
        min_hint_time = int(ts_unix_full.iloc[-1]) if not ts_unix_full.empty else 0
        try:
            _overlays, sl_mult, forming_hint, _hints = _extract_overlays_and_hints(
                strategy_id=sid,
                ordered=df_tf,
                ts_unix=ts_unix_full,
                min_time=min_hint_time,
                params=eff_params,
                atr_series=atr_full,
                is_forming_bar=is_forming,
            )
        except Exception:
            sl_mult = 2.5
            forming_hint = None

        raw_signals: list[dict[str, Any]] = []
        if len(closed_tf) >= 2:
            try:
                run_backtest_from_df(
                    bars_df=closed_tf,
                    strategy_cls=strategy_cls,
                    instrument=instrument,
                    timeframe=tf,
                    cost=signal_cost,
                    user_params=eff_params,
                    close_on_end=False,
                    signal_events_out=raw_signals,
                )
            except Exception:
                raw_signals = []

        atr_by_unix = {
            int(u): float(a)
            for u, a in zip(ts_unix_full, atr_full, strict=True)
            if pd.notna(a)
        }
        fallback_atr = float(atr_full.iloc[-1]) if not atr_full.empty and pd.notna(atr_full.iloc[-1]) else primary_atr

        pos_state = "FLAT"
        entry_price: float | None = None
        entry_unix: int | None = None
        suggested_sl: float | None = None
        last_action: str | None = None
        last_action_time: datetime | None = None
        last_action_reason = ""
        is_fresh = False

        display_name = _clean_strategy_name(entry)
        for ev in raw_signals:
            ev_ts = ensure_utc(ev["timestamp"])
            ev_unix = int(ev_ts.timestamp())
            action = str(ev["action"])
            px = float(ev["price"])
            reason = str(ev.get("reason", ""))
            bar_atr = atr_by_unix.get(ev_unix, fallback_atr)
            sl_dist = bar_atr * sl_mult

            last_action = action
            last_action_time = ev_ts
            last_action_reason = reason
            if ev_unix == lc_unix:
                is_fresh = True

            prev_pos = ev.get("prev_pos")
            target_pos = ev.get("target_pos")
            same_side_adjust = (
                prev_pos is not None
                and target_pos is not None
                and prev_pos * target_pos > 0
            )
            if same_side_adjust:
                # Partial reduction or same-side scale-in keeps side & entry metadata intact.
                pos_state = "LONG" if target_pos > 0 else "SHORT"
                if entry_price is None:
                    entry_price = round(px, 2)
                    entry_unix = ev_unix
                suggested_sl = round(px - sl_dist, 2) if pos_state == "LONG" else round(px + sl_dist, 2)
            elif action == "BUY":
                pos_state = "LONG"
                entry_price = round(px, 2)
                entry_unix = ev_unix
                suggested_sl = round(px - sl_dist, 2)
            elif action == "SELL":
                pos_state = "SHORT"
                entry_price = round(px, 2)
                entry_unix = ev_unix
                suggested_sl = round(px + sl_dist, 2)
            else:
                pos_state = "FLAT"
                entry_price = None
                entry_unix = None
                suggested_sl = None

        # Collect the last 2 signal transitions from each strategy for the global feed
        for ev in raw_signals[-2:]:
            ev_ts = ensure_utc(ev["timestamp"])
            all_transitions.append(
                MonitorTransitionEvent(
                    timestamp=ev_ts,
                    strategy_id=sid,
                    strategy_name=display_name,
                    tier=tier,  # type: ignore[arg-type]
                    timeframe=tf,
                    action=str(ev["action"]),  # type: ignore[arg-type]
                    price=round(float(ev["price"]), 2),
                    reason=str(ev.get("reason", "")),
                    params=eff_params,
                )
            )

        bars_held = 0
        u_pts: float | None = None
        u_pct: float | None = None
        if pos_state != "FLAT" and entry_price is not None and entry_price > 0:
            sign = 1.0 if pos_state == "LONG" else -1.0
            u_pts = round(sign * (last_price - entry_price), 2)
            u_pct = round((u_pts / entry_price) * 100.0, 2)
            if entry_unix is not None and entry_unix in unix_to_idx:
                bars_held = max(1, len(closed_tf) - unix_to_idx[entry_unix])
            else:
                bars_held = 1

        arch_key, arch_label = _resolve_archetype(sid, strategy_cls.category)
        tiles.append(
            MonitorTileItem(
                rank=rank,
                tier=tier,  # type: ignore[arg-type]
                pinned=is_pinned,
                composite_score=comp_score,
                strategy_id=sid,
                strategy_name=display_name,
                archetype=arch_key,
                archetype_label=arch_label,
                timeframe=tf,
                params=eff_params,
                sharpe=round(float(entry.metrics.sharpe_ratio or 0.0), 2),
                total_return_pct=round(float(entry.metrics.total_return_pct), 1),
                max_drawdown_pct=round(abs(float(entry.metrics.max_drawdown_pct)), 1),
                ret_mdd=ret_mdd,
                position_state=pos_state,  # type: ignore[arg-type]
                entry_price=entry_price,
                unrealized_pts=u_pts,
                unrealized_pct=u_pct,
                bars_held=bars_held,
                suggested_sl=suggested_sl,
                last_action=last_action,  # type: ignore[arg-type]
                last_action_time=last_action_time,
                last_action_reason=last_action_reason,
                is_fresh_signal=is_fresh,
                forming_hint=forming_hint,
                has_ea=(sid in ea_sids),
            )
        )

    tiles = _apply_family_dedup(tiles)
    monday_open_now = is_monday_open_blackout(now, instrument, blackout_minutes=60)
    macro_level_now, _, _, _, _ = evaluate_macro_guard(
        now, instrument, monday_open_active=monday_open_now
    )
    tiles = [
        _annotate_tile_chase_guard(t, last_price, primary_atr, macro_level_now)
        for t in tiles
    ]
    all_transitions.sort(key=lambda e: e.timestamp, reverse=True)
    scout_items, scouts_avail, _ = _evaluate_short_term_scouts(
        ordered_raw=ordered_raw,
        instrument=instrument,
        source_timeframe=source_timeframe,
        now=now,
        last_price=last_price,
        signal_cost=signal_cost,
    )
    summary = build_market_summary(
        tiles,
        all_transitions,
        last_price,
        scouts=scout_items,
        scouts_available=scouts_avail,
        now_utc=now,
        instrument=instrument,
    )

    # Persist to bounded thread-safe in-memory caches
    with _BOARD_CACHE_LOCK:
        if len(_SCOUT_CACHE) >= _MAX_CACHE_ENTRIES:
            _SCOUT_CACHE.pop(next(iter(_SCOUT_CACHE)), None)
        _SCOUT_CACHE[scout_key] = (scout_items, scouts_avail)

        if len(_BOARD_CACHE) >= _MAX_CACHE_ENTRIES:
            oldest_key = next(iter(_BOARD_CACHE))
            _BOARD_CACHE.pop(oldest_key, None)
        _BOARD_CACHE[cache_key] = {
            "datasource_id": datasource_id,
            "instrument": instrument,
            "contract": contract,
            "arena_id": arena_id,
            "tiles": tiles,
            "transitions": all_transitions[:12],
            "scouts": scout_items,
            "scouts_available": scouts_avail,
        }

    return MonitorBoardResponse(
        datasource_id=datasource_id,
        instrument=instrument,
        contract=contract,
        server_time=now,
        latest_bar_time=latest_bar_time,
        bar_close_time=bar_close_time,
        last_price=round(last_price, 2),
        change_24h_pct=change_24h_pct,
        atr_value=round(primary_atr, 2),
        arena_id=arena_id,
        cached=False,
        tiles=tiles,
        summary=summary,
    )
