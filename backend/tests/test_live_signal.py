"""Tests for real-time chart overlays, closed-bar signals, forming hints, and /api/live-chart."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from aulab.api.app import create_app
from aulab.api.routes import _builtin_to_summary
from aulab.config import Settings
from aulab.engine.live_signal import build_live_chart_snapshot


def _synthetic_xau_15m_df(n: int = 260, spike_last_bar: bool = False) -> pd.DataFrame:
    base = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
    rows = []
    for i in range(n):
        px = 4000.0 + 18.0 * np.sin(i / 8.0) + 0.2 * i
        c = px + (1.2 if np.cos(i / 8.0) >= 0 else -1.2)
        if spike_last_bar and i == n - 1:
            c = px + 45.0
        rows.append(
            {
                "timestamp": base + timedelta(minutes=15 * i),
                "contract": "XAUUSD.OTC",
                "open": float(px),
                "high": float(max(px, c) + 2.0),
                "low": float(min(px, c) - 2.0),
                "close": float(c),
                "volume": 200.0,
                "open_interest": float("nan"),
            }
        )
    return pd.DataFrame(rows)


def test_live_chart_overlays_and_forming_bar_isolation() -> None:
    df = _synthetic_xau_15m_df(260, spike_last_bar=True)
    last_ts = df.iloc[-1]["timestamp"].to_pydatetime()
    # Mid-bar timestamp so the spiked final bar is still forming and must NOT trigger a confirmed signal.
    mid_bar_now = last_ts + timedelta(minutes=5)

    intraday_code = _builtin_to_summary("builtin_intraday_breakout_atr").code
    res1 = build_live_chart_snapshot(
        raw_df=df,
        strategy_code=intraday_code,
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="15m",
        source_timeframe="15m",
        manual_lots=0.04,
        lot_oz=100.0,
        now_utc=mid_bar_now,
    )
    assert res1.is_forming_bar is True
    assert len(res1.overlays) == 2
    assert res1.forming_hint is not None
    assert res1.latest_signal is None
    assert abs(res1.estimated_risk_usd - round(res1.suggested_sl_distance * 4.0, 2)) < 1e-6

    ema_code = _builtin_to_summary("builtin_dual_ma_ema200").code
    res2 = build_live_chart_snapshot(
        raw_df=df,
        strategy_code=ema_code,
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="15m",
        source_timeframe="15m",
        user_params={"fast_period": 10, "slow_period": 40},
        now_utc=mid_bar_now,
    )
    assert [ov.name for ov in res2.overlays] == ["EMA(10)", "EMA(40)", "EMA(200)"]

    bb_code = _builtin_to_summary("builtin_rsi_bb_reversion").code
    res3 = build_live_chart_snapshot(
        raw_df=df,
        strategy_code=bb_code,
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="15m",
        source_timeframe="15m",
        now_utc=mid_bar_now,
    )
    assert [ov.name for ov in res3.overlays] == ["布林上轨", "布林中轨", "布林下轨", "EMA(120)"]


def test_api_live_chart_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    df = _synthetic_xau_15m_df(240, spike_last_bar=False)
    monkeypatch.setattr("aulab.api.routes.load_bars_df", lambda **kwargs: df)

    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "live_chart.db"),
    )
    with TestClient(create_app(settings)) as client:
        resp = client.post(
            "/api/live-chart",
            json={
                "datasource_id": "xau-market-1m",
                "instrument": "XAU",
                "contract": "XAUUSD.OTC",
                "timeframe": "15m",
                "strategy_id": "builtin_intraday_breakout_atr",
                "params": {"lookback": 12, "atr_stop_mult": 2.5},
                "lookback_days": 14,
                "manual_lots": 0.04,
                "lot_oz": 100.0,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["contract"] == "XAUUSD.OTC"
        assert data["manual_lots"] == 0.04
        assert len(data["bars"]) == 240
        assert len(data["overlays"]) == 2
