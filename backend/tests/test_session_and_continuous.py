"""Deterministic tests for Trading Session assignment, resampling, and Continuous Series stitching."""

from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from aulab.data.continuous import build_continuous_series
from aulab.data.session import (
    assign_trading_day,
    cny_gram_to_usd_oz,
    detect_market_risk_windows,
    is_monday_open_blackout,
    resample_bars,
    usd_oz_to_cny_gram,
    validate_timeframe_order,
)


def test_au_night_session_belongs_to_next_trading_day() -> None:
    # 2026-10-12 21:30 Asia/Shanghai == 2026-10-12 13:30 UTC -> belongs to 2026-10-13
    ts_night = datetime(2026, 10, 12, 13, 30, tzinfo=UTC)
    assert assign_trading_day(ts_night, "AU") == date(2026, 10, 13)

    # 2026-10-13 01:00 Asia/Shanghai == 2026-10-12 17:00 UTC -> already Tuesday 2026-10-13
    ts_after_midnight = datetime(2026, 10, 12, 17, 0, tzinfo=UTC)
    assert assign_trading_day(ts_after_midnight, "AU") == date(2026, 10, 13)

    # Friday night 21:30 Shanghai (2026-10-16 13:30 UTC) -> Monday 2026-10-19
    ts_friday_night = datetime(2026, 10, 16, 13, 30, tzinfo=UTC)
    assert assign_trading_day(ts_friday_night, "AU") == date(2026, 10, 19)


def test_au_daily_resample_groups_night_and_day_into_same_trading_bar() -> None:
    bars = pd.DataFrame(
        [
            # Monday 21:00 Shanghai -> Tuesday trading day
            {"timestamp": datetime(2026, 10, 12, 13, 0, tzinfo=UTC), "open": 600.0, "high": 605.0, "low": 598.0, "close": 603.0, "volume": 100.0, "contract": "au2612.SHFE"},
            # Tuesday 10:00 Shanghai -> Tuesday trading day
            {"timestamp": datetime(2026, 10, 13, 2, 0, tzinfo=UTC), "open": 603.0, "high": 610.0, "low": 601.0, "close": 608.0, "volume": 250.0, "contract": "au2612.SHFE"},
        ]
    )
    daily = resample_bars(bars, "AU", "1d")
    assert len(daily) == 1
    assert daily.iloc[0]["open"] == 600.0
    assert daily.iloc[0]["high"] == 610.0
    assert daily.iloc[0]["low"] == 598.0
    assert daily.iloc[0]["close"] == 608.0
    assert daily.iloc[0]["volume"] == 350.0


def test_continuous_series_monotonic_and_backward_adjusted() -> None:
    # Three days (10:00 Shanghai = 02:00 UTC), two contracts: au2612 and au2702.
    # Day 1: au2612 has higher OI (selected).
    # Day 2: au2702 overtakes OI (used for Day 3 decision, no look-ahead on Day 2).
    # Day 3: switches to au2702, and even if au2612 spiked back on Day 3 it must NOT roll backwards.
    d1 = datetime(2026, 10, 12, 2, 0, tzinfo=UTC)
    d2 = d1 + timedelta(days=1)
    d3 = d1 + timedelta(days=2)
    rows = [
        {"timestamp": d1, "contract": "au2612.SHFE", "open": 600.0, "high": 601.0, "low": 599.0, "close": 600.0, "volume": 1000.0, "open_interest": 5000.0},
        {"timestamp": d1, "contract": "au2702.SHFE", "open": 610.0, "high": 611.0, "low": 609.0, "close": 610.0, "volume": 400.0, "open_interest": 3000.0},
        {"timestamp": d2, "contract": "au2612.SHFE", "open": 602.0, "high": 603.0, "low": 601.0, "close": 602.0, "volume": 800.0, "open_interest": 4000.0},
        {"timestamp": d2, "contract": "au2702.SHFE", "open": 614.0, "high": 615.0, "low": 613.0, "close": 614.0, "volume": 1200.0, "open_interest": 6000.0},
        {"timestamp": d3, "contract": "au2612.SHFE", "open": 605.0, "high": 606.0, "low": 604.0, "close": 605.0, "volume": 9000.0, "open_interest": 9000.0},
        {"timestamp": d3, "contract": "au2702.SHFE", "open": 615.0, "high": 616.0, "low": 614.0, "close": 615.0, "volume": 1500.0, "open_interest": 6500.0},
    ]
    stitched, rollovers = build_continuous_series(pd.DataFrame(rows), "AU", adjust_method="backward_additive")
    assert list(stitched["contract"]) == ["au2612.SHFE", "au2612.SHFE", "au2702.SHFE"]
    assert len(rollovers) == 1
    assert rollovers[0].from_contract == "au2612.SHFE"
    assert rollovers[0].to_contract == "au2702.SHFE"
    # Day 2 gap between au2702 (614) and au2612 (602) is +12, added backward to Day 1 & Day 2.
    assert stitched.iloc[0]["close"] == 612.0
    assert stitched.iloc[1]["close"] == 614.0
    assert stitched.iloc[2]["close"] == 615.0


