"""API integration and subprocess worker tests using SQLite state and synthetic PG bars."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from aulab.api.app import create_app
from aulab.config import Settings
from aulab.engine.worker import execute_worker_job, run_job_in_subprocess


def _fake_bars_df() -> pd.DataFrame:
    base = datetime(2026, 9, 1, 1, 0, tzinfo=UTC)
    return pd.DataFrame(
        [
            {
                "timestamp": base + timedelta(minutes=15 * i),
                "contract": "au2612.SHFE",
                "open": 600.0 + (i % 10),
                "high": 603.0 + (i % 10),
                "low": 598.0 + (i % 10),
                "close": 601.0 + (i % 10),
                "volume": 200.0,
                "open_interest": float("nan"),
            }
            for i in range(60)
        ]
    )


def test_api_strategy_crud_and_backtest_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aulab.engine.worker.load_bars_df", lambda **kwargs: _fake_bars_df())

    async def _inline_worker(run_id: str, job_payload: dict[str, Any], timeout_sec: int) -> dict[str, Any]:
        return execute_worker_job(job_payload)

    monkeypatch.setattr("aulab.api.routes.run_job_in_subprocess", _inline_worker)

    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "test_state.db"),
        backtest_timeout_sec=30,
    )
    app = create_app(settings)

    with TestClient(app) as client:
        assert client.get("/api/health").json()["state_backend"] == "sqlite"
        instruments = client.get("/api/instruments").json()
        assert {i["code"] for i in instruments} == {"AU", "GC", "XAU"}

        datasources = client.get("/api/datasources").json()
        assert len(datasources) == 9

        bad_tf = client.post(
            "/api/backtests",
            json={
                "strategy_id": "builtin_dual_ma_atr",
                "instrument": "AU",
                "datasource_id": "au-market-1d",
                "contract_mode": "continuous",
                "timeframe": "15m",
                "start_time": "2026-09-01T00:00:00Z",
                "end_time": "2026-09-02T00:00:00Z",
                "params": {},
            },
        )
        assert bad_tf.status_code == 422

        strategies = client.get("/api/strategies").json()
        assert len(strategies) >= 3

        custom_code = """
import backtrader as bt
from aulab.sdk import BaseGoldStrategy, ParamSpec

class MyWebStrategy(BaseGoldStrategy):
    strategy_id = "my_web_strat"
    strategy_name = "Web Test Strategy"
    param_specs = (ParamSpec(name="period", label="Period", type="int", default=5),)

    def on_init(self):
        self.sma = bt.indicators.SMA(self.data.close, period=int(self.param("period")))

    def on_bar(self):
        if self.get_position() == 0 and float(self.data.close[0]) > float(self.sma[0]):
            self.open_long(size=1)
"""
        created = client.post(
            "/api/strategies",
            json={"name": "Web Test Strategy", "description": "demo", "code": custom_code},
        )
        assert created.status_code == 200
        web_id = created.json()["id"]

        resp = client.post(
            "/api/backtests",
            json={
                "strategy_id": web_id,
                "instrument": "AU",
                "datasource_id": "au-market-1m",
                "contract_mode": "continuous",
                "timeframe": "15m",
                "start_time": "2026-09-01T00:00:00Z",
                "end_time": "2026-09-02T00:00:00Z",
                "params": {"period": 5},
            },
        )
        assert resp.status_code == 200
        run_id = resp.json()["run_id"]

        detail = client.get(f"/api/backtests/{run_id}").json()
        assert detail["status"] == "succeeded"
        assert detail["strategy_code_snapshot"] == custom_code

        bars_page = client.get(f"/api/backtests/{run_id}/bars?offset=0&limit=20").json()
        assert bars_page["total"] == 60
        assert len(bars_page["bars"]) == 20


def test_subprocess_worker_error_propagation() -> None:
    bad_job = {
        "default_pg_dsn": "postgresql://invalid",
        "datasource": {
            "name": "x",
            "instrument": "AU",
            "table_name": "market_bars_1m",
        },
        "cost": {
            "initial_capital": 100000.0,
            "margin_rate": 0.1,
            "contract_size": 1000.0,
            "commission_mode": "per_lot",
            "commission_value": 10.0,
            "slippage_mode": "price_tick",
            "slippage_value": 0.0,
        },
        "instrument": "AU",
        "contract_mode": "single",
        "timeframe": "15m",
        "start_time": "2026-09-01T00:00:00Z",
        "end_time": "2026-09-02T00:00:00Z",
        "code": "",
    }
    with pytest.raises(RuntimeError):
        asyncio.run(run_job_in_subprocess("test_fail", bad_job, timeout_sec=10))


def test_ea_list_and_download_validation(tmp_path: Path) -> None:
    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "ea_test_state.db"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        files_resp = client.get("/api/ea/files")
        assert files_resp.status_code == 200
        names = {item["filename"] for item in files_resp.json()}
        assert {
            "AuLab_SmcSweep_XAU_1h.mq5",
            "AuLab_IntradayBreakout_XAU_15m.mq5",
            "AuLab_RSRS_Keltner_Dual_XAU_1h.mq5",
        } <= names

        dl = client.get("/api/ea/download/AuLab_SmcSweep_XAU_1h.mq5")
        assert dl.status_code == 200
        assert "attachment" in dl.headers.get("content-disposition", "")
        assert "AuLab_SmcSweep_XAU_1h.mq5" in dl.text

        assert client.get("/api/ea/download/not_an_ea.txt").status_code == 400
        assert client.get("/api/ea/download/nonexistent_ea.mq5").status_code == 404
