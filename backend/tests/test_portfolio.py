"""Deterministic tests for multi-strategy portfolio correlation and equity overlay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from aulab.api.app import create_app
from aulab.config import Settings
from aulab.domain import EquityPoint
from aulab.engine.portfolio import PortfolioLegInput, analyze_portfolio_legs
from aulab.engine.worker import execute_worker_job


def _make_curve(start: datetime, values: list[float]) -> list[EquityPoint]:
    peak = values[0]
    pts: list[EquityPoint] = []
    for i, eq in enumerate(values):
        peak = max(peak, eq)
        dd = (peak - eq) / peak * 100.0 if peak > 0 else 0.0
        pts.append(
            EquityPoint(
                timestamp=start + timedelta(days=i),
                equity=eq,
                cash=eq,
                drawdown_pct=dd,
            )
        )
    return pts


def test_analyze_portfolio_legs_anti_correlated_reduces_drawdown() -> None:
    start = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    # Two curves with opposite daily oscillations around an upward drift.
    eq_a = [10000.0, 10800.0, 9900.0, 10900.0, 10000.0, 11100.0, 10200.0, 11400.0]
    eq_b = [10000.0, 9300.0, 10200.0, 9400.0, 10400.0, 9600.0, 10600.0, 10900.0]

    res = analyze_portfolio_legs(
        [
            PortfolioLegInput(
                label="Leg A",
                strategy_id="strat_a",
                strategy_name="Strat A",
                timeframe="1h",
                currency="USD",
                weight=1.0,
                equity_curve=_make_curve(start, eq_a),
                total_trades=12,
            ),
            PortfolioLegInput(
                label="Leg B",
                strategy_id="strat_b",
                strategy_name="Strat B",
                timeframe="15m",
                currency="USD",
                weight=1.0,
                equity_curve=_make_curve(start, eq_b),
                total_trades=24,
            ),
        ],
        base_capital=10000.0,
    )

    assert res.metrics.currency == "USD"
    assert res.metrics.avg_pairwise_correlation is not None
    assert res.metrics.avg_pairwise_correlation < -0.5
    assert res.metrics.drawdown_reduction_pct > 2.0
    assert res.metrics.max_drawdown_pct < res.metrics.weighted_avg_drawdown_pct
    assert len(res.correlation_matrix) == 2
    assert res.correlation_matrix[0][0] == 1.0
    assert res.correlation_matrix[0][1] == res.correlation_matrix[1][0]
    assert abs(res.metrics.total_return_pct - 11.5) < 0.1


def test_analyze_portfolio_rejects_mixed_currencies_and_disjoint_ranges() -> None:
    start = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    leg_usd = PortfolioLegInput(
        label="USD Leg",
        strategy_id="s1",
        strategy_name="S1",
        timeframe="1h",
        currency="USD",
        weight=1.0,
        equity_curve=_make_curve(start, [10000.0, 10100.0, 10200.0]),
    )
    leg_cny = PortfolioLegInput(
        label="CNY Leg",
        strategy_id="s2",
        strategy_name="S2",
        timeframe="1h",
        currency="CNY",
        weight=1.0,
        equity_curve=_make_curve(start, [100000.0, 101000.0, 102000.0]),
    )
    with pytest.raises(ValueError, match="mix currencies"):
        analyze_portfolio_legs([leg_usd, leg_cny])

    leg_later = PortfolioLegInput(
        label="Later USD",
        strategy_id="s3",
        strategy_name="S3",
        timeframe="1h",
        currency="USD",
        weight=1.0,
        equity_curve=_make_curve(start + timedelta(days=10), [10000.0, 10200.0, 10300.0]),
    )
    with pytest.raises(ValueError, match="overlapping time window"):
        analyze_portfolio_legs([leg_usd, leg_later])


def _synthetic_xau_1m_df(bars: int = 3600) -> pd.DataFrame:
    start = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    timestamps = [start + timedelta(minutes=i) for i in range(bars)]
    idx = np.arange(bars, dtype=float)
    base = 3500.0 + 0.012 * idx + 16.0 * np.sin(idx / 75.0) + 5.0 * np.cos(idx / 19.0)
    open_px = np.roll(base, 1)
    open_px[0] = base[0]
    high_px = np.maximum(open_px, base) + 1.8
    low_px = np.minimum(open_px, base) - 1.8
    return pd.DataFrame(
        {
            "timestamp": timestamps,
            "symbol": ["XAUUSD.OTC"] * bars,
            "contract": ["XAUUSD.OTC"] * bars,
            "open": open_px,
            "high": high_px,
            "low": low_px,
            "close": base,
            "volume": np.full(bars, 150.0),
            "open_interest": np.zeros(bars),
        }
    )


def test_portfolio_simulate_and_analyze_api_routes(tmp_path: Path, monkeypatch: Any) -> None:
    df = _synthetic_xau_1m_df()

    def _mock_load_bars_df(*_args: Any, **_kwargs: Any) -> pd.DataFrame:
        return df.copy()

    async def _inline_worker(
        _run_id: str,
        job_payload: dict[str, Any],
        _timeout_sec: int,
        on_progress: Any = None,
    ) -> dict[str, Any]:
        return execute_worker_job(job_payload, progress_cb=on_progress)

    monkeypatch.setattr("aulab.engine.portfolio.load_bars_df", _mock_load_bars_df)
    monkeypatch.setattr("aulab.engine.worker.load_bars_df", _mock_load_bars_df)
    monkeypatch.setattr("aulab.api.routes.run_job_in_subprocess", _inline_worker)

    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "aulab_portfolio_test.db"),
    )

    with TestClient(create_app(settings)) as client:
        # 1. Parallel simulation endpoint
        sim_resp = client.post(
            "/api/portfolio/simulate",
            json={
                "instrument": "XAU",
                "datasource_id": "xau-market-1m",
                "contract_mode": "single",
                "contract": "XAUUSD.OTC",
                "start_time": "2026-09-01T00:00:00Z",
                "end_time": "2026-09-03T12:00:00Z",
                "warmup_bars": 20,
                "close_on_end": True,
                "base_capital": 10000.0,
                "legs": [
                    {
                        "strategy_id": "builtin_smc_sweep",
                        "timeframe": "1h",
                        "weight": 1.0,
                        "label": "SMC 1h",
                        "params": {"sweep_lb": 5, "ema_fast": 5, "ema_slow": 15, "atr_period": 5},
                    },
                    {
                        "strategy_id": "builtin_intraday_breakout_atr",
                        "timeframe": "15m",
                        "weight": 1.0,
                        "label": "Intraday 15m",
                        "params": {"lookback": 6, "atr_period": 5},
                    },
                ],
            },
        )
        assert sim_resp.status_code == 200, sim_resp.text
        sim_data = sim_resp.json()
        assert len(sim_data["legs"]) == 2
        assert len(sim_data["correlation_matrix"]) == 2
        assert len(sim_data["curve"]) >= 2

        # 2. Submit two saved backtests and analyze them via /api/portfolio/analyze
        run_ids: list[str] = []
        for sid, tf in [("builtin_dual_ma_atr", "1h"), ("builtin_intraday_breakout_atr", "15m")]:
            bt_resp = client.post(
                "/api/backtests",
                json={
                    "strategy_id": sid,
                    "instrument": "XAU",
                    "datasource_id": "xau-market-1m",
                    "contract_mode": "single",
                    "contract": "XAUUSD.OTC",
                    "timeframe": tf,
                    "start_time": "2026-09-01T00:00:00Z",
                    "end_time": "2026-09-03T12:00:00Z",
                    "warmup_bars": 20,
                    "close_on_end": True,
                    "params": {},
                },
            )
            assert bt_resp.status_code == 200
            run_ids.append(bt_resp.json()["run_id"])

        ana_resp = client.post(
            "/api/portfolio/analyze",
            json={
                "base_capital": 10000.0,
                "items": [
                    {"run_id": run_ids[0], "weight": 2.0, "label": "DualMA"},
                    {"run_id": run_ids[1], "weight": 1.0, "label": "Intraday"},
                ],
            },
        )
        assert ana_resp.status_code == 200, ana_resp.text
        ana_data = ana_resp.json()
        assert ana_data["correlation_labels"] == ["DualMA", "Intraday"]
        assert abs(ana_data["legs"][0]["normalized_weight"] - 2 / 3) < 1e-4
        assert abs(ana_data["legs"][1]["normalized_weight"] - 1 / 3) < 1e-4


def test_portfolio_downsample_strictly_respects_max_points_and_sortino() -> None:
    from aulab.engine.portfolio import _curve_stats, _downsample_indices

    idx = _downsample_indices(length=1998, dd_idx=777, max_points=1000)
    assert len(idx) <= 1000
    assert 0 in idx and 1997 in idx and 777 in idx

    base = datetime(2026, 6, 1, 14, 0, tzinfo=UTC)
    eq = 10_000.0
    vals = [eq]
    times = [base]
    for d in range(1, 21):
        eq *= 0.995 if d == 10 else 1.01
        vals.append(eq)
        times.append(base + timedelta(days=d))
    series = pd.Series(vals, index=pd.DatetimeIndex(times))
    _, _, _, _, sortino, _, _ = _curve_stats(series, "XAU")
    assert sortino is not None and sortino > 100.0
