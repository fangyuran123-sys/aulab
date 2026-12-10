"""API integration and subprocess worker tests using SQLite state and synthetic PG bars."""

import asyncio
import json
import os
import re
import sqlite3
import sys
import time
from codecs import BOM_UTF8
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from aulab.api.app import create_app
from aulab.config import Settings
from aulab.db.state import BAR_CHUNK_SIZE, BacktestRunRow, init_state_store
from aulab.engine import worker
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
                "close_on_end": True,
                "warmup_bars": 10,
            },
        )
        assert resp.status_code == 200
        run_id = resp.json()["run_id"]

        detail = client.get(f"/api/backtests/{run_id}").json()
        assert detail["status"] == "succeeded"
        assert detail["strategy_code_snapshot"] == custom_code
        assert client.get("/api/backtests").json()[0]["metrics"] == detail["result"]["metrics"]

        bars_page = client.get(f"/api/backtests/{run_id}/bars?offset=0&limit=20").json()
        assert bars_page["total"] == 60
        assert len(bars_page["bars"]) == 20

        old_cost = {**detail["cost"], "margin_mode": "fixed_per_lot", "fixed_margin": 0}
        with app.state.store.session() as db:
            run = db.get(BacktestRunRow, run_id)
            snapshot = json.loads(run.snapshot_metadata_json)
            assert snapshot["warmup_bars"] == 10
            assert snapshot["close_on_end"] is True
            assert len(snapshot["datasource_mapping_sha256"]) == 64
            assert len(snapshot["sdk_sha256"]) == len(snapshot["engine_sha256"]) == 64
            assert snapshot["python_version"] and snapshot["backtrader_version"]
            run.cost_json = json.dumps(old_cost)
            db.commit()
        leaderboard = client.get("/api/leaderboard")
        assert leaderboard.status_code == 200
        assert leaderboard.json()[0]["cost"] == old_cost