def test_continuous_series_falls_back_to_volume_when_oi_missing() -> None:
    d1 = datetime(2026, 10, 12, 2, 0, tzinfo=UTC)
    d2 = d1 + timedelta(days=1)
    rows = [
        {"timestamp": d1, "contract": "GC2612.COMEX", "open": 2600.0, "high": 2605.0, "low": 2595.0, "close": 2600.0, "volume": 5000.0, "open_interest": float("nan")},
        {"timestamp": d1, "contract": "GC2702.COMEX", "open": 2620.0, "high": 2625.0, "low": 2615.0, "close": 2620.0, "volume": 8000.0, "open_interest": float("nan")},
        {"timestamp": d2, "contract": "GC2612.COMEX", "open": 2605.0, "high": 2610.0, "low": 2600.0, "close": 2605.0, "volume": 2000.0, "open_interest": float("nan")},
        {"timestamp": d2, "contract": "GC2702.COMEX", "open": 2625.0, "high": 2630.0, "low": 2620.0, "close": 2625.0, "volume": 9000.0, "open_interest": float("nan")},
    ]
    stitched, rollovers = build_continuous_series(pd.DataFrame(rows), "GC", adjust_method="raw")
    assert list(stitched["contract"]) == ["GC2612.COMEX", "GC2702.COMEX"]
    assert len(rollovers) == 1


def _contract_bar(ts: datetime, contract: str, oi: float) -> dict:
    return {
        "timestamp": ts, "contract": contract, "open": 600.0, "high": 601.0,
        "low": 599.0, "close": 600.0, "volume": 100.0, "open_interest": oi,
    }


def test_continuous_bootstrap_ignores_same_day_oi_and_skips_backward_roll() -> None:
    d1 = datetime(2026, 5, 11, 2, tzinfo=UTC)
    d2, d3, d4 = (d1 + timedelta(days=i) for i in (1, 2, 3))
    front, next_month = "AU2606", "AU2612"
    close1 = d1 + timedelta(hours=3)
    df = pd.DataFrame([
        _contract_bar(d1, front, 100),
        _contract_bar(d1, next_month, 20),
        _contract_bar(close1, front, 100),
        _contract_bar(close1, next_month, 150),
        _contract_bar(d2, front, 100),
        _contract_bar(d2, next_month, 150),
        _contract_bar(d3, front, 1000),
        _contract_bar(d4, "AU2702", 10),
    ])
    before, rolls = build_continuous_series(df, "AU", adjust_method="raw")
    assert before["timestamp"].tolist() == [d1, close1, d2, d4]
    assert before["contract"].tolist() == [front, front, next_month, "AU2702"]
    assert [roll.to_contract for roll in rolls] == [next_month, "AU2702"]

    df.loc[(df["timestamp"] == close1) & (df["contract"] == front), "open_interest"] = 500
    after, _ = build_continuous_series(df, "AU", adjust_method="raw")
    assert after["timestamp"].iloc[:2].tolist() == [d1, close1]
    assert after["contract"].iloc[:2].tolist() == [front, front]
    assert after.iloc[2]["contract"] == front


