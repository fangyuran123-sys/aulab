from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from aulab.api.app import create_app
from aulab.config import Settings
from aulab.db.state import SweepRunRow, TelegramAlertConfigRow, init_state_store
from aulab.domain import (
    LiveChartResponse,
    LiveOverlayPoint,
    LiveOverlaySeries,
    LiveSignalEvent,
    PerformanceMetrics,
    SweepTrialResult,
    TelegramWatchTarget,
)
from aulab.engine.decision_ai import audit_sweep_trials, review_live_signal
from aulab.engine.telegram_notifier import check_and_notify_once, format_telegram_signal


def _sample_live_snapshot(now: datetime | None = None) -> tuple[LiveChartResponse, LiveSignalEvent]:
    ts = now or datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    sig = LiveSignalEvent(
        id="sig_buy_1",
        timestamp=ts - timedelta(minutes=5),
        bar_time=int((ts - timedelta(minutes=5)).timestamp()),
        action="BUY",
        price=2680.5,
        sl_price=2668.5,
        order_type="MARKET",
        reason="SMC Sweep Reversal",
        is_latest_bar=True,
    )
    snap = LiveChartResponse(
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="15m",
        strategy_id="builtin_smc_sweep",
        strategy_name="SMC 流动性扫荡反转",
        server_time=ts,
        latest_bar_time=ts - timedelta(minutes=5),
        bar_close_time=ts + timedelta(minutes=10),
        is_forming_bar=True,
        last_price=2681.2,
        atr_value=6.0,
        suggested_sl_distance=12.0,
        manual_lots=0.04,
        lot_oz=100.0,
        estimated_risk_usd=48.0,
        suggested_long_sl=2669.2,
        suggested_short_sl=2693.2,
        position_state="LONG",
        latest_signal=sig,
        forming_hint="结构偏多",
        hint_details=["前低扫荡后收回"],
        bars=[{"time": int(ts.timestamp()), "open": 2678.0, "high": 2682.5, "low": 2676.5, "close": 2681.2}],
        overlays=[
            LiveOverlaySeries(
                name="EMA20",
                color="#f59e0b",
                points=[LiveOverlayPoint(time=int(ts.timestamp()), value=2675.0)],
            )
        ],
        signals=[sig],
    )
    return snap, sig


def _make_metrics(ret: float, dd: float, sharpe: float | None, trades: int) -> PerformanceMetrics:
    return PerformanceMetrics(
        currency="USD",
        initial_capital=100000.0,
        final_equity=100000.0 * (1.0 + ret / 100.0),
        total_return_pct=ret,
        annualized_return_pct=ret * 2.0,
        max_drawdown_abs=1000.0 * dd,
        max_drawdown_pct=dd,
        max_drawdown_duration_bars=12,
        sharpe_ratio=sharpe,
        sortino_ratio=sharpe,
        calmar_ratio=ret / dd if dd else None,
        total_trades=trades,
        win_rate_pct=55.0,
        profit_factor=1.45,
        avg_bars_held=8.0,
        total_commission=45.0,
        realized_pnl=1000.0 * ret,
        unrealized_pnl=0.0,
    )


def _recent_xau_1m_df(end_utc: datetime, bars: int = 300) -> pd.DataFrame:
    start = end_utc - timedelta(minutes=bars)
    timestamps = [start + timedelta(minutes=i) for i in range(bars)]
    idx = np.arange(bars, dtype=float)
    close_px = 2650.0 + 0.05 * idx + 4.0 * np.sin(idx / 12.0)
    open_px = np.roll(close_px, 1)
    open_px[0] = close_px[0]
    return pd.DataFrame(
        {
            "timestamp": timestamps,
            "symbol": ["XAUUSD.OTC"] * bars,
            "contract": ["XAUUSD.OTC"] * bars,
            "open": open_px,
            "high": np.maximum(open_px, close_px) + 1.2,
            "low": np.minimum(open_px, close_px) - 1.2,
            "close": close_px,
            "volume": np.full(bars, 120.0),
            "open_interest": np.zeros(bars),
        }
    )