def test_web_strategy_metadata_is_static(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_if_loaded(code: str) -> None:
        pytest.fail("The API executed strategy source to read metadata")

    monkeypatch.setattr("aulab.engine.runner.load_strategy_class", fail_if_loaded)
    settings = Settings(use_sqlite_state=True, sqlite_path=str(tmp_path / "state.db"))
    code = '''
from aulab.sdk import BaseGoldStrategy as Strategy, ParamSpec

class WebStrategy(Strategy):
    strategy_id: str = "web_test"
    strategy_name = "Static Web Strategy"
    description = "Metadata only"
    supported_instruments = ("AU",)
    default_timeframe = "1h"
    param_specs = (ParamSpec(name="enabled", label="Enabled", type="bool", default=True),)
'''
    with TestClient(create_app(settings)) as client:
        body = client.post("/api/strategies/validate", json={"code": code}).json()
        assert body["valid"] is True
        meta = body["meta"]
        assert meta["strategy_id"] == "web_test"
        assert meta["name"] == "Static Web Strategy"
        assert meta["description"] == "Metadata only"
        assert meta["supported_instruments"] == ["AU"]
        assert meta["default_timeframe"] == "1h"
        assert meta["params"][0]["default"] is True

        unsafe_code = f'{code}    raise RuntimeError("class executed")\n'
        result = client.post("/api/strategies/validate", json={"code": unsafe_code}).json()
        assert result["valid"] is False
        assert "class body must use declarations" in result["error"]
        created = client.post("/api/strategies", json={"name": "Invalid", "code": unsafe_code})
        assert created.status_code == 422
        assert client.get("/api/health").status_code == 200


def test_backtest_rejects_incompatible_instruments_and_parameters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unexpected_worker(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Invalid input reached the backtest worker")

    monkeypatch.setattr("aulab.api.routes.run_job_in_subprocess", unexpected_worker)
    settings = Settings(use_sqlite_state=True, sqlite_path=str(tmp_path / "state.db"))
    code = '''
from aulab.sdk import BaseGoldStrategy, ParamSpec

class WebStrategy(BaseGoldStrategy):
    supported_instruments = ("AU",)
    param_specs = (
        ParamSpec(name="period", label="Period", type="int", default=5, min=2, max=10),
        ParamSpec(name="threshold", label="Threshold", type="float", default=1.0, min=0.5),
        ParamSpec(name="enabled", label="Enabled", type="bool", default=True),
        ParamSpec(name="mode", label="Mode", type="enum", default="slow", options=["slow", "fast"]),
    )
'''
    with TestClient(create_app(settings)) as client:
        created = client.post("/api/strategies", json={"name": "Boundary Test", "code": code})
        assert created.status_code == 200
        request = {
            "strategy_id": created.json()["id"],
            "datasource_id": "au-market-1m",
            "instrument": "AU",
            "start_time": "2026-09-01T00:00:00Z",
            "end_time": "2026-09-02T00:00:00Z",
        }
        for overrides, detail in [
            ({"instrument": "XAU"}, "Datasource instrument AU"),
            ({"instrument": "XAU", "datasource_id": "xau-market-1m"}, "Strategy does not support XAU"),
            ({"params": {"period": "5"}}, "must be of type int"),
            ({"params": {"period": 5.0}}, "must be of type int"),
            ({"params": {"period": True}}, "must be of type int"),
            ({"params": {"period": 1}}, "must be at least 2"),
            ({"params": {"period": 11}}, "must be at most 10"),
            ({"params": {"threshold": 0.1}}, "must be at least 0.5"),
            ({"params": {"enabled": 1}}, "must be of type bool"),
            ({"params": {"mode": "medium"}}, "must be one of"),
            ({"params": {"missing": 1}}, "Unknown strategy parameter"),
        ]:
            response = client.post("/api/backtests", json={**request, **overrides})
            assert response.status_code == 422, response.text
            assert detail in response.json()["detail"]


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


def _spawn_test_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, parent_exits=False) -> Path:
    ready = tmp_path / "child.pid"
    real_spawn = asyncio.create_subprocess_exec
    code = f"""
import os
import signal
import time
from pathlib import Path

assert os.getpid() == os.getpgrp()
ready = Path({str(ready)!r})
if os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ready.write_text(str(os.getpid()))
    while True:
        time.sleep(1)
while not ready.exists():
    time.sleep(.01)
if {parent_exits!r}:
    raise SystemExit("worker parent exited")
while True:
    time.sleep(1)
"""

    async def spawn(*args, **kwargs):
        return await real_spawn(sys.executable, "-c", code, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(worker, "_TERMINATION_GRACE_SEC", 0.15)
    return ready


def _child_exited(ready: Path) -> bool:
    pid = int(ready.read_text())
    stat = Path(f"/proc/{pid}/stat")
    try:
        return stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except FileNotFoundError:
        return True


@pytest.mark.parametrize("exit_mode", ["cancel", "timeout", "parent_exit"])
def test_worker_reaps_descendants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_mode: str,
) -> None:
    ready = _spawn_test_worker(tmp_path, monkeypatch, parent_exits=exit_mode == "parent_exit")

    async def run() -> None:
        timeout = 0.8 if exit_mode == "timeout" else 5
        task = asyncio.create_task(run_job_in_subprocess("cleanup", {}, timeout))
        async with asyncio.timeout(3):
            while not ready.exists() or not ready.read_text():
                await asyncio.sleep(0.01)
        if exit_mode == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif exit_mode == "timeout":
            with pytest.raises(TimeoutError, match="timed out"):
                await task
        else:
            with pytest.raises(RuntimeError, match="parent exited"):
                await asyncio.wait_for(task, 2)
        async with asyncio.timeout(2):
            while not _child_exited(ready):
                await asyncio.sleep(0.01)

    asyncio.run(run())


def test_worker_caps_noisy_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    real_spawn = asyncio.create_subprocess_exec

    async def noisy_spawn(*args, **kwargs):
        code = "import os; os.write(1, b'o' * 2_000_000); os.write(2, b'e' * 2_000_000 + b'tail'); exit(1)"
        return await real_spawn(sys.executable, "-c", code, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", noisy_spawn)
    with pytest.raises(RuntimeError) as err:
        asyncio.run(run_job_in_subprocess("noisy", {}, 5))
    assert len(str(err.value)) == 64 * 1024
    assert str(err.value).endswith("tail")


def test_worker_cancel_during_spawn_waits_for_process_handle(monkeypatch: pytest.MonkeyPatch) -> None:
    real_spawn = asyncio.create_subprocess_exec

    async def run() -> None:
        spawned, pass_handle = asyncio.Event(), asyncio.Event()
        proc: asyncio.subprocess.Process | None = None

        async def delayed_spawn(*args, **kwargs):
            nonlocal proc
            proc = await real_spawn(sys.executable, "-c", "import time; time.sleep(10)", **kwargs)
            spawned.set()
            await pass_handle.wait()
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)
        task = asyncio.create_task(run_job_in_subprocess("spawn-cancel", {}, 5))
        await asyncio.wait_for(spawned.wait(), 3)
        task.cancel()
        await asyncio.sleep(0)
        pass_handle.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
        assert proc is not None and proc.returncode is not None

    asyncio.run(run())


_BACKTEST_PAYLOAD = {
    "strategy_id": "builtin_dual_ma_atr", "instrument": "AU",
    "datasource_id": "au-market-1m", "contract_mode": "continuous", "timeframe": "15m",
    "start_time": "2026-09-01T00:00:00Z", "end_time": "2026-09-02T00:00:00Z",
}


def test_lifespan_shutdown_reaps_worker_and_preserves_cancelled_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ready = _spawn_test_worker(tmp_path, monkeypatch)
    app = create_app(Settings(use_sqlite_state=True, sqlite_path=str(tmp_path / "lifecycle.db")))
    with TestClient(app) as client:
        run_id = client.post("/api/backtests", json=_BACKTEST_PAYLOAD).json()["run_id"]
        deadline = time.monotonic() + 5
        while not ready.exists() or not ready.read_text():
            assert time.monotonic() < deadline
            time.sleep(0.01)
    with app.state.store.session() as db:
        assert db.get(BacktestRunRow, run_id).status == "cancelled"
    deadline = time.monotonic() + 2
    while not _child_exited(ready):
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_remote_cancel_wins_over_late_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started, finish = Event(), Event()

    async def failing_worker(*args, **kwargs):
        started.set()
        while not finish.is_set():
            await asyncio.sleep(0.01)
        raise RuntimeError("late worker error")

    monkeypatch.setattr("aulab.api.routes.run_job_in_subprocess", failing_worker)
    settings = Settings(use_sqlite_state=True, sqlite_path=str(tmp_path / "shared.db"))
    owner = create_app(settings)
    with TestClient(owner) as first:
        run_id = first.post("/api/backtests", json=_BACKTEST_PAYLOAD).json()["run_id"]
        assert started.wait(3)
        with TestClient(create_app(settings)) as second:
            assert second.get(f"/api/backtests/{run_id}").json()["status"] == "running"
            cancelled = second.post(f"/api/backtests/{run_id}/cancel").json()
            assert cancelled == {"id": run_id, "status": "cancelled", "terminated_process": False}
        finish.set()
        deadline = time.monotonic() + 3
        while owner.state.tasks:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        detail = first.get(f"/api/backtests/{run_id}").json()
        assert detail["status"] == "cancelled"
        assert detail["error_message"] is None


def test_backtest_summary_and_bar_pages_project_only_needed_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pg_dsn = os.getenv("AULAB_TEST_STATE_PG_DSN")
    settings = Settings(
        state_db_dsn=pg_dsn, state_schema=f"wave4_test_{uuid4().hex[:8]}",
        use_sqlite_state=pg_dsn is None, sqlite_path=str(tmp_path / "pages.db"),
    )
    store = init_state_store(settings)
    table = f'"{settings.state_schema}".backtest_runs' if pg_dsn else "backtest_runs"
    with store.engine.begin() as conn:
        for column in ("summary_json", "multi_start_json", "snapshot_metadata_json", "bars_count"):
            conn.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN {column}")
    store.engine.dispose()
    bars = [
        {"time": i, "open": 1, "high": 2, "low": 1, "close": 2, "volume": 3}
        for i in range(100_000)
    ]
    monkeypatch.setattr(worker, "load_bars_df", lambda **kwargs: _fake_bars_df())

    async def inline_worker(*args, **kwargs):
        output = execute_worker_job(args[1])
        output["bars"] = bars
        return output

    monkeypatch.setattr("aulab.api.routes.run_job_in_subprocess", inline_worker)
    app = create_app(settings)
    with TestClient(app) as client:
        assert app.state.store.is_sqlite == (pg_dsn is None)
        run_id = client.post("/api/backtests", json=_BACKTEST_PAYLOAD).json()["run_id"]
        report = client.get(f"/api/backtests/{run_id}").json()["result"]
        legacy_id = client.post("/api/backtests", json=_BACKTEST_PAYLOAD).json()["run_id"]
        assert client.get(f"/api/backtests/{legacy_id}").json()["status"] == "succeeded"
        with app.state.store.session() as db:
            legacy = db.get(BacktestRunRow, legacy_id)
            legacy.summary_json = None
            legacy.bars_count = None
            legacy.bars_json = json.dumps(bars)
            db.commit()
        assert client.get("/api/backtests").json()[0]["metrics"] == report["metrics"]

    with TestClient(app) as client:
        statements: list[str] = []

        @event.listens_for(app.state.store.engine, "before_cursor_execute")
        def capture(_conn, _cursor, statement, _params, _context, _executemany):
            statements.append(statement)

        assert {row["id"]: row["metrics"] for row in client.get("/api/backtests").json()} == {
            run_id: report["metrics"], legacy_id: report["metrics"],
        }
        assert {row["run_id"] for row in client.get("/api/leaderboard").json()} == {run_id, legacy_id}
        sse = client.get(f"/api/backtests/{run_id}/stream")
        assert sse.status_code == 200 and '"status": "succeeded"' in sse.text
        projections = [statement.partition("FROM")[0] for statement in statements]
        assert len(projections) >= 3
        assert all(".result_json" not in sql and ".bars_json" not in sql for sql in projections)

        offset = BAR_CHUNK_SIZE - 1
        expected = {"total": len(bars), "offset": offset, "bars": bars[offset : offset + 3]}
        statements.clear()
        assert client.get(f"/api/backtests/{run_id}/bars?offset={offset}&limit=3").json() == expected
        assert len(statements) == 2
        assert "backtest_bar_chunks" in statements[-1] and "BETWEEN" in statements[-1]
        assert client.get(f"/api/backtests/{legacy_id}/bars?offset={offset}&limit=3").json() == expected
        for saved_id in (run_id, legacy_id):
            url = f"/api/backtests/{saved_id}/bars"
            assert client.get(f"{url}?offset=99999&limit=3").json()["bars"] == bars[-1:]
            assert client.get(f"{url}?offset=100001").json()["bars"] == []
            assert client.get(f"{url}?offset=-1").status_code == 422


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

        # Dual-mode catalog + hedging/netting downloads + preview
        cat_resp = client.get("/api/ea/catalog")
        assert cat_resp.status_code == 200
        cat_by_name = {item["filename"]: item for item in cat_resp.json()}
        for expected in (
            "AuLab_RSRS_Keltner_Dual_XAU_1h.mq5",
            "AuLab_SmcSweep_XAU_1h.mq5",
            "AuLab_HawkesSweep_XAU_1h.mq5",
            "AuLab_VortexVol_XAU_1h.mq5",
            "AuLab_LondonNyMomentum_XAU_1h.mq5",
            "小科比7合1.mq5",
            "AuLab_SupertrendBreak_XAU_1h.mq5",
            "AuLab_AoMomentum_XAU_1h.mq5",
            "AuLab_KamaMacro_XAU_1h.mq5",
            "AuLab_KamaChandelier_XAU_1h.mq5",
        ):
            assert expected in cat_by_name
            assert cat_by_name[expected]["supports_hedging"] is True
            assert cat_by_name[expected]["has_dark_hud"] is True

        for ea_name, expected_magic in (
            ("AuLab_SupertrendBreak_XAU_1h.mq5", 202613),
            ("AuLab_AoMomentum_XAU_1h.mq5", 202614),
            ("AuLab_KamaMacro_XAU_1h.mq5", 202615),
            ("AuLab_KamaChandelier_XAU_1h.mq5", 202616),
        ):
            pv = client.get(f"/api/ea/preview/{ea_name}?mode=hedging")
            assert pv.status_code == 200
            assert pv.json()["magic"] == expected_magic
            assert "CalcOrderLots" in pv.json()["source"]
            dl_net = client.get(f"/api/ea/download/{ea_name}?mode=netting")
            assert dl_net.status_code == 200
            assert "InpMagicNumber           = 0;" in dl_net.text

        prev_kobe = client.get("/api/ea/preview/小科比7合1.mq5?mode=hedging")
        assert prev_kobe.status_code == 200
        assert prev_kobe.json()["magic"] == 202610
        assert "CalcRedBlueStop" in prev_kobe.json()["source"]

        dl_kobe_n = client.get("/api/ea/download/小科比7合1.mq5?mode=netting")
        assert dl_kobe_n.status_code == 200
        assert "InpMagicNumber           = 0;" in dl_kobe_n.text

        dl_h = client.get("/api/ea/download/AuLab_SmcSweep_XAU_1h.mq5?mode=hedging")
        assert dl_h.status_code == 200
        assert "AuLab_SmcSweep_XAU_1h_Hedging.mq5" in dl_h.headers.get("content-disposition", "")
        assert "InpMagicNumber           = 202602;" in dl_h.text

        dl_n = client.get("/api/ea/download/AuLab_RSRS_Keltner_Dual_XAU_1h.mq5?mode=netting")
        assert dl_n.status_code == 200
        assert "AuLab_RSRS_Keltner_Dual_XAU_1h_Netting.mq5" in dl_n.headers.get("content-disposition", "")
        assert "InpMagicNumber           = 0;" in dl_n.text

        prev = client.get("/api/ea/preview/AuLab_HawkesSweep_XAU_1h.mq5?mode=hedging")
        assert prev.status_code == 200
        assert prev.json()["magic"] == 202603

        rf_h = client.get("/api/ea/download/AuLab_RangeFilterPullback_XAU_1h.mq5?mode=hedging")
        assert rf_h.status_code == 200
        assert "InpMagicNumber           = 202617;" in rf_h.text
        rf_n = client.get("/api/ea/download/AuLab_RangeFilterPullback_XAU_1h.mq5?mode=netting")
        assert rf_n.status_code == 200
        assert "InpMagicNumber           = 0;" in rf_n.text

        wt_h = client.get("/api/ea/download/AuLab_WeeklyTwap_XAU_1h.mq5?mode=hedging")
        assert wt_h.status_code == 200
        assert "InpMagicNumber           = 202618;" in wt_h.text
        wt_n = client.get("/api/ea/download/AuLab_WeeklyTwap_XAU_1h.mq5?mode=netting")
        assert wt_n.status_code == 200
        assert "InpMagicNumber           = 0;" in wt_n.text

        assert client.get("/api/ea/download/not_an_ea.txt").status_code == 400
        assert client.get("/api/ea/download/nonexistent_ea.mq5").status_code == 404
        # Legacy single-engine EAs without InpMagicNumber must reject ?mode=hedging.
        assert client.get("/api/ea/download/AuLab_RSRS_XAU_1h.mq5?mode=hedging").status_code == 400


def test_all_shipped_mt5_eas_have_no_undefined_position_helper() -> None:
    ea_dir = Path(__file__).resolve().parents[2] / "ea" / "mt5"
    mq5_files = sorted(ea_dir.glob("*.mq5"))
    assert len(mq5_files) >= 10
    for path in mq5_files:
        src = path.read_text(encoding="utf-8", errors="replace")
        if "IsOwnPosition(" in src:
            assert "bool IsOwnPosition(" in src, f"{path.name} calls undefined IsOwnPosition()"


@pytest.mark.parametrize(
    ("portfolio", "margin_mode"),
    [
        ("HedgingPro3in1", "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING"),
        ("HedgingBTeamS4", "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING"),
        ("NettingPro3in1", "ACCOUNT_MARGIN_MODE_RETAIL_NETTING"),
    ],
)
def test_production_mt5_ea_execution_and_compile_guards(portfolio: str, margin_mode: str) -> None:
    ea = Path(__file__).resolve().parents[2] / "ea" / "mt5" / f"AuLab_{portfolio}_Dynamic_XAU_1h.mq5"
    raw = ea.read_bytes()
    assert raw.startswith(BOM_UTF8)
    src = raw.decode("utf-8-sig")
    code = re.sub(r'''"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/''', "", src, flags=re.S)
    assert not re.search(r"\b(?:0x[\da-f]+|\d+)(?:u?ll?|ll?u)\b", code, re.I)
    array_initializers = re.findall(r"^([^;\n]+\[[^\]\n]*\])\s*=\s*\{", code, re.M)
    assert all(re.match(r"\s*const\b", declaration) for declaration in array_initializers)
    assert re.search(r'#property\s+version\s+"2\.12"', src)

    def body(name: str) -> str:
        match = re.search(rf"^\w+\s+{name}\([^{{]*\)\n\{{\n(.*?)^\}}", src, re.M | re.S)
        assert match, f"{ea.name} is missing {name}()"
        return match[1]

    init = body("OnInit")
    assert f"!= {margin_mode}" in init and "AccountInfoInteger(ACCOUNT_MARGIN_MODE)" in init
    assert re.search(r"Alert\([^;]+;\s*return INIT_FAILED;", init)
    assert "InpTimeframe != PERIOD_H1" in init and "_Period != PERIOD_H1" in init
    assert "ProcessClosedBars();" in init and "MaintainProtection(true);" in init

    key = body("GvKey")
    assert "ACCOUNT_SERVER" in key and "ACCOUNT_LOGIN" in key and "_Symbol" in key
    assert '"AL%I64d.%016I64X.%016I64X.%s"' in key and "LegMagic(leg)" in key
    assert 'StringFormat("%d%02d", bank, index % STATE_FIELDS_PER_LEG)' in body("StateCellKey")
    assert len(f"AL{-2**63}.{2**64 - 1:016X}.{2**64 - 1:016X}.215") <= 63
    save = body("SaveStateRecord")
    assert re.search(r"GlobalVariableSet\(StateCellKey.*GlobalVariablesFlush\(\);.*"
                     r"GlobalVariableSet\(commit.*GlobalVariablesFlush\(\);", save, re.S)
    state_name = "VirtualState" if portfolio.startswith("Netting") else "AuxState"
    assert "g_pendingExit[leg]" in body(f"Save{state_name}")
    assert "g_pendingExit[leg]" in body(f"Load{state_name}")
    assert "g_lastProcessedBar[leg]" in body(f"Save{state_name}")
    assert "g_lastProcessedBar[leg]" in body(f"Load{state_name}")
    replay = body("ProcessClosedBars")
    assert "iTime(_Symbol, PERIOD_H1, 1)" in replay and "PrepareBarReplay(latest)" in replay
    assert "iBarShift(_Symbol, PERIOD_H1, g_lastProcessedBar[leg], true)" in replay
    assert re.search(r"EvaluateExits\(shift, bar\);.*g_lastProcessedBar\[leg\] = bar;", replay, re.S)
    assert re.search(
        r"if\(saved && !replay && shift == 1.*EvaluateEntries\(shift, bar(?:, closedThisBar)?\);",
        replay,
        re.S,
    )
    assert "CopyRates(_Symbol, PERIOD_H1, shift, NEED, rates)" in body("ComputeAllIndicatorsAndSignals")

    deal = body("ConfirmedDeal")
    assert "ResultRetcode()" in deal and "ResultVolume() > 0.0" in deal
    assert "TRADE_RETCODE_DONE" in deal and "TRADE_RETCODE_DONE_PARTIAL" in deal
    assert "TRADE_RETCODE_TIMEOUT" in body("UncertainExecution")
    assert "TRADE_TRANSACTION_DEAL_ADD" in body("OnTradeTransaction")
    assert "HistoryDealGetDouble" in body("OnTradeTransaction")
    assert "g_pendingExit[leg] = bar" in body("ArmPendingExit")
    assert "RetryPendingExits();" in body("OnTick")
    retry = body("RetryPendingExits")
    assert "TradeSessionOpen()" in retry and "+ 5000" in retry
    assert "POSITION_SL" in body("MaintainProtection") and "PositionModify(" in body("MaintainProtection")

    lots = body("QuantizePositiveLots")
    assert all(f"SYMBOL_VOLUME_{spec}" in lots for spec in ("MIN", "MAX", "STEP"))
    assert "!InpAllowMinLotUpscale || vmin / rawLots > InpMaxUpscaleRatio" in lots
    assert "MathFloor((raw - vmin) / vstep" in body("FloorLots")
    assert "VolumeDigits(vstep)" in body("FloorLots")
    assert not re.search(r"NormalizeDouble\([^,]+,\s*2\s*\)", code)
    assert re.search(r"input bool\s+InpAllowMinLotUpscale\s*= true;", src)
    assert re.search(r"input double\s+InpMaxUpscaleRatio\s*= 2\.0;", src)
    assert re.search(r"input double\s+InpMinFreeMarginPct\s*= 25\.0;", src)
    check = body("EntryOrderCheck")
    assert "OrderCheck(req, check)" in check
    assert "check.retcode != 0 && check.retcode != TRADE_RETCODE_DONE" in check
    assert "check.margin_free <= AccountInfoDouble(ACCOUNT_EQUITY) * InpMinFreeMarginPct / 100.0" in check
    assert "eaGrossAfter > InpMaxTotalLots" in check and "symbolGrossAfter > InpMaxTotalLots" in check
    assert "SYMBOL_VOLUME_LIMIT" in check and "ORDER_VOLUME_CURRENT" in check

    assert re.search(r"input bool\s+InpAutoBrokerUtcOffset\s*= true;", src)
    assert re.search(r"input int\s+InpBrokerDstMode\s*= 1;", src)
    assert re.search(r"input int\s+InpBrokerUtcOffsetHours\s*= 2;", src)
    offset = body("RefreshLiveBrokerOffset")
    assert "MathRound((double)(TimeCurrent() - TimeGMT()) / 3600.0)" in offset
    assert "MathMax(-12, MathMin(14," in offset
    assert "IsEuDstUtc" in body("ServerToNyTime") and "IsUsDstUtc" in body("ServerToNyTime")
    clock = body("XauTradingClock")
    assert "+ 7 * 3600" in clock and "+ 2 * 86400" in clock and "+ 86400" in clock

    if portfolio.startswith("Netting"):
        assert re.search(r"input bool\s+InpAllowTakeoverManual\s*= false;", src)
        assert "HistorySelectByPosition(identifier)" in body("ManagedPosition")
        assert "DEAL_REASON_EXPERT" in body("ManagedPosition")
        entry = body("SubmitNetEntry")
        assert entry.index("EntryOrderCheck(req,") < entry.index("OrderSend(req,")
        assert "ActualNetLots()" in entry and "if(reconciled) CommitNetEntry(nowActual);" in entry
        assert "TRADE_RETCODE_DONE_PARTIAL" in retry and "result.volume > 0.0" in retry
        assert "req.position =" in retry and "FinishNetExit(remaining)" in retry
    else:
        entry = body("OpenLegPosition")
        assert entry.index("CheckLegEntry(req)") < entry.index("g_trade.PositionOpen(")
        assert "filled && GetLegRealPosition" in entry
        assert "PositionSelectByTicket" in body("SelectOwnedTicket") and "SelectOwnedTicket(current, leg)" in retry
        assert "PositionsTotal()" in body("TotalEaGrossLots")
        assert "g_trade.PositionClose(current," in retry and "ConfirmedDeal()" in retry
        if portfolio == "HedgingPro3in1":
            assert re.search(r"if\(lots0 > 0.0 && OpenLegPosition\(0,.*?\)\)\s*g_lastEntryDay\[0\] = dayKey;",
                             body("EvaluateEntries"))


def test_promoted_12_mt5_eas_catalog_and_download_variants(tmp_path: Path) -> None:
    settings = Settings(use_sqlite_state=True, sqlite_path=str(tmp_path / "ea12.db"))
    expected = {
        "AuLab_DorseyRvi_XAU_1h.mq5": 202619,
        "AuLab_AtrRatioBulge_XAU_1h.mq5": 202620,
        "AuLab_SwingArmFib_XAU_1h.mq5": 202621,
        "AuLab_RobustMad_XAU_1h.mq5": 202622,
        "AuLab_ChopDonchian_XAU_1h.mq5": 202623,
        "AuLab_DorseyMassIndex_XAU_1h.mq5": 202624,
        "AuLab_WaveTrend_XAU_1h.mq5": 202625,
        "AuLab_MadridRibbon_XAU_1h.mq5": 202626,
        "AuLab_DeMarkRei_XAU_1h.mq5": 202627,
        "AuLab_Cci100Hook_XAU_1h.mq5": 202628,
        "AuLab_VarianceRatio_XAU_1h.mq5": 202629,
        "AuLab_RunsTest_XAU_1h.mq5": 202630,
    }
    with TestClient(create_app(settings)) as client:
        for fname, magic in expected.items():
            pv = client.get(f"/api/ea/preview/{fname}?mode=hedging")
            assert pv.status_code == 200, f"Preview failed for {fname}: {pv.text}"
            assert pv.json()["magic"] == magic
            assert "CalcOrderLots" in pv.json()["source"]

            hedge_resp = client.get(f"/api/ea/download/{fname}?mode=hedging")
            assert hedge_resp.status_code == 200
            assert f"InpMagicNumber           = {magic};" in hedge_resp.text

            net_resp = client.get(f"/api/ea/download/{fname}?mode=netting")
            assert net_resp.status_code == 200
            assert "InpMagicNumber           = 0;" in net_resp.text


def test_datasource_dsn_masking_and_startup_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    db_path = tmp_path / "mask_and_recover.db"
    settings = Settings(use_sqlite_state=True, sqlite_path=str(db_path))

    # Seed a zombie 'running' backtest before app startup.
    store0 = init_state_store(settings)
    with store0.session() as db:
        db.add(
            BacktestRunRow(
                id="zombie_run_1",
                status="running",
                strategy_id="builtin_dual_ma_atr",
                strategy_name="Dual MA",
                strategy_source="builtin",
                strategy_code_snapshot="# snap",
                instrument="XAU",
                datasource_id="xau-market-1h",
                timeframe="1h",
                start_time=datetime(2026, 1, 1, tzinfo=UTC),
                end_time=datetime(2026, 2, 1, tzinfo=UTC),
                cost_json="{}",
            )
        )
        db.commit()

    with TestClient(create_app(settings)) as client:
        # Startup recovery must transition zombie 'running' rows to 'failed'.
        detail = client.get("/api/backtests/zombie_run_1").json()
        assert detail["status"] == "failed"
        assert "restart" in (detail["error_message"] or "").lower()

        dsn = (
            "postgresql://alice:SuperSecretPass@db.internal:5432/market"
            "?sslmode=require&password=query%40secret&Passfile=privatefile&sslkey=privatekey"
        )
        safe_dsn = "postgresql://alice:***@db.internal:5432/market?sslmode=require"
        created = client.post(
            "/api/datasources",
            json={
                "name": "Secret PG",
                "instrument": "XAU",
                "dsn": dsn,
                "schema_name": "public",
                "table_name": "market_bars_1h",
                "symbol_pattern": "XAUUSD%",
                "source_timeframe": "1h",
                "source_timezone": "UTC",
            },
        )
        assert created.status_code == 200, created.text
        assert created.json()["dsn"] == safe_dsn

        listed = client.get("/api/datasources").json()
        secret_row = next(d for d in listed if d["name"] == "Secret PG")
        assert secret_row["dsn"] == safe_dsn
        assert client.post("/api/datasources", json={
            **secret_row, "id": None, "dsn": "postgresql://alice@db/market?password=querysecret",
        }).json()["dsn"] == "postgresql://alice@db/market"

        def fail_pg(*args: Any) -> None:
            raise ValueError(f"Failed for {dsn} and query@secret")

        monkeypatch.setattr("aulab.api.routes.inspect_tables", fail_pg)
        monkeypatch.setattr("aulab.api.routes.preview_datasource", fail_pg)
        for response in (
            client.post("/api/datasources/inspect", json={"dsn": dsn}),
            client.post(f"/api/datasources/{secret_row['id']}/preview"),
        ):
            assert response.status_code == 400
            assert safe_dsn in response.json()["detail"]
            for secret in ("SuperSecretPass", "query@secret", "query%40secret", "privatefile", "privatekey"):
                assert secret not in response.text

        async def fail_worker(*args: Any) -> None:
            raise RuntimeError(f"Driver failed for {dsn} with query%40secret and privatekey")

        monkeypatch.setattr("aulab.api.routes.run_job_in_subprocess", fail_worker)
        run = client.post("/api/backtests", json={
            "strategy_id": "builtin_dual_ma_atr", "instrument": "XAU", "timeframe": "1h",
            "datasource_id": secret_row["id"], "start_time": "2026-09-01T00:00:00Z",
            "end_time": "2026-09-02T00:00:00Z",
        })
        assert run.status_code == 200
        detail = client.get(f"/api/backtests/{run.json()['run_id']}").json()
        assert detail["status"] == "failed"
        assert detail["error_message"] == f"Driver failed for {safe_dsn} with *** and ***"
        assert detail["error_message"] in detail["logs"]


@pytest.mark.parametrize("schema", ["public", "PuBlIc"])
def test_pg_state_rejects_public_before_creating_engine(
    schema: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aulab.db.state import init_state_store

    def unexpected_engine(*args: Any, **kwargs: Any) -> None:
        pytest.fail("State initialization attempted to connect to PostgreSQL")

    monkeypatch.setattr("aulab.db.state.create_engine", unexpected_engine)
    with pytest.raises(ValueError, match="state_schema cannot be public"):
        init_state_store(Settings(state_db_dsn="postgresql://localhost/test", state_schema=schema))


def test_alpha_gate_reads_datasource_from_existing_read_only_state(tmp_path: Path) -> None:
    from scripts.alpha_gate import _read_duka_dsn

    path = tmp_path / "state.db"
    settings = Settings(use_sqlite_state=True, sqlite_path=str(path))
    with pytest.raises(sqlite3.OperationalError):
        _read_duka_dsn(settings)
    assert not path.exists()

    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("CREATE TABLE datasources (id TEXT, dsn TEXT)")
            db.execute("INSERT INTO datasources VALUES (?, ?)", ("xau-dukascopy-bid-1h", "postgresql://test"))
    before = path.read_bytes()
    assert _read_duka_dsn(settings) == "postgresql://test"
    assert path.read_bytes() == before
