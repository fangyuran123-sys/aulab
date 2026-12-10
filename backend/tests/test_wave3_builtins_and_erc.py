"""Deterministic offline tests for Wave-3 promoted builtins, MTF sealer, EAs, and WF-ERC allocator."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from aulab.api.routes import _EA_METADATA, _EA_MT5_DIR
from aulab.domain import INSTRUMENT_PRESETS, EquityPoint
from aulab.engine.live_signal import _extract_overlays_and_hints, _wilder_atr
from aulab.engine.monitor_board import _STRATEGY_ARCHETYPE_MAP
from aulab.engine.portfolio import (
    PortfolioLegInput,
    _solve_shrunk_erc_weights,
    analyze_portfolio_legs,
)
from aulab.engine.runner import run_backtest_from_df, validate_strategy_source
from aulab.strategies.builtin import BUILTIN_STRATEGIES
from aulab.strategies.builtin._mtf_sealer import BucketSealer

WAVE3_SPECS: tuple[tuple[str, str, int], ...] = (
    ("builtin_first2h_ib_clv_st", "AuLab_First2hIbClvSt_XAU_1h.mq5", 202641),
    ("builtin_contango_tr_drift_chand", "AuLab_ContangoTrDriftChand_XAU_1h.mq5", 202642),
    ("builtin_contango_tr_drift_st", "AuLab_ContangoTrDriftSt_XAU_1h.mq5", 202643),
    ("builtin_calm_l1_median_st", "AuLab_CalmL1MedianSt_XAU_1h.mq5", 202644),
    ("builtin_mtf_6h_calm_qstick_st", "AuLab_Mtf6hCalmQstickSt_XAU_1h.mq5", 202645),
    ("builtin_mtf_6h_stoch_lock_st", "AuLab_Mtf6hStochLockSt_XAU_1h.mq5", 202646),
    ("builtin_mtf_8h_ehlers_rvi_sar", "AuLab_Mtf8hEhlersRviSar_XAU_1h.mq5", 202647),
    ("builtin_mtf_8h_contango_qstick_st", "AuLab_Mtf8hContangoQstickSt_XAU_1h.mq5", 202648),
    ("builtin_mtf_12h_dual_clv_wicksar", "AuLab_Mtf12hDualClvWicksar_XAU_1h.mq5", 202649),
    ("builtin_mtf_1d_wick_sar", "AuLab_Mtf1dWickSar_XAU_1h.mq5", 202650),
    ("builtin_mtf_1d_dual_clv_wicksar", "AuLab_Mtf1dDualClvWicksar_XAU_1h.mq5", 202651),
)


def _synthetic_xau_1h_bars(n: int = 1600) -> pd.DataFrame:
    """Build deterministic zero-volume synthetic 1h bars skipping XAU weekends."""
    ts = datetime(2025, 1, 2, 0, 0, tzinfo=UTC)
    rows = []
    px = 2600.0
    i = 0
    while len(rows) < n:
        # Skip Saturday and Sunday before 22:00 UTC to mirror XAU session cadence.
        if ts.weekday() == 5 or (ts.weekday() == 6 and ts.hour < 22):
            ts += timedelta(hours=1)
            continue
        drift = 1.6 * math.sin(i / 40.0) + (0.9 if (i // 120) % 2 == 0 else -0.7)
        o = px
        c = max(1500.0, o + drift)
        span = abs(drift) + 2.8 + 0.5 * (i % 5)
        h = max(o, c) + 0.35 * span
        lo = min(o, c) - 0.35 * span
        rows.append(
            {
                "timestamp": ts,
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 0.0,
            }
        )
        px = c
        i += 1
        ts += timedelta(hours=1)
    return pd.DataFrame(rows)


@pytest.mark.parametrize(("strategy_id", "ea_filename", "magic"), WAVE3_SPECS)
def test_wave3_registration_sandbox_and_ea_metadata(
    strategy_id: str, ea_filename: str, magic: int
) -> None:
    assert strategy_id in BUILTIN_STRATEGIES
    assert strategy_id in _STRATEGY_ARCHETYPE_MAP
    assert ea_filename in _EA_METADATA
    meta = _EA_METADATA[ea_filename]
    assert meta["strategy_id"] == strategy_id
    assert meta["hedging_magic"] == magic

    # Verify strategy source passes AST sandbox validator cleanly.
    cls = BUILTIN_STRATEGIES[strategy_id]
    mod_path = Path(cls.__module__.replace(".", "/") + ".py")
    src = (Path(__file__).resolve().parents[1] / mod_path).read_text(encoding="utf-8")
    validate_strategy_source(src)

    ea_path: Path = _EA_MT5_DIR / ea_filename
    assert ea_path.is_file()
    raw = ea_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "MT5 EA must carry UTF-8 BOM"
    text = raw.decode("utf-8-sig")
    assert f"InpMagicNumber           = {magic};" in text
    assert strategy_id in text


@pytest.mark.parametrize(("strategy_id", "_ea", "_magic"), WAVE3_SPECS)
def test_wave3_zero_volume_smoke_backtest_and_overlays(
    strategy_id: str, _ea: str, _magic: int
) -> None:
    df = _synthetic_xau_1h_bars(1600)
    cls = BUILTIN_STRATEGIES[strategy_id]
    cost = INSTRUMENT_PRESETS["XAU"].default_cost
    result, _bars, _logs = run_backtest_from_df(
        bars_df=df,
        strategy_cls=cls,
        instrument="XAU",
        timeframe="1h",
        cost=cost,
        user_params={spec.name: spec.default for spec in cls.param_specs},
    )
    assert result.metrics is not None
    assert result.metrics.sharpe_ratio is None or math.isfinite(result.metrics.sharpe_ratio)

    ts_unix = pd.Series([int(ts.timestamp()) for ts in df["timestamp"]], index=df.index)
    atr_series = _wilder_atr(df, 14)
    overlays, sl_mult, _forming, hints = _extract_overlays_and_hints(
        ordered=df,
        ts_unix=ts_unix,
        min_time=int(ts_unix.iloc[0]),
        strategy_id=strategy_id,
        params={spec.name: spec.default for spec in cls.param_specs},
        atr_series=atr_series,
        is_forming_bar=False,
    )
    assert sl_mult > 0
    assert len(overlays) >= 1
    assert len(hints) >= 2


def test_mtf_bucket_sealer_seals_causally_on_terminals() -> None:
    sealer = BucketSealer("XAU", 8)
    start = datetime(2025, 1, 5, 22, 0, tzinfo=UTC)  # Sunday 17:00 NY = XAU Trading Day start
    sealed_bars = []
    for h in range(24):
        ts = start + timedelta(hours=h)
        sealed_bars.extend(sealer.push(ts, 2600.0 + h, 2605.0 + h, 2595.0 + h, 2601.0 + h))
    assert len(sealed_bars) == 3
    assert sealer.scheduled_count == 3
    assert sealer.fallback_count == 0
    assert sealed_bars[0].opening == 2600.0
    assert sealed_bars[0].close == 2608.0


@pytest.mark.parametrize("allocation_mode", ["wf_erc", "wf_erc_deadband"])
def test_wf_erc_starts_at_the_first_common_bar(allocation_mode: str) -> None:
    start = datetime(2025, 1, 2, 12, tzinfo=UTC)
    timestamps = [start, start + timedelta(hours=1), start + timedelta(days=1)]

    def nav(day_one_close: float) -> list[float]:
        points = [
            EquityPoint(timestamp=ts, equity=equity, cash=equity, drawdown_pct=0.0)
            for ts, equity in zip(timestamps, [1.0, day_one_close, 1.2], strict=True)
        ]
        legs = [
            PortfolioLegInput(
                label=label, strategy_id=label, strategy_name=label, timeframe="1h",
                currency="USD", weight=1.0, equity_curve=points, total_trades=0,
            )
            for label in ("A", "B")
        ]
        result = analyze_portfolio_legs(legs, base_capital=1.0, allocation_mode=allocation_mode)
        return [point.portfolio_equity for point in result.curve]

    assert nav(1.1) == pytest.approx([1.0, 1.1, 1.2])
    assert nav(0.9)[0] == pytest.approx(1.0)


def test_wf_erc_solver_and_deadband_causality() -> None:
    rng = np.random.default_rng(42)
    n_days = 340
    # Construct 3 legs with distinct volatilities (1x, 2x, 3x) so ERC must assign unequal weights.
    r1 = rng.normal(0.0005, 0.004, size=n_days)
    r2 = rng.normal(0.0006, 0.009, size=n_days)
    r3 = rng.normal(0.0004, 0.015, size=n_days)
    rets = np.column_stack([r1, r2, r3])

    w = _solve_shrunk_erc_weights(rets)
    assert math.isclose(float(w.sum()), 1.0, rel_tol=1e-6)
    assert w[0] > w[1] > w[2] > 0.0

    # Build synthetic daily equity curves spanning > 11 months.
    start = datetime(2025, 1, 2, 12, 0, tzinfo=UTC)
    curves = []
    for col in range(3):
        nav = 10000.0
        pts: list[EquityPoint] = []
        peak = nav
        for i in range(n_days):
            nav *= 1.0 + float(rets[i, col])
            peak = max(peak, nav)
            pts.append(
                EquityPoint(
                    timestamp=start + timedelta(days=i),
                    equity=nav,
                    cash=nav,
                    drawdown_pct=(peak - nav) / peak * 100.0,
                )
            )
        curves.append(pts)

    legs = [
        PortfolioLegInput(
            label=f"Leg {k + 1}",
            strategy_id=f"s_{k + 1}",
            strategy_name=f"Strat {k + 1}",
            timeframe="1h",
            currency="USD",
            weight=1.0,
            equity_curve=curves[k],
            total_trades=20,
        )
        for k in range(3)
    ]

    plain = analyze_portfolio_legs(
        legs,
        base_capital=10000.0,
        allocation_mode="wf_erc",
        erc_lookback_days=120,
        deadband_pct=0.0,
        rebalance_turnover_bps=5.0,
    )
    deadband = analyze_portfolio_legs(
        legs,
        base_capital=10000.0,
        allocation_mode="wf_erc_deadband",
        erc_lookback_days=120,
        deadband_pct=5.0,
        rebalance_turnover_bps=5.0,
    )

    assert plain.metrics.allocation_mode == "wf_erc"
    assert deadband.metrics.allocation_mode == "wf_erc_deadband"
    assert plain.metrics.rebalance_count >= 5
    assert plain.metrics.annualized_turnover_pct is not None
    assert deadband.metrics.annualized_turnover_pct is not None
    assert deadband.metrics.annualized_turnover_pct <= plain.metrics.annualized_turnover_pct
    assert plain.legs[0].normalized_weight > plain.legs[2].normalized_weight
    assert plain.metrics.effective_n is not None and plain.metrics.effective_n > 1.5

    # Strict causality check: perturbing the final 30 days must not alter earlier curve points.
    perturbed_curves = [list(c) for c in curves]
    perturbed_curves[2] = [
        EquityPoint(
            timestamp=pt.timestamp,
            equity=pt.equity * (1.25 if idx >= n_days - 30 else 1.0),
            cash=pt.cash,
            drawdown_pct=pt.drawdown_pct,
        )
        for idx, pt in enumerate(curves[2])
    ]
    legs_perturbed = [
        PortfolioLegInput(
            label=legs[k].label,
            strategy_id=legs[k].strategy_id,
            strategy_name=legs[k].strategy_name,
            timeframe="1h",
            currency="USD",
            weight=1.0,
            equity_curve=perturbed_curves[k],
            total_trades=20,
        )
        for k in range(3)
    ]
    plain_p = analyze_portfolio_legs(
        legs_perturbed,
        base_capital=10000.0,
        allocation_mode="wf_erc",
        erc_lookback_days=120,
        deadband_pct=0.0,
        rebalance_turnover_bps=5.0,
    )
    cutoff_idx = n_days - 40
    assert math.isclose(
        plain.curve[cutoff_idx].portfolio_equity,
        plain_p.curve[cutoff_idx].portfolio_equity,
        rel_tol=1e-9,
    )