def test_review_live_signal_parses_systemone_response(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}

    def _fake_post(api_url: str, state: Any, questions: dict[str, Any], timeout: float = 12.0) -> dict[str, Any]:
        captured["api_url"] = api_url
        captured["state"] = state
        captured["questions"] = questions
        captured["timeout"] = timeout
        return {
            "model": "StartLux-Decision-v1.1-4B-AutoThink",
            "latency_ms": 1420.5,
            "answers": {
                "regime": {"choice": "trend_continuation", "confidence": 0.78},
                "execute": {"noul": 0.8123},
                "quality": {
                    "score": 2.75,
                    "legend": {"0": "1_poor", "1": "2_weak", "2": "3_fair", "3": "4_good", "4": "5_strong"},
                    "probabilities": {"0": 0.02, "3": 0.73, "4": 0.25},
                },
            },
        }

    monkeypatch.setattr("aulab.engine.decision_ai.post_systemone", _fake_post)
    snap, sig = _sample_live_snapshot()
    settings = Settings(decision_enabled=True, decision_api_url="http://10.10.10.254:8092/v1/systemone")

    res = review_live_signal(snap, sig, settings)

    assert captured["api_url"] == "http://10.10.10.254:8092/v1/systemone"
    assert captured["questions"]["regime"]["type"] == "choice"
    assert captured["questions"]["execute"]["type"] == "noul"
    assert captured["questions"]["quality"]["type"] == "score"
    assert captured["state"]["signal_to_review"]["action"] == "BUY"
    assert res.model == "StartLux-Decision-v1.1-4B-AutoThink"
    assert res.regime_choice == "trend_continuation"
    assert res.regime_confidence == 0.78
    assert res.execute_prob == 0.8123
    assert res.quality_score == 3.75
    assert res.quality_probs["4_good"] == 0.73
    assert "顺势延续" in res.summary
    assert "3.8/5" in res.summary


def test_audit_sweep_trials_prefers_passed_and_maps_scores(monkeypatch: Any) -> None:
    calls = 0

    def _fake_post(_api_url: str, state: Any, questions: dict[str, Any], timeout: float = 12.0) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        assert state["strategy"] == "SMC"
        assert "overfit" in questions
        return {
            "model": "StartLux-Decision-v1.1-4B-AutoThink",
            "answers": {
                "overfit": {"noul": 0.18 if calls == 1 else 0.74},
                "verdict": {"choice": "live_candidate" if calls == 1 else "reject_overfit", "confidence": 0.82},
                "robustness": {"score": 3.4 if calls == 1 else 0.9},
            },
        }

    monkeypatch.setattr("aulab.engine.decision_ai.post_systemone", _fake_post)

    trials = [
        SweepTrialResult(
            trial_index=0,
            params={"fast": 5},
            is_metrics=_make_metrics(40.0, 5.0, 2.5, 4),
            oos_metrics=_make_metrics(-5.0, 8.0, -0.5, 1),
            passed_min_trades=False,
            score=-999.0,
        ),
        SweepTrialResult(
            trial_index=1,
            params={"fast": 12},
            is_metrics=_make_metrics(24.0, 4.0, 1.9, 25),
            oos_metrics=_make_metrics(11.0, 3.5, 1.6, 12),
            passed_min_trades=True,
            score=1.9,
        ),
        SweepTrialResult(
            trial_index=2,
            params={"fast": 20},
            is_metrics=_make_metrics(18.0, 6.0, 1.2, 20),
            oos_metrics=_make_metrics(-4.0, 7.0, -0.4, 9),
            passed_min_trades=True,
            score=1.2,
        ),
    ]

    resp = audit_sweep_trials("SMC", "XAU", "15m", trials, Settings(), top_n=2)
    assert calls == 2
    assert [a.trial_index for a in resp.audits] == [1, 2]
    assert resp.audits[0].verdict_choice == "live_candidate"
    assert resp.audits[0].robust_score == 4.4
    assert resp.audits[0].overfit_prob == 0.18
    assert resp.audits[1].verdict_choice == "reject_overfit"
    assert resp.audits[1].robust_score == 1.9