def test_continuous_ignores_contract_first_seen_after_open() -> None:
    d1 = datetime(2026, 5, 11, 2, tzinfo=UTC)
    later = d1 + timedelta(hours=3)
    df = pd.DataFrame([
        _contract_bar(d1, "AU2612", 10),
        _contract_bar(later, "AU2606", 1000),
        _contract_bar(later, "AU2612", 10),
    ])
    stitched, _ = build_continuous_series(df, "AU", adjust_method="raw")
    assert stitched["contract"].tolist() == ["AU2612", "AU2612"]


@pytest.mark.parametrize("year", [2019, 2029])
def test_continuous_resolves_single_digit_year_across_decades(year: int) -> None:
    d1 = datetime(year, 11, 20, 15, tzinfo=UTC)
    d2 = d1 + timedelta(days=1)
    df = pd.DataFrame([
        _contract_bar(d1, "GCZ9", 10),
        _contract_bar(d1, "GCG0", 100),
        _contract_bar(d2, "GCZ9", 10),
        _contract_bar(d2, "GCG0", 100),
    ])
    stitched, rollovers = build_continuous_series(df, "GC", adjust_method="raw")
    assert stitched["contract"].tolist() == ["GCZ9", "GCG0"]
    assert len(rollovers) == 1


def test_gold_unit_conversion_roundtrip() -> None:
    cny_g = usd_oz_to_cny_gram(2700.0, 7.10)
    back = cny_gram_to_usd_oz(cny_g, 7.10)
    assert abs(back - 2700.0) < 1e-6


def test_validate_timeframe_order_blocks_downsampling() -> None:
    validate_timeframe_order("1m", "1h")
    validate_timeframe_order("1h", "1h")
    with pytest.raises(ValueError, match="Cannot downsample"):
        validate_timeframe_order("1d", "15m")


def test_vectorized_trading_day_matches_scalar_across_us_dst_fallback() -> None:
    from aulab.data.session import add_trading_day_column

    # 2025-11-02 is US DST fall-back Sunday (25h local day in America/Chicago & America/New_York).
    timestamps = [
        datetime(2025, 10, 31, 22, 30, tzinfo=UTC),  # Fri 17:30 CDT -> Mon 2025-11-03
        datetime(2025, 11, 1, 15, 0, tzinfo=UTC),    # Sat 10:00 CDT -> Mon 2025-11-03
        datetime(2025, 11, 2, 23, 30, tzinfo=UTC),   # Sun 17:30 CST -> Mon 2025-11-03
    ]
    df = pd.DataFrame({"timestamp": pd.to_datetime(timestamps, utc=True)})
    for inst in ("GC", "XAU"):
        out = add_trading_day_column(df, inst)
        expected = [assign_trading_day(ts, inst) for ts in timestamps]
        assert list(out["trading_day"]) == expected


def test_continuous_series_handles_cme_codes_and_partial_oi() -> None:
    # COMEX letter-month codes: GCZ25 (Dec 2025) -> GCG26 (Feb 2026) must roll forward monotonically.
    # Day 1 has OI; Day 2 has NaN OI so Day 3 must fall back to Volume instead of alphabetical sort.
    d1 = datetime(2025, 11, 24, 15, 0, tzinfo=UTC)
    d2 = d1 + timedelta(days=1)
    d3 = d1 + timedelta(days=2)
    rows = [
        {"timestamp": d1, "contract": "GCZ25", "open": 2600.0, "high": 2605.0, "low": 2595.0, "close": 2600.0, "volume": 1000.0, "open_interest": 9000.0},
        {"timestamp": d1, "contract": "GCG26", "open": 2620.0, "high": 2625.0, "low": 2615.0, "close": 2620.0, "volume": 500.0, "open_interest": 3000.0},
        {"timestamp": d2, "contract": "GCZ25", "open": 2602.0, "high": 2606.0, "low": 2600.0, "close": 2602.0, "volume": 400.0, "open_interest": float("nan")},
        {"timestamp": d2, "contract": "GCG26", "open": 2624.0, "high": 2628.0, "low": 2620.0, "close": 2624.0, "volume": 8000.0, "open_interest": float("nan")},
        {"timestamp": d3, "contract": "GCZ25", "open": 2605.0, "high": 2608.0, "low": 2601.0, "close": 2605.0, "volume": 100.0, "open_interest": float("nan")},
        {"timestamp": d3, "contract": "GCG26", "open": 2628.0, "high": 2630.0, "low": 2625.0, "close": 2628.0, "volume": 9000.0, "open_interest": float("nan")},
    ]
    stitched, rollovers = build_continuous_series(pd.DataFrame(rows), "GC", adjust_method="backward_additive")
    assert list(stitched["contract"]) == ["GCZ25", "GCZ25", "GCG26"]
    assert len(rollovers) == 1
    assert rollovers[0].from_contract == "GCZ25"
    assert rollovers[0].to_contract == "GCG26"


