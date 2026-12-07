"""Zero-delay (+0h) Trading-Day calendar-terminal sealer for 1h-hosted MTF strategies.

Aggregates incoming 1h OHLC bars into completed 6H, 8H, 12H, or 1d macro candles
strictly on each Instrument's Trading Session clock (17:00 NY for XAU, 17:00 Chicago
for GC, 21:00 Beijing for AU; DST-aware), sealing immediately at the scheduled terminal
hour so orders execute at the next 1h bar open (+0h delay, zero look-ahead).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from math import fsum
from typing import NamedTuple
from zoneinfo import ZoneInfo

from aulab.data.session import assign_trading_day
from aulab.domain import INSTRUMENT_PRESETS, InstrumentCode


class MacroBar(NamedTuple):
    """Completed higher-timeframe OHLC bar sealed from 1h inputs."""

    timestamp: datetime
    day: date
    opening: float
    high: float
    low: float
    close: float


def _seconds(clock: time) -> int:
    return 3600 * clock.hour + 60 * clock.minute + clock.second


def scheduled_hour(timestamp: datetime, instrument: InstrumentCode) -> bool:
    """Return True if the 1h bar timestamp falls inside the instrument's scheduled session."""
    session = INSTRUMENT_PRESETS[instrument].session
    local = timestamp.astimezone(ZoneInfo(session.timezone))
    weekday, clock = local.weekday(), local.time()
    if instrument == "AU":
        if weekday >= 5 and (weekday != 5 or clock >= time(2, 30)):
            return False
        if weekday == 0 and clock < time(2, 30):
            return False
    elif weekday >= 4 and not (
        (weekday == 4 and clock < session.day_roll_time)
        or (weekday == 6 and clock >= session.day_roll_time)
    ):
        return False
    start = _seconds(clock)
    for window in session.windows:
        left, right = _seconds(window.start), _seconds(window.end)
        if window.overnight:
            if start + 3600 > left or start < right:
                return True
        elif start + 3600 > left and start < right:
            return True
    return False


def next_open_hour(timestamp: datetime, instrument: InstrumentCode) -> datetime:
    """Find the next scheduled 1h bar timestamp strictly after `timestamp`."""
    candidate = timestamp.astimezone(UTC) + timedelta(hours=1)
    while not scheduled_hour(candidate, instrument):
        candidate += timedelta(hours=1)
    return candidate


def bucket_key(timestamp: datetime, instrument: InstrumentCode, hours: int) -> tuple[date, int]:
    """Map an hourly timestamp to its (trading_day, bucket_index) on the session clock."""
    spec = INSTRUMENT_PRESETS[instrument].session
    clock = timestamp.astimezone(ZoneInfo(spec.timezone)).time()
    offset = (_seconds(clock) - _seconds(spec.day_roll_time)) % 86400
    return assign_trading_day(timestamp, instrument), offset // (hours * 3600)


def is_scheduled_terminal(timestamp: datetime, instrument: InstrumentCode, hours: int) -> bool:
    """Return True if `timestamp` is the last scheduled 1h bar of its macro bucket."""
    return scheduled_hour(timestamp, instrument) and (
        bucket_key(timestamp, instrument, hours)
        != bucket_key(next_open_hour(timestamp, instrument), instrument, hours)
    )


class BucketSealer:
    """Strictly causal +0h macro-bar sealer with early-close/holiday fallback."""

    def __init__(self, instrument: InstrumentCode, hours: int) -> None:
        self.instrument = instrument
        self.hours = hours
        self.active: tuple[date, int] | None = None
        self.pending: MacroBar | None = None
        self.first_day: date | None = None
        self.can_seal = False
        self.scheduled_count = 0
        self.fallback_count = 0

    def push(
        self, timestamp: datetime, opening: float, high: float, low: float, close: float
    ) -> tuple[MacroBar, ...]:
        if not scheduled_hour(timestamp, self.instrument):
            return ()
        key = bucket_key(timestamp, self.instrument, self.hours)
        sealed: list[MacroBar] = []
        if key != self.active:
            if self.active is not None and key < self.active:
                raise ValueError("Macro buckets must arrive in Trading Day order")
            if self.pending is not None and self.can_seal:
                sealed.append(self.pending)
                self.fallback_count += 1
            if self.active is None:
                self.first_day = key[0]
                session = INSTRUMENT_PRESETS[self.instrument].session
                clock = timestamp.astimezone(ZoneInfo(session.timezone)).time()
                offset = (_seconds(clock) - _seconds(session.day_roll_time)) % 86400
                self.can_seal = offset % (self.hours * 3600) == 0
            else:
                self.can_seal = True
            if self.hours == 6 and key[0] == self.first_day:
                self.can_seal = False
            self.active = key
            self.pending = MacroBar(timestamp, key[0], opening, high, low, close)
        elif self.pending is not None:
            prior = self.pending
            self.pending = MacroBar(
                prior.timestamp,
                prior.day,
                prior.opening,
                max(prior.high, high),
                min(prior.low, low),
                close,
            )
        if self.pending is not None and is_scheduled_terminal(
            timestamp, self.instrument, self.hours
        ):
            if self.can_seal:
                sealed.append(self.pending)
                self.scheduled_count += 1
            self.pending = None
        return tuple(sealed)


class Wilder:
    """Incremental Wilder moving average (SMA seed -> RMA recursion)."""

    def __init__(self, period: int) -> None:
        self.period = period
        self.alpha = 1.0 / period
        self.seed: list[float] = []
        self.value: float | None = None

    def update(self, value: float) -> None:
        if self.value is None:
            self.seed.append(value)
            if len(self.seed) == self.period:
                self.value = fsum(self.seed) / self.period
        else:
            self.value = self.value * (1.0 - self.alpha) + value * self.alpha


def signed(value: float) -> int:
    """Return +1 for positive, -1 for negative, 0 for zero."""
    return int(value > 0) - int(value < 0)