def test_telegram_copilot_attaches_ai_and_degrades_gracefully(tmp_path: Path, monkeypatch: Any) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    snap, sig = _sample_live_snapshot(now)

    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "aulab_tg_ai.db"),
        decision_enabled=True,
    )
    store = init_state_store(settings)
    with store.session() as db:
        cfg = db.get(TelegramAlertConfigRow, "default")
        if cfg is None:
            cfg = TelegramAlertConfigRow(id="default")
            db.add(cfg)
        cfg.enabled = True
        cfg.bot_token = "123456:fake-token"
        cfg.chat_id = "998877"
        cfg.last_checked_at = now - timedelta(minutes=15)
        cfg.watches_json = json.dumps(
            [
                TelegramWatchTarget(
                    id="w1",
                    name="SMC-15m",
                    enabled=True,
                    strategy_id="builtin_smc_sweep",
                    datasource_id="xau-market-1m",
                    contract="XAUUSD.OTC",
                    timeframe="15m",
                ).model_dump(mode="json")
            ]
        )
        db.commit()

    sent_texts: list[str] = []

    monkeypatch.setattr("aulab.engine.telegram_notifier.load_bars_df", lambda **_kw: _recent_xau_1m_df(now))
    monkeypatch.setattr("aulab.engine.telegram_notifier.build_live_chart_snapshot", lambda **_kw: snap)
    monkeypatch.setattr(
        "aulab.engine.telegram_notifier.send_telegram_message",
        lambda _tok, _cid, text: sent_texts.append(text),
    )

    # 1) When StartLux succeeds, Telegram message includes AI review line
    monkeypatch.setattr(
        "aulab.engine.decision_ai.post_systemone",
        lambda *_a, **_kw: {
            "model": "StartLux-Decision",
            "latency_ms": 900.0,
            "answers": {
                "regime": {"choice": "trend_continuation", "confidence": 0.8},
                "execute": {"noul": 0.77},
                "quality": {"score": 3.0},
            },
        },
    )
    sent = check_and_notify_once(store, settings, now_utc=now)
    assert sent == 1
    assert len(sent_texts) == 1
    assert "AI 复核" in sent_texts[0]
    assert "顺势延续" in sent_texts[0]

    # 2) When StartLux fails, Telegram alert is STILL delivered without AI line
    def _broken_ai(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("StartLux timeout")

    monkeypatch.setattr("aulab.engine.decision_ai.post_systemone", _broken_ai)
    with store.session() as db:
        cfg = db.get(TelegramAlertConfigRow, "default")
        watches = json.loads(cfg.watches_json)
        watches[0]["manual_lots"] = 0.05
        cfg.watches_json = json.dumps(watches)
        db.commit()

    sent_fallback = check_and_notify_once(store, settings, now_utc=now)
    assert sent_fallback == 1
    assert len(sent_texts) == 2
    assert "AI 复核" not in sent_texts[1]
    assert "开多信号" in sent_texts[1]
    assert sig.reason in sent_texts[1]

    plain_msg = format_telegram_signal(snap, sig, rule_name="X")
    assert "AI 复核" not in plain_msg

    # Signal inside US NFP window attaches explicit risk-window warning
    nfp_sig = sig.model_copy(update={"timestamp": datetime(2026, 12, 4, 13, 25, tzinfo=UTC)})
    nfp_msg = format_telegram_signal(snap, nfp_sig, rule_name="X")
    assert "时段风控" in nfp_msg
    assert "非农" in nfp_msg


def test_ai_api_routes_live_review_and_sweep_audit(tmp_path: Path, monkeypatch: Any) -> None:
    now = datetime.now(UTC)
    monkeypatch.setattr("aulab.api.routes.load_bars_df", lambda **_kw: _recent_xau_1m_df(now, bars=600))
    monkeypatch.setattr(
        "aulab.engine.decision_ai.post_systemone",
        lambda *_a, **_kw: {
            "model": "StartLux-Decision-v1.1-4B-AutoThink",
            "latency_ms": 1100.0,
            "answers": {
                "regime": {"choice": "mean_reversion", "confidence": 0.71},
                "execute": {"noul": 0.68},
                "quality": {"score": 2.5},
                "overfit": {"noul": 0.22},
                "verdict": {"choice": "live_candidate", "confidence": 0.85},
                "robustness": {"score": 3.1},
            },
        },
    )

    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "aulab_ai_routes.db"),
        decision_enabled=True,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        # Live chart AI review route
        live_res = client.post(
            "/api/live-chart/ai-review",
            json={
                "datasource_id": "xau-market-1m",
                "instrument": "XAU",
                "contract": "XAUUSD.OTC",
                "timeframe": "15m",
                "strategy_id": "builtin_smc_sweep",
                "params": {},
                "lookback_days": 7,
                "manual_lots": 0.04,
                "lot_oz": 100.0,
            },
        )
        assert live_res.status_code == 200, live_res.text
        live_data = live_res.json()
        assert live_data["regime_choice"] == "mean_reversion"
        assert live_data["quality_score"] == 3.5

        # Seed a succeeded sweep row directly in store
        sweep_id = "sweep_ai_test_1"
        trial = SweepTrialResult(
            trial_index=0,
            params={"lookback": 10},
            is_metrics=_make_metrics(22.0, 5.0, 1.8, 18),
            oos_metrics=_make_metrics(9.5, 4.2, 1.3, 8),
            passed_min_trades=True,
            score=1.8,
        )
        with app.state.store.session() as db:
            db.add(
                SweepRunRow(
                    id=sweep_id,
                    status="succeeded",
                    strategy_id="builtin_smc_sweep",
                    strategy_name="SMC 流动性扫荡反转",
                    strategy_code_snapshot="# test",
                    instrument="XAU",
                    datasource_id="xau-market-1m",
                    timeframe="15m",
                    config_json="{}",
                    progress_done=1,
                    progress_total=1,
                    results_json=json.dumps(
                        {
                            "total_bars": 500,
                            "is_bars": 350,
                            "oos_bars": 150,
                            "trials": [trial.model_dump(mode="json")],
                        }
                    ),
                )
            )
            db.commit()

        audit_res = client.post(f"/api/sweeps/{sweep_id}/ai-audit", json={"top_n": 3})
        assert audit_res.status_code == 200, audit_res.text
        audit_data = audit_res.json()
        assert audit_data["model"] == "StartLux-Decision-v1.1-4B-AutoThink"
        assert len(audit_data["audits"]) == 1
        assert audit_data["audits"][0]["verdict_choice"] == "live_candidate"
        assert audit_data["audits"][0]["robust_score"] == 4.1

        missing_res = client.post("/api/sweeps/nonexistent/ai-audit", json={"top_n": 3})
        assert missing_res.status_code == 404


