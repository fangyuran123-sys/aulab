from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from aulab.api.app import create_app
from aulab.config import Settings
from aulab.engine.arena import build_arena_candidates
from aulab.engine.worker import execute_worker_job
from aulab.strategies.builtin import BUILTIN_STRATEGIES


def _synthetic_xau_1m_df(bars: int = 3600) -> pd.DataFrame:
    start = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    timestamps = [start + timedelta(minutes=i) for i in range(bars)]
    idx = np.arange(bars, dtype=float)
    base = 3500.0 + 0.015 * idx + 18.0 * np.sin(idx / 75.0) + 5.0 * np.cos(idx / 19.0)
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


def _setup_client(tmp_path: Path, monkeypatch: Any) -> TestClient:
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

    monkeypatch.setattr("aulab.engine.arena.load_bars_df", _mock_load_bars_df)
    monkeypatch.setattr("aulab.engine.worker.load_bars_df", _mock_load_bars_df)
    monkeypatch.setattr("aulab.api.routes.run_job_in_subprocess", _inline_worker)

    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "aulab_leaderboard_test.db"),
    )
    return TestClient(create_app(settings))


def test_build_arena_candidates_covers_all_builtins_and_drafts() -> None:
    custom_code = """
from aulab.sdk.strategy import BaseGoldStrategy

class CustomAlpha(BaseGoldStrategy):
    strategy_name = "Custom Alpha"
    default_timeframe = "15m"
    def on_bar(self) -> None:
        return None
"""
    custom_drafts = [
        {
            "id": "custom_alpha",
            "name": "Custom Alpha",
            "code": custom_code,
            "default_timeframe": "15m",
        }
    ]
    candidates = build_arena_candidates(custom_drafts)
    builtin_ids = set(BUILTIN_STRATEGIES.keys())
    candidate_ids = {c["strategy_id"] for c in candidates}

    assert builtin_ids.issubset(candidate_ids)
    assert "custom_alpha" in candidate_ids
    assert any("稳健冠军" in c["label"] for c in candidates)


def test_arena_and_unified_leaderboard_routes(tmp_path: Path, monkeypatch: Any) -> None:
    with _setup_client(tmp_path, monkeypatch) as client:
        # 1. Submit Arena run across all strategies + curated presets
        arena_resp = client.post(
            "/api/leaderboard/arena",
            json={
                "instrument": "XAU",
                "datasource_id": "xau-market-1m",
                "contract_mode": "single",
                "contract": "XAUUSD.OTC",
                "roll_adjust": "backward_additive",
                "timeframe_mode": "15m",
                "start_time": "2026-09-01T00:00:00Z",
                "end_time": "2026-09-03T12:00:00Z",
                "multi_start_count": 3,
                "warmup_bars": 40,
                "close_on_end": True,
            },
        )
        assert arena_resp.status_code == 200
        arena_meta = arena_resp.json()
        arena_id = arena_meta["arena_id"]
        assert arena_meta["total_candidates"] >= len(BUILTIN_STRATEGIES)

        detail_resp = client.get(f"/api/leaderboard/arena/{arena_id}")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["status"] == "succeeded", detail.get("error_message")
        assert len(detail["entries"]) >= 1
        assert any(e["source_type"] == "arena" for e in detail["entries"])
        assert any(e.get("multi_start") is not None for e in detail["entries"])

        latest_resp = client.get("/api/leaderboard/arena/latest")
        assert latest_resp.status_code == 200
        assert latest_resp.json()["id"] == arena_id

        # 2. Submit a standard Backtest run and verify unified leaderboard merges both
        bt_resp = client.post(
            "/api/backtests",
            json={
                "strategy_id": "builtin_dual_ma_atr",
                "instrument": "XAU",
                "datasource_id": "xau-market-1m",
                "contract_mode": "single",
                "contract": "XAUUSD.OTC",
                "roll_adjust": "backward_additive",
                "timeframe": "15m",
                "start_time": "2026-09-01T00:00:00Z",
                "end_time": "2026-09-03T12:00:00Z",
                "params": {"fast_period": 8, "slow_period": 24, "atr_stop_mult": 2.0},
                "close_on_end": True,
            },
        )
        assert bt_resp.status_code == 200
        bt_id = bt_resp.json()["run_id"]
        bt_detail = client.get(f"/api/backtests/{bt_id}").json()
        assert bt_detail["status"] == "succeeded", bt_detail.get("error_message")

        lb_resp = client.get("/api/leaderboard", params={"sort_by": "sharpe", "instrument": "XAU"})
        assert lb_resp.status_code == 200
        entries = lb_resp.json()
        source_types = {e["source_type"] for e in entries}
        assert "arena" in source_types
        assert "backtest" in source_types

        # Filtering by source_type and min_trades works cleanly
        arena_only = client.get("/api/leaderboard", params={"source_type": "arena", "min_trades": 1})
        assert arena_only.status_code == 200
        for item in arena_only.json():
            assert item["source_type"] == "arena"
            assert item["metrics"]["total_trades"] >= 1
