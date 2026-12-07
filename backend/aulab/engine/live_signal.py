"""Live chart preparation, Pine-style strategy overlays, and manual signal extraction."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from aulab.data.session import TIMEFRAME_MINUTES, assign_trading_day, ensure_utc, resample_bars
from aulab.domain import (
    INSTRUMENT_PRESETS,
    InstrumentCode,
    LiveChartResponse,
    LiveOverlayPoint,
    LiveOverlaySeries,
    LiveSignalEvent,
    TradingCostModel,
)
from aulab.engine.runner import load_strategy_class, run_backtest_from_df
from aulab.strategies.builtin.chan_zhongshu import ChanZhongShuTracker


def _wilder_atr(df: pd.DataFrame, period: int) -> pd.Series:
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    prev_close = df["close"].astype(float).shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / max(1, period), adjust=False).mean()


def _wilder_rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / max(1, period), adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / max(1, period), adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, float("nan"))
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _latest_rsrs_score(ordered: pd.DataFrame, period: int, history: int) -> tuple[float, float] | None:
    """Compute the latest RSRS right-skew volatility-damped score and R^2 matching RsrsRegression."""
    need = period + history + 1
    if len(ordered) < need:
        return None
    sub = ordered.iloc[-need:].reset_index(drop=True)
    lows = sub["low"].to_numpy(dtype=float)
    highs = sub["high"].to_numpy(dtype=float)
    closes = sub["close"].to_numpy(dtype=float)
    vols = sub["volume"].to_numpy(dtype=float)

    betas = np.full(history, np.nan)
    volatilities = np.full(history, np.nan)
    last_r2 = 0.0
    for h in range(history):
        end = period + h + 1
        lo = lows[end - period : end]
        hi = highs[end - period : end]
        vo = vols[end - period : end]
        w = np.where(np.isfinite(vo) & (vo > 0), vo, 0.0)
        if np.count_nonzero(w) < 2 or np.ptp(lo[w > 0]) == 0:
            w = np.ones(period)
        x = lo - np.average(lo, weights=w)
        y = hi - np.average(hi, weights=w)
        xx = float(np.dot(w, x * x))
        yy = float(np.dot(w, y * y))
        xy = float(np.dot(w, x * y))
        betas[h] = xy / xx if xx and np.ptp(lo) else float("nan")
        last_r2 = min(1.0, xy * xy / (xx * yy)) if xx and yy else 0.0
        cl = closes[end - period - 1 : end]
        volatilities[h] = float(np.std(np.diff(cl) / cl[:-1])) if np.all(cl[:-1] != 0) else float("nan")

    if not (np.isfinite(betas[-1]) and np.isfinite(volatilities[-1])):
        return None
    valid = np.isfinite(betas) & np.isfinite(volatilities)
    if np.count_nonzero(valid) < max(3, history // 2):
        return None
    vb, vv = betas[valid], volatilities[valid]
    sigma = float(vb.std())
    if sigma <= 1e-12:
        return None
    z = (float(betas[-1]) - float(vb.mean())) / sigma
    rank = (
        np.count_nonzero(vv < volatilities[-1]) + (np.count_nonzero(vv == volatilities[-1]) + 1) / 2
    ) / len(vv)
    score = z * float(betas[-1]) * (last_r2 ** (2.0 * rank))
    return float(score), float(last_r2)


def _series_to_points(ts_unix: pd.Series, values: pd.Series, min_time: int) -> list[LiveOverlayPoint]:
    pts: list[LiveOverlayPoint] = []
    for t, v in zip(ts_unix, values, strict=True):
        if int(t) >= min_time and pd.notna(v):
            pts.append(LiveOverlayPoint(time=int(t), value=round(float(v), 4)))
    return pts


def _extract_overlays_and_hints(
    strategy_id: str,
    ordered: pd.DataFrame,
    ts_unix: pd.Series,
    min_time: int,
    params: dict[str, Any],
    atr_series: pd.Series,
    is_forming_bar: bool,
) -> tuple[list[LiveOverlaySeries], float, str | None, list[str]]:
    close = ordered["close"].astype(float)
    last_px = float(close.iloc[-1])
    last_atr = float(atr_series.iloc[-1]) if pd.notna(atr_series.iloc[-1]) else 0.0
    overlays: list[LiveOverlaySeries] = []
    hints: list[str] = []
    forming_hint: str | None = None
    sl_mult = 2.5

    if strategy_id == "builtin_intraday_breakout_atr":
        lookback = int(params.get("lookback", 12))
        sl_mult = float(params.get("atr_stop_mult", 2.5))
        ch_high = ordered["high"].astype(float).shift(1).rolling(lookback).max()
        ch_low = ordered["low"].astype(float).shift(1).rolling(lookback).min()
        overlays.append(
            LiveOverlaySeries(
                name=f"通道上沿({lookback})",
                color="#16a34a",
                line_style="dashed",
                points=_series_to_points(ts_unix, ch_high, min_time),
            )
        )
        overlays.append(
            LiveOverlaySeries(
                name=f"通道下沿({lookback})",
                color="#dc2626",
                line_style="dashed",
                points=_series_to_points(ts_unix, ch_low, min_time),
            )
        )
        hi_v = float(ch_high.iloc[-1]) if pd.notna(ch_high.iloc[-1]) else None
        lo_v = float(ch_low.iloc[-1]) if pd.notna(ch_low.iloc[-1]) else None
        if hi_v is not None and lo_v is not None:
            hints.append(f"上沿 {hi_v:.2f} (距 {hi_v - last_px:+.2f})")
            hints.append(f"下沿 {lo_v:.2f} (距 {lo_v - last_px:+.2f})")
            if is_forming_bar and last_px > hi_v:
                forming_hint = f"盘中上破 {hi_v:.2f}，等待本根收盘确认做多"
            elif is_forming_bar and last_px < lo_v:
                forming_hint = f"盘中下破 {lo_v:.2f}，等待本根收盘确认做空"

    elif strategy_id == "builtin_dual_ma_ema200":
        fast_p = int(params.get("fast_period", 10))
        slow_p = int(params.get("slow_period", 40))
        macro_p = int(params.get("ema_filter_period", 200))
        sl_mult = float(params.get("chandelier_mult", 3.5))
        ema_fast = close.ewm(span=fast_p, adjust=False).mean()
        ema_slow = close.ewm(span=slow_p, adjust=False).mean()
        ema_macro = close.ewm(span=macro_p, adjust=False).mean()
        overlays.extend(
            [
                LiveOverlaySeries(name=f"EMA({fast_p})", color="#3b82f6", points=_series_to_points(ts_unix, ema_fast, min_time)),
                LiveOverlaySeries(name=f"EMA({slow_p})", color="#f59e0b", points=_series_to_points(ts_unix, ema_slow, min_time)),
                LiveOverlaySeries(
                    name=f"EMA({macro_p})",
                    color="#a855f7",
                    line_style="dashed",
                    points=_series_to_points(ts_unix, ema_macro, min_time),
                ),
            ]
        )
        macro_v = float(ema_macro.iloc[-1])
        fast_v = float(ema_fast.iloc[-1])
        slow_v = float(ema_slow.iloc[-1])
        regime = "多头区 (> EMA200)" if last_px >= macro_v else "空头区 (< EMA200)"
        hints.append(f"宏观方向: {regime} @ {macro_v:.2f}")
        hints.append(f"EMA({fast_p})={fast_v:.2f} / EMA({slow_p})={slow_v:.2f}")
        if is_forming_bar and len(ema_fast) >= 2:
            prev_f, prev_s = float(ema_fast.iloc[-2]), float(ema_slow.iloc[-2])
            if prev_f <= prev_s and fast_v > slow_v and last_px > macro_v:
                forming_hint = "盘中快线上穿慢线（顺大势多头），等待收盘确认"
            elif prev_f >= prev_s and fast_v < slow_v and last_px < macro_v:
                forming_hint = "盘中快线下穿慢线（顺大势空头），等待收盘确认"

    elif strategy_id == "builtin_rsi_bb_reversion":
        bb_p = int(params.get("bb_period", 20))
        bb_dev = float(params.get("bb_dev", 1.5))
        rsi_p = int(params.get("rsi_period", 14))
        ema_p = int(params.get("trend_ema_period", 120))
        rsi_os = int(params.get("rsi_oversold", 40))
        rsi_ob = int(params.get("rsi_overbought", 60))
        sl_mult = float(params.get("stop_atr_mult", 2.0))

        mid = close.rolling(bb_p).mean()
        std = close.rolling(bb_p).std(ddof=0)
        top = mid + bb_dev * std
        bot = mid - bb_dev * std
        rsi = _wilder_rsi(close, rsi_p)

        overlays.extend(
            [
                LiveOverlaySeries(name="布林上轨", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, top, min_time)),
                LiveOverlaySeries(name="布林中轨", color="#f59e0b", points=_series_to_points(ts_unix, mid, min_time)),
                LiveOverlaySeries(name="布林下轨", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, bot, min_time)),
            ]
        )
        allow_long, allow_short = True, True
        if ema_p > 0:
            trend_ema = close.ewm(span=ema_p, adjust=False).mean()
            overlays.append(
                LiveOverlaySeries(name=f"EMA({ema_p})", color="#a855f7", points=_series_to_points(ts_unix, trend_ema, min_time))
            )
            ema_v = float(trend_ema.iloc[-1])
            allow_long = last_px >= ema_v
            allow_short = last_px <= ema_v
            hints.append(f"顺势过滤 EMA({ema_p}): {ema_v:.2f}")

        top_v = float(top.iloc[-1]) if pd.notna(top.iloc[-1]) else None
        bot_v = float(bot.iloc[-1]) if pd.notna(bot.iloc[-1]) else None
        mid_v = float(mid.iloc[-1]) if pd.notna(mid.iloc[-1]) else None
        rsi_v = float(rsi.iloc[-1])
        hints.append(f"RSI({rsi_p}): {rsi_v:.1f} (触发阈值 ≤{rsi_os} / ≥{rsi_ob})")
        if top_v is not None and bot_v is not None and mid_v is not None:
            hints.append(f"上/中/下轨: {top_v:.2f} / {mid_v:.2f} / {bot_v:.2f}")
            if is_forming_bar:
                if allow_long and last_px <= bot_v and rsi_v <= rsi_os:
                    forming_hint = "盘中触及布林下轨且 RSI 超卖，等待收盘确认做多"
                elif allow_short and last_px >= top_v and rsi_v >= rsi_ob:
                    forming_hint = "盘中触及布林上轨且 RSI 超买，等待收盘确认做空"

    elif strategy_id == "builtin_keltner_breakout":
        period = int(params.get("period", 20))
        ch_mult = float(params.get("channel_mult", 2.75))
        sl_mult = float(params.get("stop_mult", 5.5))
        mid = close.rolling(period).mean()
        upper = mid + ch_mult * atr_series
        lower = mid - ch_mult * atr_series
        overlays.extend(
            [
                LiveOverlaySeries(name=f"Keltner上轨({period})", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, upper, min_time)),
                LiveOverlaySeries(name=f"Keltner中线({period})", color="#f59e0b", points=_series_to_points(ts_unix, mid, min_time)),
                LiveOverlaySeries(name=f"Keltner下轨({period})", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, lower, min_time)),
            ]
        )
        up_v = float(upper.iloc[-1]) if pd.notna(upper.iloc[-1]) else None
        lo_v = float(lower.iloc[-1]) if pd.notna(lower.iloc[-1]) else None
        mid_v = float(mid.iloc[-1]) if pd.notna(mid.iloc[-1]) else None
        if up_v is not None and lo_v is not None and mid_v is not None:
            hints.append(f"上/中/下轨: {up_v:.2f} / {mid_v:.2f} / {lo_v:.2f}")
            if is_forming_bar and last_px > up_v:
                forming_hint = f"盘中突破 Keltner 上轨 {up_v:.2f}，等待收盘确认做多"
            elif is_forming_bar and last_px < lo_v:
                forming_hint = f"盘中跌破 Keltner 下轨 {lo_v:.2f}，等待收盘确认做空"

    elif strategy_id == "builtin_rsrs_timing":
        period = int(params.get("period", 18))
        history = int(params.get("history", 200))
        threshold = float(params.get("threshold", 0.55))
        stop_mult = float(params.get("atr_stop_mult", 4.5))
        sl_mult = stop_mult if stop_mult > 0 else 4.5
        rsrs_val = _latest_rsrs_score(ordered, period, history)
        if rsrs_val is not None:
            score, r2 = rsrs_val
            hints.append(f"RSRS 评分: {score:+.3f} (阈值 ±{threshold:.2f}) | R²={r2:.2f}")
            if is_forming_bar and score > threshold:
                forming_hint = f"盘中 RSRS {score:+.3f} > +{threshold:.2f}，等待收盘确认做多"
            elif is_forming_bar and score < -threshold:
                forming_hint = f"盘中 RSRS {score:+.3f} < -{threshold:.2f}，等待收盘确认做空"
        else:
            hints.append(f"RSRS 预热样本不足 (需 {period + history + 1} 根，当前 {len(ordered)} 根)")

    elif strategy_id == "builtin_chan_zhongshu":
        min_bi = int(params.get("min_bi_bars", 4))
        break_atr = float(params.get("break_atr", 0.8))
        sl_mult = float(params.get("trail_atr", 5.0))
        tracker = ChanZhongShuTracker(min_bi_bars=min_bi)
        zg_vals: list[float] = []
        zd_vals: list[float] = []
        highs = ordered["high"].astype(float).tolist()
        lows = ordered["low"].astype(float).tolist()
        closes = close.tolist()
        atrs = atr_series.tolist()
        last_leave = 0
        for h_v, l_v, c_v, a_v in zip(highs, lows, closes, atrs, strict=True):
            atr_num = float(a_v) if pd.notna(a_v) else 0.0
            _, zs_box, last_leave = tracker.step(h_v, l_v, c_v, atr_num, break_atr)
            zg_vals.append(zs_box[0] if zs_box is not None else float("nan"))
            zd_vals.append(zs_box[1] if zs_box is not None else float("nan"))

        zg_series = pd.Series(zg_vals, index=ordered.index)
        zd_series = pd.Series(zd_vals, index=ordered.index)
        overlays.extend(
            [
                LiveOverlaySeries(name="中枢上沿(ZG)", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, zg_series, min_time)),
                LiveOverlaySeries(name="中枢下沿(ZD)", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, zd_series, min_time)),
            ]
        )
        if tracker.zs is not None:
            zg_v, zd_v, _, _ = tracker.zs
            dir_text = "向上脱离(等三买)" if last_leave > 0 else ("向下脱离(等三卖)" if last_leave < 0 else "中枢震荡中")
            hints.append(f"中枢 [{zd_v:.2f} ~ {zg_v:.2f}] | {dir_text}")
            if is_forming_bar and last_leave > 0 and last_px >= zg_v:
                forming_hint = f"盘中保持在中枢上沿 {zg_v:.2f} 上方，关注底分型三买确认"
            elif is_forming_bar and last_leave < 0 and last_px <= zd_v:
                forming_hint = f"盘中压制在中枢下沿 {zd_v:.2f} 下方，关注顶分型三卖确认"

    elif strategy_id == "builtin_adx_regime_dual":
        dc_p = int(params.get("donchian_period", 30))
        ema_p = int(params.get("ema_period", 50))
        z_p = int(params.get("z_period", 20))
        sl_mult = float(params.get("trend_trail_atr", 4.0))
        dc_hi = ordered["high"].astype(float).shift(1).rolling(dc_p).max()
        dc_lo = ordered["low"].astype(float).shift(1).rolling(dc_p).min()
        ema_line = close.ewm(span=ema_p, adjust=False).mean()
        z_mean = close.rolling(z_p).mean()
        z_std = close.rolling(z_p).std(ddof=0).replace(0.0, float("nan"))
        z_series = (close - z_mean) / z_std
        overlays.extend(
            [
                LiveOverlaySeries(name=f"Donchian上轨({dc_p})", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, dc_hi, min_time)),
                LiveOverlaySeries(name=f"EMA({ema_p})", color="#3b82f6", points=_series_to_points(ts_unix, ema_line, min_time)),
                LiveOverlaySeries(name=f"Donchian下轨({dc_p})", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, dc_lo, min_time)),
            ]
        )
        hi_v = float(dc_hi.iloc[-1]) if pd.notna(dc_hi.iloc[-1]) else None
        lo_v = float(dc_lo.iloc[-1]) if pd.notna(dc_lo.iloc[-1]) else None
        z_v = float(z_series.iloc[-1]) if pd.notna(z_series.iloc[-1]) else None
        if hi_v is not None and lo_v is not None and z_v is not None:
            hints.append(f"Donchian [{lo_v:.2f} ~ {hi_v:.2f}] | Z-score({z_p})={z_v:+.2f}")
            if is_forming_bar and last_px > hi_v:
                forming_hint = f"盘中突破 Donchian 上轨 {hi_v:.2f}，关注 ADX 趋势腿做多确认"
            elif is_forming_bar and last_px < lo_v:
                forming_hint = f"盘中跌破 Donchian 下轨 {lo_v:.2f}，关注 ADX 趋势腿做空确认"

    elif strategy_id == "builtin_smc_sweep":
        lb = int(params.get("sweep_lb", 15))
        ef_p = int(params.get("ema_fast", 20))
        es_p = int(params.get("ema_slow", 60))
        sl_mult = float(params.get("trail_atr", 4.5))
        sw_hi = ordered["high"].astype(float).shift(1).rolling(lb).max()
        sw_lo = ordered["low"].astype(float).shift(1).rolling(lb).min()
        ema_f = close.ewm(span=ef_p, adjust=False).mean()
        ema_s = close.ewm(span=es_p, adjust=False).mean()
        overlays.extend(
            [
                LiveOverlaySeries(name=f"扫荡上轨({lb})", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, sw_hi, min_time)),
                LiveOverlaySeries(name=f"扫荡下轨({lb})", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, sw_lo, min_time)),
                LiveOverlaySeries(name=f"EMA({ef_p})", color="#3b82f6", points=_series_to_points(ts_unix, ema_f, min_time)),
                LiveOverlaySeries(name=f"EMA({es_p})", color="#a855f7", points=_series_to_points(ts_unix, ema_s, min_time)),
            ]
        )
        hi_v = float(sw_hi.iloc[-1]) if pd.notna(sw_hi.iloc[-1]) else None
        lo_v = float(sw_lo.iloc[-1]) if pd.notna(sw_lo.iloc[-1]) else None
        ef_v = float(ema_f.iloc[-1]) if pd.notna(ema_f.iloc[-1]) else None
        es_v = float(ema_s.iloc[-1]) if pd.notna(ema_s.iloc[-1]) else None
        if hi_v is not None and lo_v is not None and ef_v is not None and es_v is not None:
            bias_str = "多头偏置" if (ef_v > es_v and last_px > es_v) else ("空头偏置" if (ef_v < es_v and last_px < es_v) else "中性")
            hints.append(f"{bias_str} | 扫荡区间 [{lo_v:.2f} ~ {hi_v:.2f}]")
            cur_low = float(ordered["low"].iloc[-1])
            cur_high = float(ordered["high"].iloc[-1])
            cur_open = float(ordered["open"].iloc[-1])
            if is_forming_bar and ef_v > es_v and last_px > es_v and cur_low < lo_v and last_px > lo_v and last_px > cur_open:
                forming_hint = f"盘中刺穿前低 {lo_v:.2f} 后阳线收回，等待收盘确认做多"
            elif is_forming_bar and ef_v < es_v and last_px < es_v and cur_high > hi_v and last_px < hi_v and last_px < cur_open:
                forming_hint = f"盘中刺穿前高 {hi_v:.2f} 后阴线回落，等待收盘确认做空"

    elif strategy_id == "builtin_hawkes_exhaustion":
        lb = int(params.get("swing_lb", 15))
        ef_p = int(params.get("ema_fast", 15))
        es_p = int(params.get("ema_slow", 50))
        sl_mult = float(params.get("trail_atr", 5.5))
        sw_hi = ordered["high"].astype(float).shift(1).rolling(lb).max()
        sw_lo = ordered["low"].astype(float).shift(1).rolling(lb).min()
        overlays.extend(
            [
                LiveOverlaySeries(name=f"刺破上轨({lb})", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, sw_hi, min_time)),
                LiveOverlaySeries(name=f"刺破下轨({lb})", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, sw_lo, min_time)),
            ]
        )
        if es_p > 0:
            ema_f = close.ewm(span=ef_p, adjust=False).mean()
            ema_s = close.ewm(span=es_p, adjust=False).mean()
            overlays.extend(
                [
                    LiveOverlaySeries(name=f"EMA({ef_p})", color="#3b82f6", points=_series_to_points(ts_unix, ema_f, min_time)),
                    LiveOverlaySeries(name=f"EMA({es_p})", color="#a855f7", points=_series_to_points(ts_unix, ema_s, min_time)),
                ]
            )
        hi_v = float(sw_hi.iloc[-1]) if pd.notna(sw_hi.iloc[-1]) else None
        lo_v = float(sw_lo.iloc[-1]) if pd.notna(sw_lo.iloc[-1]) else None
        if hi_v is not None and lo_v is not None:
            hints.append(f"Hawkes 流动性区间 [{lo_v:.2f} ~ {hi_v:.2f}]")

    elif strategy_id == "builtin_rough_vol_hjb":
        ef_p = int(params.get("ema_fast", 15))
        es_p = int(params.get("ema_slow", 60))
        dc_lb = int(params.get("dc_lb", 20))
        rv_f = int(params.get("rv_fast", 6))
        rv_s = int(params.get("rv_slow", 48))
        er_p = int(params.get("er_period", 14))
        sl_mult = float(params.get("init_trail_atr", 6.0))
        ema_f = close.ewm(span=ef_p, adjust=False).mean()
        ema_s = close.ewm(span=es_p, adjust=False).mean()
        dc_hi = ordered["high"].astype(float).shift(1).rolling(dc_lb).max()
        dc_lo = ordered["low"].astype(float).shift(1).rolling(dc_lb).min()
        overlays.extend(
            [
                LiveOverlaySeries(name=f"突破上轨({dc_lb})", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, dc_hi, min_time)),
                LiveOverlaySeries(name=f"EMA({ef_p})", color="#3b82f6", points=_series_to_points(ts_unix, ema_f, min_time)),
                LiveOverlaySeries(name=f"EMA({es_p})", color="#a855f7", points=_series_to_points(ts_unix, ema_s, min_time)),
                LiveOverlaySeries(name=f"突破下轨({dc_lb})", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, dc_lo, min_time)),
            ]
        )
        lr = np.log((close / close.shift(1)).clip(lower=1e-9))
        rv_fast_v = lr.rolling(rv_f).std(ddof=0).iloc[-1]
        rv_slow_v = lr.rolling(rv_s).std(ddof=0).iloc[-1]
        net_chg = (close - close.shift(er_p)).abs().iloc[-1]
        path_chg = close.diff().abs().rolling(er_p).sum().iloc[-1]
        er_v = float(net_chg / path_chg) if pd.notna(net_chg) and pd.notna(path_chg) and float(path_chg) > 1e-9 else None
        if pd.notna(rv_fast_v) and pd.notna(rv_slow_v) and float(rv_slow_v) > 1e-9:
            ratio_v = float(rv_fast_v) / float(rv_slow_v)
            er_note = f" · ER({er_p})={er_v:.2f}" if er_v is not None else ""
            hints.append(f"RoughVol 比值 RV{rv_f}/RV{rv_s}={ratio_v:.2f}{er_note}")
            if is_forming_bar and ratio_v >= float(params.get("breakout_vol_ratio", 0.9)) and (er_v is None or er_v >= float(params.get("er_min", 0.32))):
                forming_hint = f"波动率聚类且趋势效率达标 (RV比={ratio_v:.2f})，关注通道突破收盘确认"

    elif strategy_id == "builtin_kobe_7in1":
        bb_p = int(params.get("bb_period", 21))
        bb_m = float(params.get("bb_mult", 1.0))
        atr1_p = int(params.get("atr1_period", 5))
        atr1_m = float(params.get("atr1_mult", 1.0))
        rf_p = max(2, int(params.get("rf_period", 20)))
        rf_m = float(params.get("rf_mult", 3.5))
        rf3_p = max(2, int(params.get("rf3_period", 14)))
        rf3_m = float(params.get("rf3_mult", 2.618))
        rf3_av = max(1, int(params.get("rf3_av_samples", 2)))
        ema_p = int(params.get("ema_filter_period", 0))
        if float(params.get("trail_atr", 0.0)) > 0:
            sl_mult = float(params["trail_atr"])
        elif float(params.get("stop_atr", 0.0)) > 0:
            sl_mult = float(params["stop_atr"])

        c_arr = close.to_numpy(dtype=float)
        h_arr = ordered["high"].astype(float).to_numpy()
        l_arr = ordered["low"].astype(float).to_numpy()
        bb_mid = close.rolling(bb_p).mean().to_numpy(dtype=float)
        bb_std = close.rolling(bb_p).std(ddof=0).to_numpy(dtype=float)
        atr1_arr = (_wilder_atr(ordered, atr1_p) * atr1_m).to_numpy(dtype=float)

        n_bars = len(c_arr)
        l1 = np.full(n_bars, np.nan)
        l2 = np.full(n_bars, np.nan)
        l3 = np.full(n_bars, np.nan)
        d1_arr = np.zeros(n_bars, dtype=int)
        d2_arr = np.zeros(n_bars, dtype=int)
        d3_arr = np.zeros(n_bars, dtype=int)

        a1 = 2.0 / (rf_p + 1.0)
        a2 = 2.0 / (rf_p * 2.0)
        a3_1 = 2.0 / (rf3_p + 1.0)
        a3_2 = 2.0 / (rf3_p * 2.0)
        a3_av = 2.0 / (rf3_av + 1.0)
        inited = False
        cur_l1 = cur_l2 = cur_raw3 = cur_l3 = 0.0
        avrng2 = smrng2 = avrng3 = smrng3 = 0.0
        cur_d1 = cur_d2 = cur_d3 = 0

        for idx in range(1, n_bars):
            if np.isnan(bb_mid[idx]) or np.isnan(bb_std[idx]) or np.isnan(atr1_arr[idx]):
                continue
            c = c_arr[idx]
            h = h_arr[idx]
            lo = l_arr[idx]
            diff = abs(c - c_arr[idx - 1])
            a1v = max(1e-9, atr1_arr[idx])
            top = bb_mid[idx] + bb_m * bb_std[idx]
            bot = bb_mid[idx] - bb_m * bb_std[idx]

            if not inited:
                cur_d1 = 1 if c >= bb_mid[idx] else -1
                cur_l1 = (lo - a1v) if cur_d1 > 0 else (h + a1v)
                avrng2 = smrng2 = diff
                avrng3 = smrng3 = diff
                cur_l2 = c
                cur_raw3 = c
                cur_l3 = c
                inited = True
            else:
                prev1 = cur_l1
                if c > top:
                    cur_l1 = max(prev1, lo - a1v)
                elif c < bot:
                    cur_l1 = min(prev1, h + a1v)
                if cur_l1 > prev1 + 1e-12:
                    cur_d1 = 1
                elif cur_l1 < prev1 - 1e-12:
                    cur_d1 = -1

                avrng2 = a1 * diff + (1.0 - a1) * avrng2
                smrng2 = a2 * avrng2 + (1.0 - a2) * smrng2
                rf2_rng = smrng2 * rf_m
                prev2 = cur_l2
                if c > prev2:
                    cur_l2 = prev2 if (c - rf2_rng) < prev2 else (c - rf2_rng)
                else:
                    cur_l2 = prev2 if (c + rf2_rng) > prev2 else (c + rf2_rng)
                if cur_l2 > prev2 + 1e-12:
                    cur_d2 = 1
                elif cur_l2 < prev2 - 1e-12:
                    cur_d2 = -1

                avrng3 = a3_1 * diff + (1.0 - a3_1) * avrng3
                smrng3 = a3_2 * avrng3 + (1.0 - a3_2) * smrng3
                rf3_rng = smrng3 * rf3_m
                prev_raw3 = cur_raw3
                if c > prev_raw3:
                    cur_raw3 = prev_raw3 if (c - rf3_rng) < prev_raw3 else (c - rf3_rng)
                else:
                    cur_raw3 = prev_raw3 if (c + rf3_rng) > prev_raw3 else (c + rf3_rng)
                prev3 = cur_l3
                if abs(cur_raw3 - prev_raw3) > 1e-12:
                    cur_l3 = a3_av * cur_raw3 + (1.0 - a3_av) * prev3
                if cur_l3 > prev3 + 1e-12:
                    cur_d3 = 1
                elif cur_l3 < prev3 - 1e-12:
                    cur_d3 = -1

            l1[idx], l2[idx], l3[idx] = cur_l1, cur_l2, cur_l3
            d1_arr[idx], d2_arr[idx], d3_arr[idx] = cur_d1, cur_d2, cur_d3

        overlays.extend(
            [
                LiveOverlaySeries(name=f"四合1 BB({bb_p})+ATR({atr1_p})", color="#f59e0b", points=_series_to_points(ts_unix, pd.Series(l1, index=ordered.index), min_time)),
                LiveOverlaySeries(name=f"四合2 RangeFilter({rf_p},{rf_m})", color="#3b82f6", points=_series_to_points(ts_unix, pd.Series(l2, index=ordered.index), min_time)),
                LiveOverlaySeries(name=f"四合3 DW-RF({rf3_p},{rf3_m})", color="#a855f7", line_style="dashed", points=_series_to_points(ts_unix, pd.Series(l3, index=ordered.index), min_time)),
            ]
        )
        if ema_p > 0:
            ema_line = close.ewm(span=ema_p, adjust=False).mean()
            overlays.append(
                LiveOverlaySeries(name=f"科比1 EMA({ema_p})", color="#10b981", line_style="dashed", points=_series_to_points(ts_unix, ema_line, min_time))
            )
        if n_bars >= 2 and inited:
            def _dir_tag(val: int) -> str:
                return "多" if val > 0 else ("空" if val < 0 else "平")

            hints.append(
                f"三线方向: 四合1={_dir_tag(int(d1_arr[-1]))} / 四合2={_dir_tag(int(d2_arr[-1]))} / 四合3={_dir_tag(int(d3_arr[-1]))}"
            )
            now_long = d1_arr[-1] == 1 and d2_arr[-1] == 1 and d3_arr[-1] == 1
            prev_long = d1_arr[-2] == 1 and d2_arr[-2] == 1 and d3_arr[-2] == 1
            now_short = d1_arr[-1] == -1 and d2_arr[-1] == -1 and d3_arr[-1] == -1
            prev_short = d1_arr[-2] == -1 and d2_arr[-2] == -1 and d3_arr[-2] == -1
            if is_forming_bar and now_long and not prev_long:
                forming_hint = "盘中四合1/2/3首次三线同向转多，等待收盘确认「机器人 v4.1 多」"
            elif is_forming_bar and now_short and not prev_short:
                forming_hint = "盘中四合1/2/3首次三线同向转空，等待收盘确认「机器人 v4.1 空」"

    elif strategy_id == "builtin_range_filter_pullback":
        bb_p = max(5, int(params.get("bb_period", 21)))
        bb_m = float(params.get("bb_mult", 1.0))
        atr1_p = max(2, int(params.get("atr1_period", 5)))
        rf_p = max(2, int(params.get("rf_period", 14)))
        rf_m = float(params.get("rf_mult", 4.25))
        macro_p = max(10, int(params.get("macro_ema", 150)))
        pull_atr = float(params.get("pullback_atr", 0.5))
        sl_mult = float(params.get("trail_atr", 4.5))

        bb_mid = close.rolling(bb_p, min_periods=bb_p).mean().to_numpy(dtype=float)
        bb_std = close.rolling(bb_p, min_periods=bb_p).std(ddof=0).to_numpy(dtype=float)
        atr1_arr = _wilder_atr(ordered, atr1_p).to_numpy(dtype=float)
        o_arr = ordered["open"].to_numpy(dtype=float)
        c_arr = close.to_numpy(dtype=float)
        h_arr = ordered["high"].to_numpy(dtype=float)
        l_arr = ordered["low"].to_numpy(dtype=float)
        n_bars = len(ordered)

        l1 = np.full(n_bars, np.nan, dtype=float)
        l2 = np.full(n_bars, np.nan, dtype=float)
        d2_arr = np.zeros(n_bars, dtype=int)

        a1 = 2.0 / (rf_p + 1.0)
        a2 = 2.0 / (rf_p * 2.0)
        inited = False
        avrng2 = smrng2 = 0.0
        cur_l1 = cur_l2 = 0.0
        cur_d2 = 0

        for idx in range(1, n_bars):
            if np.isnan(bb_mid[idx]) or np.isnan(bb_std[idx]) or np.isnan(atr1_arr[idx]):
                continue
            c = c_arr[idx]
            h = h_arr[idx]
            lo = l_arr[idx]
            diff = abs(c - c_arr[idx - 1])
            a1v = max(1e-9, atr1_arr[idx])
            top = bb_mid[idx] + bb_m * bb_std[idx]
            bot = bb_mid[idx] - bb_m * bb_std[idx]

            if not inited:
                cur_l1 = (lo - a1v) if c >= bb_mid[idx] else (h + a1v)
                avrng2 = smrng2 = diff
                cur_l2 = c
                inited = True
            else:
                prev1 = cur_l1
                if c > top:
                    cur_l1 = max(prev1, lo - a1v)
                elif c < bot:
                    cur_l1 = min(prev1, h + a1v)

                avrng2 = a1 * diff + (1.0 - a1) * avrng2
                smrng2 = a2 * avrng2 + (1.0 - a2) * smrng2
                rf_rng = smrng2 * rf_m
                prev2 = cur_l2
                if c > prev2:
                    cur_l2 = prev2 if (c - rf_rng) < prev2 else (c - rf_rng)
                else:
                    cur_l2 = prev2 if (c + rf_rng) > prev2 else (c + rf_rng)
                if cur_l2 > prev2 + 1e-12:
                    cur_d2 = 1
                elif cur_l2 < prev2 - 1e-12:
                    cur_d2 = -1

            l1[idx], l2[idx] = cur_l1, cur_l2
            d2_arr[idx] = cur_d2

        ema_macro = close.ewm(span=macro_p, adjust=False).mean()
        overlays.extend(
            [
                LiveOverlaySeries(
                    name=f"RangeFilter({rf_p},{rf_m})",
                    color="#3b82f6",
                    points=_series_to_points(ts_unix, pd.Series(l2, index=ordered.index), min_time),
                ),
                LiveOverlaySeries(
                    name=f"BB-ATR快阶梯({bb_p},{atr1_p})",
                    color="#f59e0b",
                    points=_series_to_points(ts_unix, pd.Series(l1, index=ordered.index), min_time),
                ),
                LiveOverlaySeries(
                    name=f"宏观EMA({macro_p})",
                    color="#a855f7",
                    line_style="dashed",
                    points=_series_to_points(ts_unix, ema_macro, min_time),
                ),
            ]
        )
        if n_bars >= 2 and inited:
            tol = pull_atr * last_atr
            m_last = float(ema_macro.iloc[-1])
            d2_last = int(d2_arr[-1])
            dir_txt = "多头" if d2_last > 0 else ("空头" if d2_last < 0 else "中性")
            hints.append(
                f"RF主阶梯({dir_txt}): {cur_l2:.2f} | 快阶梯: {cur_l1:.2f} | EMA({macro_p}): {m_last:.2f}"
            )
            if is_forming_bar:
                c_now, o_now, h_now, lo_now = c_arr[-1], o_arr[-1], h_arr[-1], l_arr[-1]
                if d2_last == 1 and c_now > m_last and c_now > cur_l2 and (lo_now <= cur_l1 + tol or lo_now <= cur_l2 + tol):
                    forming_hint = (
                        "盘中回踩多头阶梯支撑并收阳企稳，等待收盘确认做多"
                        if c_now > o_now
                        else "盘中触及多头阶梯支撑带，关注收盘能否转阳确认"
                    )
                elif d2_last == -1 and c_now < m_last and c_now < cur_l2 and (h_now >= cur_l1 - tol or h_now >= cur_l2 - tol):
                    forming_hint = (
                        "盘中反抽空头阶梯阻力并收阴受阻，等待收盘确认做空"
                        if c_now < o_now
                        else "盘中触及空头阶梯阻力带，关注收盘能否转阴确认"
                    )

    elif strategy_id == "builtin_weekly_twap_retest":
        sl_mult = float(params.get("trail_atr", 5.0))
        o_arr = ordered["open"].to_numpy(dtype=float)
        h_arr = ordered["high"].to_numpy(dtype=float)
        l_arr = ordered["low"].to_numpy(dtype=float)
        c_arr = close.to_numpy(dtype=float)
        ts_dt = pd.to_datetime(ordered["timestamp"], utc=True)
        n_bars = len(ordered)

        cur_twap_arr = np.full(n_bars, np.nan, dtype=float)
        prior_twap_arr = np.full(n_bars, np.nan, dtype=float)
        wk_cnt_arr = np.zeros(n_bars, dtype=int)

        cur_week: tuple[int, int] | None = None
        p_sum = 0.0
        prior_val = 0.0
        cnt = 0
        for idx in range(n_bars):
            day = assign_trading_day(ts_dt.iloc[idx].to_pydatetime(), "XAU")
            wk = day.isocalendar()[:2]
            if wk != cur_week:
                prior_val = p_sum / cnt if cnt else 0.0
                cur_week = wk
                p_sum = 0.0
                cnt = 0
            p_sum += (h_arr[idx] + l_arr[idx] + c_arr[idx]) / 3.0
            cnt += 1
            cur_twap_arr[idx] = p_sum / cnt
            prior_twap_arr[idx] = prior_val if prior_val > 0 else np.nan
            wk_cnt_arr[idx] = cnt

        overlays.extend(
            [
                LiveOverlaySeries(
                    name="本周 TWAP",
                    color="#3b82f6",
                    points=_series_to_points(ts_unix, pd.Series(cur_twap_arr, index=ordered.index), min_time),
                ),
                LiveOverlaySeries(
                    name="上周 TWAP 基准",
                    color="#a855f7",
                    line_style="dashed",
                    points=_series_to_points(ts_unix, pd.Series(prior_twap_arr, index=ordered.index), min_time),
                ),
            ]
        )
        if n_bars >= 2 and np.isfinite(prior_twap_arr[-1]):
            cur_t = float(cur_twap_arr[-1])
            prev_t = float(cur_twap_arr[-2])
            pw = float(prior_twap_arr[-1])
            bias_txt = "周度上移(偏多)" if cur_t > pw else ("周度下移(偏空)" if cur_t < pw else "平")
            hints.append(f"本周TWAP: {cur_t:.2f} | 上周基准: {pw:.2f} ({bias_txt})")
            if is_forming_bar and wk_cnt_arr[-1] >= 2:
                c_now, o_now, h_now, lo_now = c_arr[-1], o_arr[-1], h_arr[-1], l_arr[-1]
                if cur_t > pw and lo_now <= prev_t < c_now and c_now > o_now:
                    forming_hint = "盘中回踩本周 TWAP 并收阳站稳，等待收盘确认做多"
                elif cur_t < pw and h_now >= prev_t > c_now and c_now < o_now:
                    forming_hint = "盘中反抽本周 TWAP 并收阴受阻，等待收盘确认做空"

    elif strategy_id in (
        "builtin_dorsey_rvi_donchian",
        "builtin_chop_donchian",
        "builtin_variance_ratio_donchian",
        "builtin_runs_test_donchian",
    ):
        sl_mult = float(params.get("trail_atr", 5.0))
        hi20 = ordered["high"].astype(float).rolling(20).max().shift(1)
        lo20 = ordered["low"].astype(float).rolling(20).min().shift(1)
        overlays.extend(
            [
                LiveOverlaySeries(
                    name="Donchian20上轨",
                    color="#16a34a",
                    line_style="dashed",
                    points=_series_to_points(ts_unix, hi20, min_time),
                ),
                LiveOverlaySeries(
                    name="Donchian20下轨",
                    color="#dc2626",
                    line_style="dashed",
                    points=_series_to_points(ts_unix, lo20, min_time),
                ),
            ]
        )
        up_v = float(hi20.iloc[-1]) if pd.notna(hi20.iloc[-1]) else None
        lo_v = float(lo20.iloc[-1]) if pd.notna(lo20.iloc[-1]) else None
        if up_v is not None and lo_v is not None:
            hints.append(f"前20根通道: [{lo_v:.2f} ~ {up_v:.2f}]")
            if is_forming_bar and last_px > up_v:
                forming_hint = f"盘中突破前20根高点 {up_v:.2f}，等待门控与收盘确认做多"
            elif is_forming_bar and last_px < lo_v:
                forming_hint = f"盘中跌破前20根低点 {lo_v:.2f}，等待门控与收盘确认做空"

    elif strategy_id in ("builtin_atr_ratio_bulge", "builtin_dorsey_mass_index"):
        sl_mult = float(params.get("trail_atr", 5.0))
        sma20 = close.rolling(20).mean()
        ema9 = close.ewm(span=9, adjust=False).mean()
        overlays.extend(
            [
                LiveOverlaySeries(name="SMA(20)中轴", color="#f59e0b", points=_series_to_points(ts_unix, sma20, min_time)),
                LiveOverlaySeries(name="EMA(9)方向线", color="#3b82f6", line_style="dashed", points=_series_to_points(ts_unix, ema9, min_time)),
            ]
        )
        if pd.notna(sma20.iloc[-1]):
            hints.append(f"方向中轴 SMA(20): {float(sma20.iloc[-1]):.2f} | EMA(9): {float(ema9.iloc[-1]):.2f}")

    elif strategy_id == "builtin_swingarm_fib_pullback":
        sl_mult = float(params.get("trail_atr", 5.0))
        atr28 = _wilder_atr(ordered, 28)
        n_bars = len(ordered)
        c_arr = close.to_numpy(dtype=float)
        h_arr = ordered["high"].astype(float).to_numpy()
        l_arr = ordered["low"].astype(float).to_numpy()
        a28_arr = atr28.to_numpy(dtype=float)
        arm_arr = np.full(n_bars, np.nan)
        fib_arr = np.full(n_bars, np.nan)
        reg_arr = np.zeros(n_bars, dtype=int)
        side, cur_arm, cur_ext = 0, np.nan, np.nan
        for idx in range(n_bars):
            d28 = a28_arr[idx] * 5.0 if np.isfinite(a28_arr[idx]) else np.nan
            if not np.isfinite(d28):
                continue
            if side == 0:
                side, cur_arm, cur_ext = 1, c_arr[idx] - d28, h_arr[idx]
            else:
                new_side = side if side * (c_arr[idx] - cur_arm) >= 0 else -side
                cand_arm = c_arr[idx] - new_side * d28
                cand_ext = h_arr[idx] if new_side > 0 else l_arr[idx]
                if new_side == side:
                    if new_side > 0:
                        cand_arm = max(cand_arm, cur_arm)
                        cand_ext = max(cand_ext, cur_ext)
                    else:
                        cand_arm = min(cand_arm, cur_arm)
                        cand_ext = min(cand_ext, cur_ext)
                side, cur_arm, cur_ext = new_side, cand_arm, cand_ext
            arm_arr[idx] = cur_arm
            fib_arr[idx] = cur_arm + 0.618 * (cur_ext - cur_arm)
            reg_arr[idx] = side
        overlays.extend(
            [
                LiveOverlaySeries(name="SwingArm(28×5)", color="#a855f7", points=_series_to_points(ts_unix, pd.Series(arm_arr, index=ordered.index), min_time)),
                LiveOverlaySeries(name="61.8%回踩带", color="#3b82f6", line_style="dashed", points=_series_to_points(ts_unix, pd.Series(fib_arr, index=ordered.index), min_time)),
            ]
        )
        if np.isfinite(arm_arr[-1]) and np.isfinite(fib_arr[-1]):
            bias_txt = "多头波段" if reg_arr[-1] > 0 else "空头波段"
            hints.append(f"SwingArm: {float(arm_arr[-1]):.2f} | 61.8%回踩位: {float(fib_arr[-1]):.2f} ({bias_txt})")

    elif strategy_id == "builtin_robust_mad_channel":
        sl_mult = float(params.get("trail_atr", 5.0))
        med = close.rolling(30).median()
        mad = close.rolling(30).apply(lambda x: float(np.median(np.abs(x - np.median(x)))), raw=True)
        upper = med + 2.0 * 1.4826 * mad
        lower = med - 2.0 * 1.4826 * mad
        overlays.extend(
            [
                LiveOverlaySeries(name="MAD上轨(+2σ)", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, upper, min_time)),
                LiveOverlaySeries(name="Median(30)", color="#f59e0b", points=_series_to_points(ts_unix, med, min_time)),
                LiveOverlaySeries(name="MAD下轨(-2σ)", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, lower, min_time)),
            ]
        )
        if pd.notna(upper.iloc[-1]) and pd.notna(lower.iloc[-1]):
            hints.append(f"稳健MAD通道: [{float(lower.iloc[-1]):.2f} ~ {float(med.iloc[-1]):.2f} ~ {float(upper.iloc[-1]):.2f}]")

    elif strategy_id == "builtin_wavetrend_pullback":
        sl_mult = float(params.get("trail_atr", 5.0))
        ema200 = close.ewm(span=200, adjust=False).mean()
        overlays.append(
            LiveOverlaySeries(name="EMA(200)宏观线", color="#a855f7", line_style="dashed", points=_series_to_points(ts_unix, ema200, min_time))
        )
        hints.append(f"宏观方向 EMA(200): {float(ema200.iloc[-1]):.2f}")

    elif strategy_id == "builtin_madrid_ribbon_pullback":
        sl_mult = float(params.get("trail_atr", 5.0))
        ema20 = close.ewm(span=20, adjust=False).mean()
        ema30 = close.ewm(span=30, adjust=False).mean()
        ema100 = close.ewm(span=100, adjust=False).mean()
        overlays.extend(
            [
                LiveOverlaySeries(name="EMA(20)收回线", color="#3b82f6", points=_series_to_points(ts_unix, ema20, min_time)),
                LiveOverlaySeries(name="EMA(30)回踩线", color="#f59e0b", line_style="dashed", points=_series_to_points(ts_unix, ema30, min_time)),
                LiveOverlaySeries(name="EMA(100)慢线", color="#a855f7", line_style="dashed", points=_series_to_points(ts_unix, ema100, min_time)),
            ]
        )
        hints.append(f"Madrid 丝带: EMA20={float(ema20.iloc[-1]):.2f} / EMA30={float(ema30.iloc[-1]):.2f} / EMA100={float(ema100.iloc[-1]):.2f}")

    elif strategy_id in ("builtin_demark_rei_retest", "builtin_cci100_regime_hook"):
        sl_mult = float(params.get("trail_atr", 5.0))
        sma20 = close.rolling(20).mean()
        overlays.append(
            LiveOverlaySeries(name="SMA(20)参考中轴", color="#f59e0b", line_style="dashed", points=_series_to_points(ts_unix, sma20, min_time))
        )
        if pd.notna(sma20.iloc[-1]):
            hints.append(f"参考中轴 SMA(20): {float(sma20.iloc[-1]):.2f}")

    elif strategy_id in (
        "builtin_chande_qstick_trend",
        "builtin_calm_atr_qstick",
        "builtin_ehlers_rvi_vigor",
    ):
        sl_mult = float(params.get("trail_atr", 5.0))
        sma48 = close.rolling(48).mean()
        overlays.append(
            LiveOverlaySeries(name="SMA(48)趋势中轴", color="#f59e0b", line_style="dashed", points=_series_to_points(ts_unix, sma48, min_time))
        )
        if pd.notna(sma48.iloc[-1]):
            q10 = float((close - ordered["open"]).tail(10).mean())
            q_ratio = q10 / last_atr if last_atr > 1e-9 else 0.0
            hints.append(f"SMA(48): {float(sma48.iloc[-1]):.2f} | 10-Bar Qstick/ATR: {q_ratio:+.2f}")

    elif strategy_id == "builtin_supertrend_iar_trend":
        sl_mult = float(params.get("trail_atr", 5.0))
        sma48 = close.rolling(48).mean()
        atr10 = _wilder_atr(ordered, 10).to_numpy(dtype=float)
        hl2 = ((ordered["high"] + ordered["low"]) * 0.5).to_numpy(dtype=float)
        c_arr = close.to_numpy(dtype=float)
        n_bars = len(ordered)
        st_arr = np.full(n_bars, np.nan, dtype=float)
        st_dir = 0
        st_up = st_lo = 0.0
        for idx in range(n_bars):
            if idx < 10 or not np.isfinite(atr10[idx]):
                continue
            bu = hl2[idx] + 3.0 * atr10[idx]
            bl = hl2[idx] - 3.0 * atr10[idx]
            if st_dir == 0:
                st_dir = -1
                st_up, st_lo = bu, bl
            else:
                prev_c = c_arr[idx - 1]
                st_up = min(bu, st_up) if prev_c <= st_up else bu
                st_lo = max(bl, st_lo) if prev_c >= st_lo else bl
                if st_dir < 0 and c_arr[idx] > st_up:
                    st_dir = 1
                elif st_dir > 0 and c_arr[idx] < st_lo:
                    st_dir = -1
            st_arr[idx] = st_lo if st_dir > 0 else st_up
        overlays.extend(
            [
                LiveOverlaySeries(name="Supertrend(10,3)", color="#10b981", points=_series_to_points(ts_unix, pd.Series(st_arr, index=ordered.index), min_time)),
                LiveOverlaySeries(name="SMA(48)过滤线", color="#f59e0b", line_style="dashed", points=_series_to_points(ts_unix, sma48, min_time)),
            ]
        )
        if np.isfinite(st_arr[-1]):
            hints.append(f"Supertrend(10,3): {float(st_arr[-1]):.2f} ({'多头' if st_dir > 0 else '空头'})")

    elif strategy_id == "builtin_monthly_open_week_ib":
        sl_mult = float(params.get("trail_atr", 5.0))
        ts_list = pd.to_datetime(ordered["timestamp"], utc=True)
        day_keys = [assign_trading_day(ts.to_pydatetime(), "XAU") for ts in ts_list]
        ib_hi = np.full(len(ordered), np.nan, dtype=float)
        ib_lo = np.full(len(ordered), np.nan, dtype=float)
        cur_day = None
        started_boundary = False
        cur_d_hi = cur_d_lo = 0.0
        cur_month: tuple[int, int] | None = None
        full_month = False
        week_days: list[tuple[float, float]] = []
        levels: tuple[float, float] | None = None
        h_arr = ordered["high"].to_numpy(dtype=float)
        l_arr = ordered["low"].to_numpy(dtype=float)
        for idx, dkey in enumerate(day_keys):
            sealed = None
            if dkey == cur_day:
                cur_d_hi = max(cur_d_hi, h_arr[idx])
                cur_d_lo = min(cur_d_lo, l_arr[idx])
            else:
                if started_boundary and cur_day is not None:
                    sealed = (cur_d_hi, cur_d_lo)
                started_boundary = cur_day is not None
                cur_day = dkey
                cur_d_hi, cur_d_lo = h_arr[idx], l_arr[idx]
            mkey = (dkey.year, dkey.month)
            if mkey != cur_month:
                full_month = cur_month is not None
                cur_month = mkey
                week_days.clear()
                levels = None
            elif full_month and sealed is not None and len(week_days) < 5:
                week_days.append(sealed)
                if len(week_days) == 5:
                    levels = (max(x[0] for x in week_days), min(x[1] for x in week_days))
            if levels is not None:
                ib_hi[idx], ib_lo[idx] = levels
        overlays.extend(
            [
                LiveOverlaySeries(name="月度首周IB上沿", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, pd.Series(ib_hi, index=ordered.index), min_time)),
                LiveOverlaySeries(name="月度首周IB下沿", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, pd.Series(ib_lo, index=ordered.index), min_time)),
            ]
        )
        if np.isfinite(ib_hi[-1]) and np.isfinite(ib_lo[-1]):
            hints.append(f"当月首周 IB 区间: [{float(ib_lo[-1]):.2f} ~ {float(ib_hi[-1]):.2f}]")

    elif strategy_id in (
        "builtin_soldiers_elder_power",
        "builtin_tr_drift_parabolic_sar",
        "builtin_vr4_tr_drift",
    ):
        sl_mult = float(params.get("trail_atr", 5.0))
        hi20 = ordered["high"].shift(1).rolling(20).max()
        lo20 = ordered["low"].shift(1).rolling(20).min()
        overlays.extend(
            [
                LiveOverlaySeries(name="20周期突破上轨", color="#16a34a", line_style="dashed", points=_series_to_points(ts_unix, hi20, min_time)),
                LiveOverlaySeries(name="20周期突破下轨", color="#dc2626", line_style="dashed", points=_series_to_points(ts_unix, lo20, min_time)),
            ]
        )
        if pd.notna(hi20.iloc[-1]) and pd.notna(lo20.iloc[-1]):
            hints.append(f"20期结构通道: [{float(lo20.iloc[-1]):.2f} ~ {float(hi20.iloc[-1]):.2f}]")

    elif strategy_id in ("builtin_clv_tr_drift", "builtin_bop_vr4_commitment"):
        sl_mult = float(params.get("trail_atr", 5.0))
        sma10 = close.rolling(10).mean()
        overlays.append(
            LiveOverlaySeries(name="10周期短轴参考", color="#3b82f6", line_style="dashed", points=_series_to_points(ts_unix, sma10, min_time))
        )
        h_s = ordered["high"].tail(10)
        l_s = ordered["low"].tail(10)
        c_s = close.tail(10)
        o_s = ordered["open"].tail(10)
        rng = (h_s - l_s).replace(0, np.nan)
        bop10 = float(((c_s - o_s) / rng).fillna(0.0).mean())
        clv10 = float(((2.0 * c_s - h_s - l_s) / rng).fillna(0.0).mean())
        hints.append(f"10-Bar CLV: {clv10:+.2f} | BOP: {bop10:+.2f}")

    elif strategy_id == "builtin_first2h_ib_clv_st":
        st_mult = float(params.get("st_mult", 4.5))
        sl_mult = st_mult
        atr14 = _wilder_atr(ordered, 14).to_numpy(dtype=float)
        hl2 = ((ordered["high"] + ordered["low"]) * 0.5).to_numpy(dtype=float)
        c_arr = close.to_numpy(dtype=float)
        st_arr = np.full(len(ordered), np.nan, dtype=float)
        st_dir = 0
        st_up = st_lo = 0.0
        for idx in range(len(ordered)):
            if idx < 14 or not np.isfinite(atr14[idx]):
                continue
            bu = hl2[idx] + st_mult * atr14[idx]
            bl = hl2[idx] - st_mult * atr14[idx]
            if st_dir == 0:
                st_dir = -1
                st_up, st_lo = bu, bl
            else:
                prev_c = c_arr[idx - 1]
                st_up = min(bu, st_up) if prev_c <= st_up else bu
                st_lo = max(bl, st_lo) if prev_c >= st_lo else bl
                if st_dir < 0 and c_arr[idx] > st_up:
                    st_dir = 1
                elif st_dir > 0 and c_arr[idx] < st_lo:
                    st_dir = -1
            st_arr[idx] = st_lo if st_dir > 0 else st_up
        overlays.append(
            LiveOverlaySeries(
                name=f"SuperTrend(14,{st_mult:g})",
                color="#10b981",
                points=_series_to_points(ts_unix, pd.Series(st_arr, index=ordered.index), min_time),
            )
        )
        h6 = ordered["high"].tail(6)
        l6 = ordered["low"].tail(6)
        c6 = close.tail(6)
        r6 = (h6 - l6).replace(0, np.nan)
        clv6_val = float(((2.0 * c6 - h6 - l6) / r6).fillna(0.0).mean())
        hints.append(
            f"首2h IB × CLV(6): {clv6_val:+.2f} | 宽SuperTrend: {'多头' if st_dir > 0 else '空头'}"
        )

    elif strategy_id in ("builtin_contango_tr_drift_chand", "builtin_contango_tr_drift_st"):
        sl_mult = float(
            params.get("trail_atr", 5.0)
            if strategy_id == "builtin_contango_tr_drift_chand"
            else params.get("st_mult", 3.0)
        )
        sma48 = close.rolling(48).mean()
        overlays.append(
            LiveOverlaySeries(
                name="SMA(48)趋势中轴",
                color="#f59e0b",
                line_style="dashed",
                points=_series_to_points(ts_unix, sma48, min_time),
            )
        )
        atr5 = _wilder_atr(ordered, 5)
        atr20 = _wilder_atr(ordered, 20)
        ratio = (
            float(atr5.iloc[-1]) / float(atr20.iloc[-1])
            if pd.notna(atr5.iloc[-1]) and pd.notna(atr20.iloc[-1]) and float(atr20.iloc[-1]) > 1e-9
            else 1.0
        )
        hints.append(f"ATR(5)/ATR(20): {ratio:.2f} ({'升水压缩<0.85' if ratio < 0.85 else '常规/贴水'})")

    elif strategy_id == "builtin_calm_l1_median_st":
        sl_mult = float(params.get("st_mult", 4.5))
        med12 = close.rolling(12).median()
        med48 = close.rolling(48).median()
        overlays.extend(
            [
                LiveOverlaySeries(
                    name="L1中位数(12)",
                    color="#3b82f6",
                    points=_series_to_points(ts_unix, med12, min_time),
                ),
                LiveOverlaySeries(
                    name="L1中位数(48)",
                    color="#f59e0b",
                    line_style="dashed",
                    points=_series_to_points(ts_unix, med48, min_time),
                ),
            ]
        )
        if pd.notna(med12.iloc[-1]) and pd.notna(med48.iloc[-1]):
            hints.append(
                f"L1 Median(12/48): {float(med12.iloc[-1]):.2f} / {float(med48.iloc[-1]):.2f}"
            )

    elif strategy_id in (
        "builtin_mtf_6h_calm_qstick_st",
        "builtin_mtf_6h_stoch_lock_st",
        "builtin_mtf_8h_ehlers_rvi_sar",
        "builtin_mtf_8h_contango_qstick_st",
        "builtin_mtf_12h_dual_clv_wicksar",
        "builtin_mtf_1d_wick_sar",
        "builtin_mtf_1d_dual_clv_wicksar",
    ):
        sl_mult = float(params.get("exit_width", 2.5))
        cadence_map = {
            "builtin_mtf_6h_calm_qstick_st": ("6H", 120),
            "builtin_mtf_6h_stoch_lock_st": ("6H", 120),
            "builtin_mtf_8h_ehlers_rvi_sar": ("8H", 160),
            "builtin_mtf_8h_contango_qstick_st": ("8H", 192),
            "builtin_mtf_12h_dual_clv_wicksar": ("12H", 120),
            "builtin_mtf_1d_wick_sar": ("1d", 240),
            "builtin_mtf_1d_dual_clv_wicksar": ("1d", 240),
        }
        cadence_label, ma_len = cadence_map[strategy_id]
        macro_ma = close.rolling(min(ma_len, max(20, len(close) // 2))).mean()
        overlays.append(
            LiveOverlaySeries(
                name=f"{cadence_label} 宏观参考轴",
                color="#a855f7",
                line_style="dashed",
                points=_series_to_points(ts_unix, macro_ma, min_time),
            )
        )
        hints.append(f"托管周期: {cadence_label} (+0h 交易日整点封柱) | 初始止损宽度: {sl_mult:g} ATR")

    elif "ema_filter_period" in params and int(params.get("ema_filter_period", 0)) > 0:
        macro_p = int(params["ema_filter_period"])
        ema_macro = close.ewm(span=macro_p, adjust=False).mean()
        overlays.append(
            LiveOverlaySeries(name=f"EMA({macro_p})", color="#a855f7", line_style="dashed", points=_series_to_points(ts_unix, ema_macro, min_time))
        )

    hints.append(f"ATR({int(params.get('atr_period', 14))}): {last_atr:.2f}")
    return overlays, sl_mult, forming_hint, hints


def build_live_chart_snapshot(
    raw_df: pd.DataFrame,
    strategy_code: str,
    instrument: InstrumentCode,
    contract: str,
    timeframe: str,
    source_timeframe: str,
    user_params: dict[str, Any] | None = None,
    manual_lots: float = 0.04,
    lot_oz: float = 100.0,
    now_utc: datetime | None = None,
    max_display_bars: int = 360,
    trade_start_time: datetime | None = None,
) -> LiveChartResponse:
    """Resample recent bars, evaluate closed-bar signals, and build Pine-like overlays."""
    if raw_df.empty:
        raise ValueError("No recent bars available for live chart")

    now = ensure_utc(now_utc) if now_utc is not None else datetime.now(UTC)
    df = raw_df.sort_values("timestamp").reset_index(drop=True)
    if timeframe != source_timeframe:
        df = resample_bars(df, instrument, timeframe)
    if df.empty:
        raise ValueError("No bars remain after resampling to target timeframe")

    ordered = df.sort_values("timestamp").reset_index(drop=True)
    ts_series = pd.to_datetime(ordered["timestamp"], utc=True)
    ts_unix = pd.Series([int(ts.timestamp()) for ts in ts_series], index=ordered.index)

    bar_minutes = TIMEFRAME_MINUTES.get(timeframe, 15)
    src_minutes = TIMEFRAME_MINUTES.get(source_timeframe, 1)
    latest_bar_time = ts_series.iloc[-1].to_pydatetime()
    bar_close_time = latest_bar_time + timedelta(minutes=bar_minutes)
    is_forming_bar = now < bar_close_time
    # Guard against premature close when PG finer-bar ingestion lags slightly past the bar boundary.
    if not is_forming_bar and src_minutes < bar_minutes and len(raw_df) > len(ordered):
        latest_raw_ts = pd.to_datetime(raw_df["timestamp"], utc=True).max().to_pydatetime()
        expected_last_subbar = bar_close_time - timedelta(minutes=src_minutes)
        if latest_raw_ts < expected_last_subbar and (now - bar_close_time) <= timedelta(seconds=60):
            is_forming_bar = True

    closed_df = ordered.iloc[:-1].reset_index(drop=True) if (is_forming_bar and len(ordered) >= 2) else ordered
    last_closed_ts = pd.to_datetime(closed_df["timestamp"], utc=True).iloc[-1]
    last_closed_unix = int(last_closed_ts.timestamp())

    strategy_cls = load_strategy_class(strategy_code)
    eff_params: dict[str, Any] = {spec.name: spec.default for spec in strategy_cls.param_specs}
    if user_params:
        eff_params.update(user_params)

    atr_period = int(eff_params.get("atr_period", 14))
    atr_series = _wilder_atr(ordered, atr_period)
    atr_by_unix = {int(t): float(v) for t, v in zip(ts_unix, atr_series, strict=True) if pd.notna(v)}

    display_slice = ordered.iloc[-max_display_bars:].reset_index(drop=True)
    min_display_unix = int(pd.to_datetime(display_slice["timestamp"], utc=True).iloc[0].timestamp())

    overlays, sl_mult, forming_hint, hint_details = _extract_overlays_and_hints(
        strategy_id=strategy_cls.strategy_id,
        ordered=ordered,
        ts_unix=ts_unix,
        min_time=min_display_unix,
        params=eff_params,
        atr_series=atr_series,
        is_forming_bar=is_forming_bar,
    )

    # Simulate signals strictly on closed bars with non-restrictive margin so signals are never dropped.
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
    raw_signals: list[dict[str, Any]] = []
    if len(closed_df) >= 2:
        run_backtest_from_df(
            bars_df=closed_df,
            strategy_cls=strategy_cls,
            instrument=instrument,
            timeframe=timeframe,
            cost=signal_cost,
            user_params=eff_params,
            close_on_end=False,
            trade_start_time=ensure_utc(trade_start_time) if trade_start_time is not None else None,
            signal_events_out=raw_signals,
        )

    signals: list[LiveSignalEvent] = []
    pos_state = "FLAT"
    reversion_ids = {
        "builtin_rsi_bb_reversion",
        "builtin_bollinger_reversion",
        "builtin_safe_martingale",
    }
    is_reversion = strategy_cls.strategy_id in reversion_ids
    valid_window_min = max(2, bar_minutes * (2 if timeframe in ("1m", "5m") else 1))

    for ev in raw_signals:
        ev_ts = ensure_utc(ev["timestamp"])
        ev_unix = int(ev_ts.timestamp())
        action = str(ev["action"])
        px = float(ev["price"])
        bar_atr = atr_by_unix.get(ev_unix, float(atr_series.iloc[-1]))
        sl_dist = bar_atr * sl_mult
        confirmed_at = ev_ts + timedelta(minutes=bar_minutes)
        chase_mult = 0.15 if is_reversion else 0.35

        prev_pos = ev.get("prev_pos")
        target_pos = ev.get("target_pos")
        is_partial_reduce = (
            prev_pos is not None
            and target_pos is not None
            and prev_pos * target_pos > 0
            and abs(target_pos) < abs(prev_pos)
        )

        if is_partial_reduce:
            # Dual-engine partial reduction (e.g. +2 -> +1 or -2 -> -1) keeps the existing side.
            pos_state = "LONG" if target_pos > 0 else "SHORT"
            sl_px = round(px - sl_dist, 2) if pos_state == "LONG" else round(px + sl_dist, 2)
            order_type = "多头减仓 (Reduce Long)" if pos_state == "LONG" else "空头减仓 (Reduce Short)"
            entry_low = None
            entry_high = None
            valid_until = confirmed_at + timedelta(minutes=min(15, valid_window_min))
        elif action == "BUY":
            pos_state = "LONG"
            sl_px = round(px - sl_dist, 2)
            order_type = "限价买单 (Buy Limit)" if is_reversion else "市价买单 (Buy Market)"
            low_bound = min(px, max(sl_px + 0.4 * bar_atr, px - 0.5 * bar_atr))
            entry_low = round(low_bound, 2)
            entry_high = round(px + chase_mult * bar_atr, 2)
            valid_until = confirmed_at + timedelta(minutes=valid_window_min)
        elif action == "SELL":
            pos_state = "SHORT"
            sl_px = round(px + sl_dist, 2)
            order_type = "限价卖单 (Sell Limit)" if is_reversion else "市价卖单 (Sell Market)"
            high_bound = max(px, min(sl_px - 0.4 * bar_atr, px + 0.5 * bar_atr))
            entry_low = round(px - chase_mult * bar_atr, 2)
            entry_high = round(high_bound, 2)
            valid_until = confirmed_at + timedelta(minutes=valid_window_min)
        else:
            pos_state = "FLAT"
            sl_px = None
            order_type = "市价平仓 (Close Market)"
            entry_low = None
            entry_high = None
            valid_until = confirmed_at + timedelta(minutes=min(15, valid_window_min))

        signals.append(
            LiveSignalEvent(
                id=f"{strategy_cls.strategy_id}:{timeframe}:{ev_unix}:{action}",
                timestamp=ev_ts,
                bar_time=ev_unix,
                action=action,  # type: ignore[arg-type]
                price=round(px, 2),
                sl_price=sl_px,
                order_type=order_type,
                entry_low=entry_low,
                entry_high=entry_high,
                valid_until=valid_until,
                reason=str(ev.get("reason", "")),
                is_latest_bar=(ev_unix == last_closed_unix),
            )
        )

    display_signals = [s for s in signals if s.bar_time >= min_display_unix][-30:]
    latest_signal = signals[-1] if (signals and signals[-1].is_latest_bar) else None

    last_price = float(ordered.iloc[-1]["close"])
    atr_value = float(atr_series.iloc[-1]) if pd.notna(atr_series.iloc[-1]) else 0.0
    sl_distance = round(atr_value * sl_mult, 2)
    est_risk_usd = round(sl_distance * manual_lots * lot_oz, 2)

    compact_bars: list[dict[str, float | int]] = [
        {
            "time": int(pd.Timestamp(ts).tz_convert("UTC").timestamp()) if pd.Timestamp(ts).tzinfo else int(ts.timestamp()),
            "open": round(float(o), 2),
            "high": round(float(h), 2),
            "low": round(float(low_px), 2),
            "close": round(float(c), 2),
            "volume": round(float(v), 2),
        }
        for ts, o, h, low_px, c, v in zip(
            pd.to_datetime(display_slice["timestamp"], utc=True),
            display_slice["open"],
            display_slice["high"],
            display_slice["low"],
            display_slice["close"],
            display_slice["volume"],
            strict=True,
        )
    ]

    return LiveChartResponse(
        instrument=instrument,
        contract=contract,
        timeframe=timeframe,
        strategy_id=strategy_cls.strategy_id,
        strategy_name=strategy_cls.strategy_name,
        server_time=now,
        latest_bar_time=latest_bar_time,
        bar_close_time=bar_close_time,
        is_forming_bar=is_forming_bar,
        last_price=round(last_price, 2),
        atr_value=round(atr_value, 2),
        suggested_sl_distance=sl_distance,
        manual_lots=manual_lots,
        lot_oz=lot_oz,
        estimated_risk_usd=est_risk_usd,
        suggested_long_sl=round(last_price - sl_distance, 2),
        suggested_short_sl=round(last_price + sl_distance, 2),
        position_state=pos_state,  # type: ignore[arg-type]
        latest_signal=latest_signal,
        forming_hint=forming_hint,
        hint_details=hint_details,
        bars=compact_bars,
        overlays=overlays,
        signals=display_signals,
    )
