"""Offline deterministic tests for P0 Anti-Chase Guard & P1 Gold Macro Event Calendar."""

from datetime import UTC, datetime

from aulab.data.macro_calendar import (
    _live_row_to_scheduled,
    build_macro_calendar_timeline,
    evaluate_macro_guard,
)
from aulab.domain import LiveChartResponse, LiveSignalEvent, MonitorTileItem
from aulab.engine.monitor_board import _annotate_tile_chase_guard, build_market_summary
from aulab.engine.telegram_notifier import format_telegram_signal


def _sample_tile(
    sid: str,
    state: str,
    entry: float | None = 3675.0,
    sl: float | None = 3720.0,
    bars_held: int = 1,
) -> MonitorTileItem:
    return MonitorTileItem(
        rank=1,
        tier="S",
        composite_score=94.0,
        strategy_id=sid,
        strategy_name=sid,
        archetype="session_momentum",
        archetype_label="时段动量派",
        timeframe="1h",
        sharpe=1.5,
        total_return_pct=118.0,
        max_drawdown_pct=8.5,
        ret_mdd=13.9,
        position_state=state,  # type: ignore[arg-type]
        entry_price=entry,
        bars_held=bars_held,
        suggested_sl=sl,
        last_action="SELL" if state == "SHORT" else ("BUY" if state == "LONG" else None),
        last_action_reason="test",
        is_fresh_signal=(bars_held == 1 and state != "FLAT"),
        has_ea=True,
    )


def test_macro_calendar_dec4_nfp_yellow_and_red_windows() -> None:
    # Friday 2026-12-04 17:30 Beijing (09:30 UTC, 4h before 21:30 BJT NFP) -> YELLOW guard!
    lvl_y, title_y, _det_y, up_y, alerts_y = evaluate_macro_guard(
        datetime(2026, 12, 4, 9, 30, tzinfo=UTC), "XAU"
    )
    assert lvl_y == "YELLOW"
    assert "非农" in title_y
    assert any(a.code == "US_NFP" and a.severity == "warning" for a in alerts_y)
    assert up_y and up_y[0].code == "US_NFP" and up_y[0].minutes_until == 240

    # 20:45 Beijing (12:45 UTC, 45m before NFP) -> RED guard!
    lvl_r, title_r, _det_r, _up_r, alerts_r = evaluate_macro_guard(
        datetime(2026, 12, 4, 12, 45, tzinfo=UTC), "XAU"
    )
    assert lvl_r == "RED"
    assert "禁开新仓" in title_r
    assert any(a.code == "US_NFP" and a.severity == "danger" for a in alerts_r)

    # 22:15 Beijing (14:15 UTC, 45m after NFP) -> clears back to GREEN
    lvl_g, _, _, _, alerts_g = evaluate_macro_guard(
        datetime(2026, 12, 4, 14, 15, tzinfo=UTC), "XAU"
    )
    assert lvl_g == "GREEN"
    assert alerts_g == []


def test_macro_calendar_fomc_and_cpi_schedule() -> None:
    # 2026-12-09 FOMC is at 14:00 EST = 19:00 UTC
    # 16:00 UTC (3h prior) -> YELLOW; 18:30 UTC (30m prior) -> RED
    lvl_y, _, _, _, alerts_y = evaluate_macro_guard(
        datetime(2026, 12, 9, 16, 0, tzinfo=UTC), "XAU"
    )
    assert lvl_y == "YELLOW"
    assert any(a.code == "US_FOMC" for a in alerts_y)

    lvl_r, _, _, _, alerts_r = evaluate_macro_guard(
        datetime(2026, 12, 9, 18, 30, tzinfo=UTC), "XAU"
    )
    assert lvl_r == "RED"
    assert any(a.code == "US_FOMC" and a.severity == "danger" for a in alerts_r)

    # 2026-12-10 CPI is at 08:30 EST = 13:30 UTC -> 13:00 UTC is RED
    lvl_cpi, _, _, _, alerts_cpi = evaluate_macro_guard(
        datetime(2026, 12, 10, 13, 0, tzinfo=UTC), "XAU"
    )
    assert lvl_cpi == "RED"
    assert any(a.code == "US_CPI" and a.severity == "danger" for a in alerts_cpi)


def test_chase_guard_blocks_stale_short_and_macro_red() -> None:
    # Friday 17:30 scenario: short entered at 3675 6 bars ago, now at 3640 (ATR=18 -> +1.94 ATR drift)
    stale = _annotate_tile_chase_guard(
        _sample_tile("builtin_chande_qstick_trend", "SHORT", entry=3675.0, sl=3720.0, bars_held=6),
        last_price=3640.0,
        atr_value=18.0,
        macro_guard_level="YELLOW",
    )
    assert stale.chase_status == "DO_NOT_CHASE"
    assert stale.drift_atr is not None and stale.drift_atr > 1.5
    assert stale.sl_distance_pts == 80.0
    assert stale.is_core5 is True

    # Fresh signal under GREEN -> FRESH_ENTRY
    fresh = _annotate_tile_chase_guard(
        _sample_tile("builtin_first2h_ib_clv_st", "SHORT", entry=3645.0, sl=3690.0, bars_held=1),
        last_price=3642.0,
        atr_value=18.0,
        macro_guard_level="GREEN",
    )
    assert fresh.chase_status == "FRESH_ENTRY"
    assert fresh.chase_label == "可跟买点"

    # Same fresh signal under RED macro guard -> MACRO_BLOCKED
    blocked = _annotate_tile_chase_guard(
        _sample_tile("builtin_first2h_ib_clv_st", "SHORT", entry=3645.0, sl=3690.0, bars_held=1),
        last_price=3642.0,
        atr_value=18.0,
        macro_guard_level="RED",
    )
    assert blocked.chase_status == "MACRO_BLOCKED"

    # Pullback near entry (bars_held=4, slight adverse drift -0.2 ATR, healthy SL cushion) -> PULLBACK_OK
    pb = _annotate_tile_chase_guard(
        _sample_tile("builtin_london_ny_momentum", "LONG", entry=3650.0, sl=3600.0, bars_held=4),
        last_price=3646.0,
        atr_value=18.0,
        macro_guard_level="GREEN",
    )
    assert pb.chase_status == "PULLBACK_OK"


