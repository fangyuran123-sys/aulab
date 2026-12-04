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
from aulab.db.state import init_state_store
from aulab.engine.live_signal import build_live_chart_snapshot
from aulab.engine.telegram_notifier import check_and_notify_once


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

    keltner_code = _builtin_to_summary("builtin_keltner_breakout").code
    res_full = build_live_chart_snapshot(
        raw_df=df,
        strategy_code=keltner_code,
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="15m",
        source_timeframe="15m",
        user_params={"period": 10, "atr_period": 10, "channel_mult": 1.2, "stop_mult": 5.5},
        now_utc=mid_bar_now,
    )
    assert [ov.name for ov in res_full.overlays] == ["Keltner上轨(10)", "Keltner中线(10)", "Keltner下轨(10)"]
    assert abs(res_full.suggested_sl_distance - round(res_full.atr_value * 5.5, 2)) <= 0.05
    assert len(res_full.signals) > 0

    # Setting trade_start_time after the last closed bar keeps indicators warmed up while starting FLAT.
    res_flat = build_live_chart_snapshot(
        raw_df=df,
        strategy_code=keltner_code,
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="15m",
        source_timeframe="15m",
        user_params={"period": 10, "atr_period": 10, "channel_mult": 1.2, "stop_mult": 5.5},
        now_utc=mid_bar_now,
        trade_start_time=mid_bar_now,
    )
    assert res_flat.position_state == "FLAT"
    assert res_flat.signals == []
    assert len(res_flat.overlays[0].points) == len(res_full.overlays[0].points)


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


def test_telegram_config_api_masking_and_monitor_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent_messages: list[tuple[str, str, str]] = []

    def _fake_send(token: str, chat_id: str, text: str, timeout: float = 10.0) -> None:
        sent_messages.append((token, chat_id, text))

    monkeypatch.setattr("aulab.api.routes.send_telegram_message", _fake_send)
    monkeypatch.setattr("aulab.engine.telegram_notifier.send_telegram_message", _fake_send)

    # Flat range before bar 120 keeps position flat; bar 120 breaks out cleanly and closes -> BUY.
    rows = [
        {
            "timestamp": datetime(2026, 11, 10, 0, 0, tzinfo=UTC) + timedelta(minutes=15 * i),
            "contract": "XAUUSD.OTC",
            "open": 4000.0 + (i % 3) * 0.4,
            "high": 4002.0,
            "low": 3998.0,
            "close": 4000.0 + (i % 3) * 0.4,
            "volume": 200.0,
            "open_interest": float("nan"),
        }
        for i in range(120)
    ]
    base_df = pd.DataFrame(rows)
    spiked_df = pd.DataFrame(
        rows
        + [
            {
                "timestamp": datetime(2026, 11, 10, 0, 0, tzinfo=UTC) + timedelta(minutes=15 * 120),
                "contract": "XAUUSD.OTC",
                "open": 4001.0,
                "high": 4035.0,
                "low": 4000.0,
                "close": 4032.0,
                "volume": 200.0,
                "open_interest": float("nan"),
            }
        ]
    )
    current_df = {"df": base_df}
    monkeypatch.setattr("aulab.engine.telegram_notifier.load_bars_df", lambda **kwargs: current_df["df"])

    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "tg_test.db"),
    )
    with TestClient(create_app(settings)) as client:
        put_resp = client.put(
            "/api/telegram",
            json={
                "enabled": True,
                "bot_token": "99887766:ABCDEF_SECRET_TOKEN",
                "chat_id": "123456789",
                "datasource_id": "xau-market-1m",
                "contract": "XAUUSD.OTC",
                "manual_lots": 0.04,
                "lot_oz": 100.0,
                "poll_interval_sec": 15,
                "watches": [
                    {
                        "id": "rule_a",
                        "name": "Rule A",
                        "enabled": True,
                        "strategy_id": "builtin_intraday_breakout_atr",
                        "datasource_id": "xau-market-1m",
                        "contract": "XAUUSD.OTC",
                        "timeframe": "15m",
                        "chat_id": "-100111222",
                        "manual_lots": 0.04,
                        "lot_oz": 100.0,
                        "params": {"lookback": 12, "atr_stop_mult": 2.5},
                    },
                    {
                        "id": "rule_b_disabled",
                        "name": "Disabled Rule",
                        "enabled": False,
                        "strategy_id": "builtin_intraday_breakout_atr",
                        "datasource_id": "xau-market-1m",
                        "contract": "XAUUSD.OTC",
                        "timeframe": "15m",
                        "chat_id": "-100999999",
                        "manual_lots": 0.04,
                        "lot_oz": 100.0,
                        "params": {"lookback": 12, "atr_stop_mult": 2.5},
                    },
                    {
                        "id": "rule_c_fallback",
                        "name": "Fallback Rule",
                        "enabled": True,
                        "strategy_id": "builtin_intraday_breakout_atr",
                        "datasource_id": "xau-market-1m",
                        "contract": "XAUUSD.OTC",
                        "timeframe": "15m",
                        "chat_id": "",
                        "manual_lots": 0.08,
                        "lot_oz": 100.0,
                        "params": {"lookback": 12, "atr_stop_mult": 2.5},
                    },
                ],
            },
        )
        assert put_resp.status_code == 200, put_resp.text
        view = put_resp.json()
        assert view["has_bot_token"] is True
        assert "SECRET" not in view["bot_token_masked"]
        assert view["bot_token_masked"].startswith("998877")

        # Updating chat_id without bot_token keeps the existing token intact.
        keep_resp = client.put(
            "/api/telegram",
            json={
                "enabled": True,
                "chat_id": "987654321",
                "datasource_id": "xau-market-1m",
                "contract": "XAUUSD.OTC",
                "manual_lots": 0.04,
                "lot_oz": 100.0,
                "poll_interval_sec": 15,
                "watches": view["watches"],
            },
        )
        assert keep_resp.status_code == 200
        assert keep_resp.json()["has_bot_token"] is True

        test_resp = client.post("/api/telegram/test", json={"chat_id": "-100111222", "label": "Rule A"})
        assert test_resp.status_code == 200
        assert len(sent_messages) == 1
        assert sent_messages[0][0] == "99887766:ABCDEF_SECRET_TOKEN"
        assert sent_messages[0][1] == "-100111222"

    store = init_state_store(settings)
    t_base = base_df.iloc[-1]["timestamp"].to_pydatetime() + timedelta(minutes=20)
    # Bootstrap pass records baseline without spamming historical alerts.
    assert check_and_notify_once(store, settings, now_utc=t_base) == 0
    assert len(sent_messages) == 1

    # New closed breakout bar arrives -> routes Rule A to -100111222 and Rule C to default 987654321.
    current_df["df"] = spiked_df
    t_spike_closed = spiked_df.iloc[-1]["timestamp"].to_pydatetime() + timedelta(minutes=16)
    assert check_and_notify_once(store, settings, now_utc=t_spike_closed) == 2
    assert len(sent_messages) == 3
    assert sent_messages[1][1] == "-100111222"
    assert "0.04" in sent_messages[1][2]
    assert "市价买单" in sent_messages[1][2]
    assert "可入场区间" in sent_messages[1][2]
    assert "建议有效期" in sent_messages[1][2]
    assert sent_messages[2][1] == "987654321"
    assert "0.08" in sent_messages[2][2]
    assert check_and_notify_once(store, settings, now_utc=t_spike_closed) == 0
    assert len(sent_messages) == 3


