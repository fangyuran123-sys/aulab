"""Tests for Parameter Sweep expansion, IS/OOS evaluation, and API endpoints."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from aulab.api.app import create_app
from aulab.api.routes import _builtin_to_summary
from aulab.config import Settings
from aulab.domain import INSTRUMENT_PRESETS, ParamAxisSpec, ParamSpec
from aulab.engine.sweep import expand_param_combinations, run_sweep_on_df
from aulab.engine.worker import execute_worker_job


def _sweep_bars_df(n: int = 160) -> pd.DataFrame:
    base = datetime(2026, 9, 1, 1, 0, tzinfo=UTC)
    rows = []
    for i in range(n):
        wave = 14.0 * np.sin(i / 5.0) + 0.3 * i
        o = 600.0 + wave
        c = o + (1.5 if np.cos(i / 5.0) >= 0 else -1.5)
        rows.append(
            {
                "timestamp": base + timedelta(hours=i),
                "contract": "au2612.SHFE",
                "open": float(o),
                "high": float(max(o, c) + 1.2),
                "low": float(min(o, c) - 1.2),
                "close": float(c),
                "volume": 300.0,
                "open_interest": float("nan"),
            }
        )
    return pd.DataFrame(rows)


def test_expand_param_combinations_grid_and_limits() -> None:
    specs = [
        ParamSpec(name="fast", label="Fast", type="int", default=10),
        ParamSpec(name="mult", label="Mult", type="float", default=2.0),
    ]
    axes = [
        ParamAxisSpec(name="fast", mode="range", start=5, stop=15, step=5),
        ParamAxisSpec(name="mult", mode="range", start=1.5, stop=2.5, step=0.5),
    ]
    combos = expand_param_combinations(specs, axes, method="grid", max_trials=50)
    assert len(combos) == 9
    assert combos[0] == {"fast": 5, "mult": 1.5}
    assert combos[-1] == {"fast": 15, "mult": 2.5}

    with pytest.raises(ValueError, match="exceeds max_trials"):
        expand_param_combinations(specs, axes, method="grid", max_trials=4)

    sampled = expand_param_combinations(specs, axes, method="random", max_trials=4)
    assert len(sampled) == 4


def test_sweep_is_oos_split_and_min_trades_ranking() -> None:
    df = _sweep_bars_df(160)
    code = _builtin_to_summary("builtin_dual_ma_atr").code
    combos = [
        {"fast_period": 5, "slow_period": 15, "atr_period": 14, "atr_stop_mult": 2.5, "lots": 1},
        {"fast_period": 10, "slow_period": 30, "atr_period": 14, "atr_stop_mult": 2.5, "lots": 1},
    ]
    res = run_sweep_on_df(
        prepared_df=df,
        code=code,
        instrument="AU",
        timeframe="1h",
        cost=INSTRUMENT_PRESETS["AU"].default_cost,
        combos=combos,
        objective="sharpe_ratio",
        min_trades=1,
        oos_ratio=0.3,
        top_oos_count=1,
        close_on_end=True,
    )
    assert res.total_bars == 160
    assert res.is_bars == 112
    assert res.oos_bars == 48
    assert len(res.trials) == 2
    assert res.trials[0].oos_metrics is not None
    assert res.trials[1].oos_metrics is None


def test_api_sweep_submit_and_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aulab.engine.worker.load_bars_df", lambda **kwargs: _sweep_bars_df(120))

    async def _inline_worker(
        run_id: str, job_payload: dict[str, Any], timeout_sec: int, on_progress: Any = None
    ) -> dict[str, Any]:
        return execute_worker_job(job_payload)

    monkeypatch.setattr("aulab.api.routes.run_job_in_subprocess", _inline_worker)

    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "sweep_test.db"),
        backtest_timeout_sec=30,
    )
    with TestClient(create_app(settings)) as client:
        resp = client.post(
            "/api/sweeps",
            json={
                "strategy_id": "builtin_dual_ma_atr",
                "instrument": "AU",
                "datasource_id": "au-market-1h",
                "contract_mode": "continuous",
                "timeframe": "1h",
                "start_time": "2026-09-01T00:00:00Z",
                "end_time": "2026-09-10T00:00:00Z",
                "axes": [
                    {"name": "fast_period", "mode": "range", "start": 5, "stop": 10, "step": 5},
                    {"name": "slow_period", "mode": "fixed", "value": 25},
                ],
                "method": "grid",
                "max_trials": 20,
                "objective": "sharpe_ratio",
                "min_trades": 1,
                "oos_ratio": 0.3,
                "top_oos_count": 2,
                "close_on_end": True,
            },
        )
        assert resp.status_code == 200, resp.text
        sweep_id = resp.json()["sweep_id"]
        assert resp.json()["total_trials"] == 2

        detail = client.get(f"/api/sweeps/{sweep_id}").json()
        assert detail["status"] == "succeeded"
        assert len(detail["result"]["trials"]) == 2
        assert detail["result"]["trials"][0]["oos_metrics"] is not None
