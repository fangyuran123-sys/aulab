"""Trading Session day assignment, OHLCV resampling, and gold unit helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from aulab.domain import INSTRUMENT_PRESETS, InstrumentCode

TROY_OUNCE_GRAMS = 31.1034768

TIMEFRAME_FREQ: dict[str, str] = {
    "1m": "1min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1h": "1h",
}

TIMEFRAME_MINUTES: dict[str, int] = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "1d": 1440,
}


def validate_timeframe_order(source_timeframe: str, target_timeframe: str) -> None:
    """Reject down-sampling requests (e.g., 1d source -> 15m target)."""
    src_min = TIMEFRAME_MINUTES.get(source_timeframe)
    tgt_min = TIMEFRAME_MINUTES.get(target_timeframe)
    if src_min is None or tgt_min is None:
        raise ValueError(f"Unsupported timeframe: {source_timeframe} -> {target_timeframe}")
    if tgt_min < src_min:
        raise ValueError(
            f"Cannot downsample from source timeframe '{source_timeframe}' to finer '{target_timeframe}'"
        )


def assign_trading_day(ts_utc: datetime, instrument: InstrumentCode) -> date:
    """Assign a UTC bar timestamp to the Instrument's Trading Session date.

    For example, AU night session (21:00-02:30 Asia/Shanghai) belongs to the next
    trading day, and Friday night rolls to Monday rather than Saturday.
    """
    spec = INSTRUMENT_PRESETS[instrument].session
    local_dt = ts_utc.astimezone(ZoneInfo(spec.timezone))
    trading_date = local_dt.date()
    if local_dt.time() >= spec.day_roll_time:
        trading_date = trading_date + timedelta(days=1)
    if spec.skip_weekends:
        while trading_date.weekday() >= 5:
            trading_date = trading_date + timedelta(days=1)
    return trading_date


def add_trading_day_column(df: pd.DataFrame, instrument: InstrumentCode) -> pd.DataFrame:
    """Vectorized Trading Session day assignment on a UTC DataFrame."""
    if df.empty:
        out = df.copy()
        out["trading_day"] = pd.Series(dtype="object")
        return out

    spec = INSTRUMENT_PRESETS[instrument].session
    local_ts = df["timestamp"].dt.tz_convert(ZoneInfo(spec.timezone))
    roll_seconds = spec.day_roll_time.hour * 3600 + spec.day_roll_time.minute * 60 + spec.day_roll_time.second
    local_seconds = local_ts.dt.hour * 3600 + local_ts.dt.minute * 60 + local_ts.dt.second

    # Strip timezone before calendar-day arithmetic so 25h DST fall-back days advance by exact calendar days.
    base_dates = local_ts.dt.tz_localize(None).dt.normalize()
    shift_days = (local_seconds >= roll_seconds).astype(int)
    td = base_dates + pd.to_timedelta(shift_days, unit="D")

    if spec.skip_weekends:
        # Saturday (5) -> +2d (Mon), Sunday (6) -> +1d (Mon)
        wd = td.dt.day_of_week
        weekend_shift = ((wd == 5).astype(int) * 2) + ((wd == 6).astype(int) * 1)
        td = td + pd.to_timedelta(weekend_shift, unit="D")

    out = df.copy()
    out["trading_day"] = td.dt.date
    return out


def resample_bars(df: pd.DataFrame, instrument: InstrumentCode, target_timeframe: str) -> pd.DataFrame:
    """Resample UTC OHLCV bars to the target timeframe respecting Trading Session boundaries."""
    if df.empty:
        return df.copy()

    ordered = df.sort_values("timestamp").copy()
    if target_timeframe == "1d":
        with_td = add_trading_day_column(ordered, instrument)
        grouped = with_td.groupby("trading_day", sort=True)
        agg = grouped.agg(
            timestamp=("timestamp", "last"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
            contract=("contract", "last"),
        ).reset_index(drop=True)
        return agg

    freq = TIMEFRAME_FREQ.get(target_timeframe)
    if not freq:
        raise ValueError(f"Unsupported timeframe: {target_timeframe}")

    indexed = ordered.set_index("timestamp")
    agg = indexed.resample(freq, label="left", closed="left").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        contract=("contract", "last"),
    )
    agg = agg.dropna(subset=["open", "high", "low", "close"]).reset_index()
    agg["timestamp"] = pd.to_datetime(agg["timestamp"], utc=True)
    return agg


def usd_oz_to_cny_gram(price_usd_oz: float, usd_cnh: float) -> float:
    """Convert USD/oz gold price to CNY/g using the provided USD/CNH rate."""
    return price_usd_oz * usd_cnh / TROY_OUNCE_GRAMS


def cny_gram_to_usd_oz(price_cny_g: float, usd_cnh: float) -> float:
    """Convert CNY/g gold price to USD/oz using the provided USD/CNH rate."""
    return price_cny_g * TROY_OUNCE_GRAMS / usd_cnh


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)