def test_dual_engine_partial_reduce_preserves_long_state_and_sl_side() -> None:
    """Reducing +2 LONG -> +1 LONG via set_target_position must NOT flip state to SHORT."""
    code = """
from aulab.sdk import BaseGoldStrategy

class DualReduceStrategy(BaseGoldStrategy):
    strategy_id = "test_dual_reduce"
    strategy_name = "Dual Reduce Test"
    default_timeframe = "15m"

    def on_bar(self) -> None:
        i = len(self.data)
        if i == 10:
            self.set_target_position(2, "both_legs_long")
        elif i == 15:
            self.set_target_position(1, "one_leg_exit")
"""
    df = _synthetic_xau_15m_df(25, spike_last_bar=False)
    last_ts = df.iloc[-1]["timestamp"].to_pydatetime()
    snap = build_live_chart_snapshot(
        raw_df=df,
        strategy_code=code,
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="15m",
        source_timeframe="15m",
        now_utc=last_ts + timedelta(minutes=20),
    )
    assert snap.position_state == "LONG"
    assert len(snap.signals) == 2
    reduce_sig = snap.signals[-1]
    assert "多头减仓" in (reduce_sig.order_type or "")
    assert reduce_sig.sl_price is not None and reduce_sig.sl_price < reduce_sig.price


def test_live_chart_guards_incomplete_resampled_bar_on_pg_lag() -> None:
    """When PG 1m ingestion lags by 10s past the hour, the incomplete 1h bar must stay forming."""
    base = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    # 12:00..13:58 (missing 13:59 sub-bar of the 13:00 1h bucket)
    rows = [
        {
            "timestamp": base + timedelta(minutes=i),
            "contract": "XAUUSD.OTC",
            "open": 4000.0,
            "high": 4002.0,
            "low": 3998.0,
            "close": 4001.0,
            "volume": 100.0,
            "open_interest": float("nan"),
        }
        for i in range(119)
    ]
    df = pd.DataFrame(rows)
    code = _builtin_to_summary("builtin_dual_ma_ema200").code
    # Wall clock is 14:00:10 UTC (10s past 13:00 bar close, while 13:59 sub-bar hasn't landed yet)
    snap = build_live_chart_snapshot(
        raw_df=df,
        strategy_code=code,
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="1h",
        source_timeframe="1m",
        now_utc=datetime(2026, 11, 10, 14, 0, 10, tzinfo=UTC),
    )
    assert snap.is_forming_bar is True
