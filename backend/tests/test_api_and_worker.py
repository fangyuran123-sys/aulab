"""API integration and subprocess worker tests using SQLite state and synthetic PG bars."""

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from aulab.api.app import create_app
from aulab.config import Settings
from aulab.db.state import BacktestRunRow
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

        old_cost = {**detail["cost"], "margin_mode": "fixed_per_lot", "fixed_margin": 0}
        with app.state.store.session() as db:
            run = db.get(BacktestRunRow, run_id)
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

    from aulab.db.state import init_state_store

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
