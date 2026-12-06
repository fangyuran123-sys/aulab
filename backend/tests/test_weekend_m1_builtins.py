"""Deterministic offline tests for Milestone-1 promoted weekend-mining builtins & EAs."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from aulab.api.routes import _EA_METADATA, _EA_MT5_DIR
from aulab.domain import INSTRUMENT_PRESETS
from aulab.engine.live_signal import _extract_overlays_and_hints, _wilder_atr
from aulab.engine.monitor_board import _STRATEGY_ARCHETYPE_MAP
from aulab.engine.runner import run_backtest_from_df
from aulab.strategies.builtin import BUILTIN_STRATEGIES

MILESTONE_1_IDS: tuple[tuple[str, str, int], ...] = (
    ("builtin_chande_qstick_trend", "AuLab_ChandeQstick_XAU_1h.mq5", 202631),
    ("builtin_monthly_open_week_ib", "AuLab_MonthlyOpenWeekIB_XAU_1h.mq5", 202632),
    ("builtin_soldiers_elder_power", "AuLab_SoldiersElderPower_XAU_1h.mq5", 202633),
    ("builtin_clv_tr_drift", "AuLab_ClvTrDrift_XAU_1h.mq5", 202634),
    ("builtin_tr_drift_parabolic_sar", "AuLab_TrDriftParabolicSar_XAU_1h.mq5", 202635),
    ("builtin_vr4_tr_drift", "AuLab_Vr4TrDrift_XAU_1h.mq5", 202636),
    ("builtin_calm_atr_qstick", "AuLab_CalmAtrQstick_XAU_1h.mq5", 202637),
    ("builtin_supertrend_iar_trend", "AuLab_SupertrendIar_XAU_1h.mq5", 202638),
    ("builtin_bop_vr4_commitment", "AuLab_BopVr4Commitment_XAU_1h.mq5", 202639),
    ("builtin_ehlers_rvi_vigor", "AuLab_EhlersRviVigor_XAU_1h.mq5", 202640),
)


def _synthetic_xau_1h_bars(n: int = 420) -> pd.DataFrame:
    """Build deterministic zero-volume synthetic 1h bars with trends and pullbacks."""
    start = datetime(2025, 1, 2, 0, 0, tzinfo=UTC)
    rows = []
    px = 2600.0
    for i in range(n):
        ts = start + timedelta(hours=i)
        drift = 1.2 * math.sin(i / 28.0) + (0.8 if (i // 70) % 2 == 0 else -0.6)
        o = px
        c = max(1500.0, o + drift)
        span = abs(drift) + 2.5 + 0.5 * (i % 5)
        h = max(o, c) + 0.3 * span
        lo = min(o, c) - 0.3 * span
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
    return pd.DataFrame(rows)


@pytest.mark.parametrize(("strategy_id", "ea_filename", "magic"), MILESTONE_1_IDS)
def test_milestone1_registration_and_ea_metadata(
    strategy_id: str, ea_filename: str, magic: int
) -> None:
    assert strategy_id in BUILTIN_STRATEGIES
    assert strategy_id in _STRATEGY_ARCHETYPE_MAP
    assert ea_filename in _EA_METADATA
    meta = _EA_METADATA[ea_filename]
    assert meta["strategy_id"] == strategy_id
    assert meta["hedging_magic"] == magic

    ea_path: Path = _EA_MT5_DIR / ea_filename
    assert ea_path.is_file()
    raw = ea_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "MT5 EA must carry UTF-8 BOM"
    text = raw.decode("utf-8-sig")
    assert f"InpMagicNumber           = {magic};" in text
    assert strategy_id in text


@pytest.mark.parametrize(("strategy_id", "_ea", "_magic"), MILESTONE_1_IDS)
def test_milestone1_zero_volume_smoke_backtest_and_overlays(
    strategy_id: str, _ea: str, _magic: int
) -> None:
    df = _synthetic_xau_1h_bars(1100)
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
    assert sl_mult == 5.0
    assert len(overlays) >= 1
    assert len(hints) >= 2