def test_market_summary_core5_net_exposure_and_anti_chase_takeaway() -> None:
    tiles = [
        _annotate_tile_chase_guard(
            _sample_tile("builtin_london_ny_momentum", "SHORT", entry=3690.0, sl=3740.0, bars_held=8),
            last_price=3640.0,
            atr_value=18.0,
            macro_guard_level="YELLOW",
        ),
        _annotate_tile_chase_guard(
            _sample_tile("builtin_first2h_ib_clv_st", "FLAT", entry=None, sl=None, bars_held=0),
            last_price=3640.0,
            atr_value=18.0,
            macro_guard_level="YELLOW",
        ),
    ]
    summary = build_market_summary(
        tiles,
        transitions=[],
        last_price=3640.0,
        now_utc=datetime(2026, 12, 4, 10, 0, tzinfo=UTC),  # 18:00 BJT, 3.5h before NFP
        instrument="XAU",
    )
    assert summary.macro_guard_level == "YELLOW"
    assert summary.fresh_actionable_count == 0
    assert summary.do_not_chase_count == 1
    assert summary.core5_total_count == 2
    assert summary.core5_short_count == 1
    assert summary.core5_net_exposure_pct < 0
    assert any("黄灯" in line for line in summary.takeaways)
    assert any("存量老单" in line for line in summary.takeaways)


def test_telegram_signal_prepends_macro_guard_banner() -> None:
    ts_red = datetime(2026, 12, 4, 13, 0, tzinfo=UTC)  # 21:00 BJT, 30m before NFP -> RED
    snap = LiveChartResponse(
        instrument="XAU",
        contract="XAUUSD.OTC",
        timeframe="1h",
        strategy_id="builtin_first2h_ib_clv_st",
        strategy_name="首2小时开盘区间×CLV",
        server_time=ts_red,
        latest_bar_time=ts_red,
        bar_close_time=ts_red,
        is_forming_bar=False,
        last_price=3649.0,
        atr_value=18.0,
        suggested_sl_distance=45.0,
        manual_lots=0.05,
        lot_oz=100.0,
        estimated_risk_usd=225.0,
        suggested_long_sl=3604.0,
        suggested_short_sl=3694.0,
        position_state="SHORT",
        bars=[],
        overlays=[],
        signals=[],
    )
    sig = LiveSignalEvent(
        id="sig1",
        timestamp=ts_red,
        bar_time=int(ts_red.timestamp()),
        action="SELL",
        price=3649.0,
        sl_price=3694.0,
        reason="short_entry",
        is_latest_bar=True,
    )
    msg = format_telegram_signal(snap, sig)
    assert "宏观红灯" in msg
    assert "禁开新仓" in msg


def test_macro_timeline_includes_past_and_future_and_parses_live_ff_rows() -> None:
    # Check 2026-12-07 03:30 UTC (11:30 BJT): Dec 4 NFP is PAST, Dec 9 FOMC & Dec 10 CPI are UPCOMING
    cal = build_macro_calendar_timeline(
        now_utc=datetime(2026, 12, 7, 3, 30, tzinfo=UTC),
        instrument="XAU",
        days_past=7,
        days_ahead=35,
    )
    codes = {e.code for e in cal.events}
    assert "US_NFP" in codes
    assert "US_FOMC" in codes
    assert "US_CPI" in codes
    assert any(e.code == "US_NFP" and e.status == "PAST" for e in cal.events)
    assert any(e.code == "US_FOMC" and e.status == "UPCOMING" for e in cal.events)
    assert any(e.code == "US_CPI" and e.status == "UPCOMING" for e in cal.events)
    # Events must be strictly non-decreasing in release_time_utc
    times = [e.release_time_utc for e in cal.events]
    assert times == sorted(times)

    # Live ForexFactory USD row parsing preserves forecast & previous
    live_ev = _live_row_to_scheduled(
        {
            "raw_title": "Federal Funds Rate",
            "ff_impact": "High",
            "release_time_utc": "2026-12-09T19:00:00+00:00",
            "forecast": "4.25%",
            "previous": "4.00%",
        }
    )
    assert live_ev is not None
    assert live_ev.code == "US_FOMC"
    assert live_ev.impact == "CRITICAL"
    assert live_ev.forecast == "4.25%"
    assert live_ev.previous == "4.00%"
    assert live_ev.source == "live_sync"