def test_decision_ai_null_safe_parsing_and_monitor_disabled_guard(tmp_path: Path, monkeypatch: Any) -> None:
    def _null_heavy_post(
        _api_url: str,
        state: Any,
        questions: dict[str, Any],
        timeout: float = 12.0,
    ) -> dict[str, Any]:
        del state, questions, timeout
        return {
            "model": None,
            "latency_ms": None,
            "answers": {
                "overfit": {"noul": None},
                "verdict": None,
                "robustness": {"score": 4.8},
            },
        }

    monkeypatch.setattr("aulab.engine.decision_ai.post_systemone", _null_heavy_post)
    trial = SweepTrialResult(
        trial_index=0,
        params={"fast": 10},
        is_metrics=_make_metrics(15.0, 4.0, 1.5, 20),
        oos_metrics=_make_metrics(5.0, 3.0, 1.1, 10),
        passed_min_trades=True,
        score=1.5,
    )
    res = audit_sweep_trials("SMC", "XAU", "1h", [trial], Settings(), top_n=1)
    assert len(res.audits) == 1
    assert res.audits[0].overfit_prob == 0.5
    assert res.audits[0].robust_score <= 5.0

    # Disabled AI setting must reject /api/live/monitor-board/ai-review with 503 before calling model.
    settings = Settings(
        use_sqlite_state=True,
        sqlite_path=str(tmp_path / "aulab_ai_disabled.db"),
        decision_enabled=False,
    )
    with TestClient(create_app(settings)) as client:
        resp = client.post("/api/live/monitor-board/ai-review")
        assert resp.status_code == 503