def test_market_pg_normalizes_naive_local_timestamps_to_utc() -> None:
    from aulab.db.market_pg import _normalize_timestamps_to_utc

    naive_shanghai = pd.Series([datetime(2026, 10, 12, 21, 0, 0), datetime(2026, 10, 13, 9, 0, 0)])
    normalized = _normalize_timestamps_to_utc(naive_shanghai, "Asia/Shanghai")
    assert list(normalized) == [
        pd.Timestamp("2026-10-12T13:00:00Z"),
        pd.Timestamp("2026-10-13T01:00:00Z"),
    ]

    aware_utc = pd.Series([datetime(2026, 10, 12, 13, 0, 0, tzinfo=UTC)])
    normalized_aware = _normalize_timestamps_to_utc(aware_utc, "Asia/Shanghai")
    assert normalized_aware.iloc[0] == pd.Timestamp("2026-10-12T13:00:00Z")


def test_monday_open_blackout_handles_dst_and_instruments() -> None:
    # Winter EST: 2026-12-07 07:00 Beijing == 2026-12-06 23:00 UTC (Sun 18:00 EST)
    assert is_monday_open_blackout(datetime(2026, 12, 6, 23, 0, tzinfo=UTC), "XAU", 60) is True
    assert is_monday_open_blackout(datetime(2026, 12, 6, 23, 45, tzinfo=UTC), "XAU", 60) is True
    assert is_monday_open_blackout(datetime(2026, 12, 7, 0, 0, tzinfo=UTC), "XAU", 60) is False
    assert is_monday_open_blackout(datetime(2026, 12, 6, 23, 15, tzinfo=UTC), "XAU", 0) is False

    # Summer EDT: 2026-07-06 06:00 Beijing == 2026-07-05 22:00 UTC (Sun 18:00 EDT)
    assert is_monday_open_blackout(datetime(2026, 7, 5, 22, 0, tzinfo=UTC), "XAU", 60) is True
    assert is_monday_open_blackout(datetime(2026, 7, 5, 23, 0, tzinfo=UTC), "XAU", 60) is False

    # SHFE AU: Monday 09:00-09:59 Asia/Shanghai == 01:00-01:59 UTC
    assert is_monday_open_blackout(datetime(2026, 12, 7, 1, 15, tzinfo=UTC), "AU", 60) is True
    assert is_monday_open_blackout(datetime(2026, 12, 7, 2, 0, tzinfo=UTC), "AU", 60) is False


def test_detect_market_risk_windows_nfp_macro_and_monday_open() -> None:
    # First Friday of Dec 2026 at 21:25 Beijing (08:25 EST) -> US_NFP danger
    nfp_alerts = detect_market_risk_windows(datetime(2026, 12, 4, 13, 25, tzinfo=UTC), "XAU")
    assert [a.code for a in nfp_alerts] == ["US_NFP"]
    assert nfp_alerts[0].severity == "danger"

    # Second Friday at 21:25 Beijing -> regular US_MACRO_DATA warning (not NFP)
    macro_alerts = detect_market_risk_windows(datetime(2026, 12, 11, 13, 25, tzinfo=UTC), "XAU")
    assert [a.code for a in macro_alerts] == ["US_MACRO_DATA"]
    assert macro_alerts[0].severity == "warning"

    # Monday reopen first hour -> MONDAY_OPEN warning
    mon_alerts = detect_market_risk_windows(datetime(2026, 12, 6, 23, 15, tzinfo=UTC), "XAU")
    assert [a.code for a in mon_alerts] == ["MONDAY_OPEN"]

    # Normal Tuesday afternoon Beijing (07:00 UTC / 02:00 EST) -> quiet
    assert detect_market_risk_windows(datetime(2026, 12, 8, 7, 0, tzinfo=UTC), "XAU") == []
