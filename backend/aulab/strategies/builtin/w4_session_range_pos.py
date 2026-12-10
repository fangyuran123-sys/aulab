"""Frozen, Trading Session-aware gold strategy."""

from math import isfinite
from statistics import median
from zoneinfo import ZoneInfo

from aulab.data.session import assign_trading_day
from aulab.domain import INSTRUMENT_PRESETS
from aulab.sdk.strategy import BaseGoldStrategy

SPEC = ('state_position', 'state', True, 'none')


class Rule:
    def __init__(self, instrument, minutes):
        self.instrument = instrument
        self.minutes = minutes
        self.zone = ZoneInfo("Asia/Shanghai" if instrument == "AU" else "America/New_York")
        self.roll_zone = ZoneInfo(INSTRUMENT_PRESETS[instrument].session.timezone)
        self.roll_minute = 1260 if instrument == "AU" else 1020
        self.day = None
        self.daily = []
        self.bar_count = 0
        self.atr = 0.0
        self.recent = []
        self.volumes = {}
        self.position = 0
        self.previous = 0.0
        self.previous2 = 0.0
        self.previous_clv = 0.0

    def step(self, ts, opening, high, low, close, volume, active=True):
        clock = ts.astimezone(self.zone)
        minute = clock.hour * 60 + clock.minute
        # AU H1 label 13:00 contains the 13:30 reopening, before the 14:00 last tradable H1.
        au = self.instrument == "AU"
        night = (minute >= 1260 or minute < 150) if au else minute >= 1080 or minute < 500
        day_start = 540 if au else (500 if self.minutes < 60 else 540)
        day_stop = 900 if au else (810 if self.minutes < 60 else 840)
        if au and not (
            night or 540 <= minute < 615 or 630 <= minute < 690 or
            (780 if self.minutes == 60 else 810) <= minute < 900
        ):
            return self.position
        xau = self.instrument == "XAU"
        if not au and (1020 <= minute < 1080 or (clock.weekday() == 6 and minute < 1080)
                       or clock.weekday() == 5 or (clock.weekday() == 4 and minute >= 1020)):
            return self.position
        trading_day = assign_trading_day(ts, self.instrument)
        roll_clock = ts.astimezone(self.roll_zone)
        elapsed = (roll_clock.hour * 60 + roll_clock.minute - self.roll_minute) % 1440
        if trading_day != self.day:
            if self.day is not None:
                old_close = self.daily[-1][3] if self.daily else self.day_open
                tr = max(self.day_high - self.day_low, abs(self.day_high - old_close),
                         abs(self.day_low - old_close))
                self.daily.append((self.day_open, self.day_high, self.day_low, self.previous, tr))
                self.daily = self.daily[-21:]
            self.day = trading_day
            self.day_open = opening
            self.day_high = high
            self.day_low = low
            self.open_high = high
            self.open_low = low
            self.night_open = 0.0
            self.night_high = 0.0
            self.night_low = 0.0
            self.night_close = 0.0
            self.handoff_open = 0.0
            self.handoff_high = 0.0
            self.handoff_low = 0.0
            self.handoff_volume = 0.0
            self.handoff_bars = 0

        tr = max(high - low, abs(high - self.previous), abs(low - self.previous)) if self.previous else high - low
        prior_atr = self.atr
        self.bar_count += 1
        self.atr += (tr - self.atr) / min(14, self.bar_count)
        self.day_high = max(self.day_high, high)
        self.day_low = min(self.day_low, low)
        clv = (2 * close - high - low) / (high - low) if high > low else 0.0

        if night:
            if not self.night_open:
                self.night_open = opening
                self.night_high = high
                self.night_low = low
            self.night_high = max(self.night_high, high)
            self.night_low = min(self.night_low, low)
            self.night_close = close

        # Observe only the first complete hour of the local day session.
        first_handoff = day_start <= minute < day_start + 60
        if first_handoff:
            if not self.handoff_bars:
                self.handoff_open, self.handoff_high, self.handoff_low = opening, high, low
            self.handoff_high = max(self.handoff_high, high)
            self.handoff_low = min(self.handoff_low, low)
            self.handoff_volume += volume if isfinite(volume) and volume > 0 else 0.0
            self.handoff_bars += 1
        handoff = first_handoff and minute + self.minutes >= day_start + 60
        if not au and self.minutes < 60:
            # 08:20–09:15 consists of 10 + 15 + 15 + 15 available minutes.
            handoff = minute == 540
            if handoff and not first_handoff:
                handoff = False
        handoff = handoff and self.night_open > 0 and self.handoff_bars >= 60 // self.minutes

        mode, stop, allow_short, volume_mode = SPEC
        open_hours = {"inside4": 4, "open6": 6}.get(mode, 3)
        # XAU Trading Day rolls 17:00 NY, but Globex and OTC reopen 18:00 NY.
        open_start = 60 if xau else 0
        if open_start <= elapsed < open_start + 60 * open_hours:
            self.open_high = max(self.open_high, high)
            self.open_low = min(self.open_low, low)
        candidate = 0
        if self.daily and self.bar_count >= 20:
            candidate = self.entry(mode, minute, elapsed, open_start, open_hours, handoff,
                                   opening, high, low, close, clv, prior_atr)

        if volume_mode != "none" and not xau:
            volume_key = -1 if first_handoff and mode == "night_break" else minute
            observed = self.handoff_volume if volume_key == -1 else volume
            if volume_key != -1 or handoff:
                history = self.volumes.setdefault(volume_key, [])
                # Zero/missing current quantity or fewer than five reference observations falls back to OHLC.
                if len(history) >= 5 and isfinite(observed) and observed > 0:
                    v_ratio = observed / median(history)
                    if volume_mode == "surge" and v_ratio < 1.5:
                        candidate = 0
                    if volume_mode == "weighted" and v_ratio * tr / max(prior_atr, 1e-12) < 1.75:
                        candidate = 0
                if isfinite(observed) and observed > 0:
                    history.append(observed)
                    self.volumes[volume_key] = history[-10:]

        position = self.position
        if position:
            state_exit = position * candidate == -1 or (
                mode == "state_inventory" and elapsed >= open_start + 300
            )
            if ((stop in ("state", "state_channel") and state_exit)
                    or (stop != "state" and self.exit(stop, close, high, low, minute, day_stop))):
                self.position = 0
        elif active and (candidate > 0 or (candidate < 0 and allow_short)):
            self.position = candidate
            self.extreme = high if candidate > 0 else low
            self.stop_line = close - candidate * 3.5 * self.atr
            self.acceleration = 0.01

        self.recent.append((high, low))
        self.recent = self.recent[-16:]
        self.previous2, self.previous = self.previous, close
        self.previous_clv = clv
        return self.position

    def entry(self, mode, minute, elapsed, start, hours, handoff, opening, high, low,
              close, clv, prior_atr):
        p = self.daily[-1]
        if mode.startswith("state_"):
            return self.regime(mode, elapsed, start, handoff, close)
        prior_high, prior_low = p[1], p[2]
        if mode in ("open3", "inside4", "open6", "calm_open"):
            if not start + hours * 60 <= elapsed < start + (hours + 5) * 60:
                return 0
            if mode == "inside4" and not (prior_low < self.open_low < self.open_high < prior_high):
                return 0
            if mode == "open6" and (self.open_high - self.open_low) >= (prior_high - prior_low) / 2:
                return 0
            prior_high, prior_low = self.open_high, self.open_low
        if mode in ("night_break", "night_wick", "night_drive", "gap_follow", "gap_fade",
                    "day_accept", "night_pullback", "close_reclaim"):
            if not handoff:
                return 0
            night_range = self.night_high - self.night_low
            if night_range <= 0:
                return 0
            gap = (self.handoff_open - self.night_close) / night_range
            move = (close - self.handoff_open) / night_range
            drift = (self.night_close - self.night_open) / night_range
            mid = (self.night_high + self.night_low) / 2
            if mode == "gap_follow":
                return 1 if gap >= 0.1 and move > 0 else -1 if gap <= -0.1 and move < 0 else 0
            if mode == "gap_fade":
                return 1 if gap <= -0.1 and close >= self.night_close else -1 if gap >= 0.1 and close <= self.night_close else 0
            if mode == "night_drive":
                return 1 if drift >= 0.5 and move > 0 else -1 if drift <= -0.5 and move < 0 else 0
            if mode == "night_break":
                return 1 if close > self.night_high else -1 if close < self.night_low else 0
            if mode == "night_wick":
                return (1 if self.handoff_low < self.night_low < close and move > 0
                        else -1 if self.handoff_high > self.night_high > close and move < 0 else 0)
            if mode == "night_pullback":
                return int(drift >= 0.35 and self.handoff_low < mid < close)
            if mode == "close_reclaim":
                return int(self.handoff_open < p[3] < close)
            return 1 if close > mid and move > 0 else -1 if close < mid and move < 0 else 0

        if mode.startswith("calm_") or mode == "coil":
            if len(self.daily) < 20:
                return 0
            fast = sum(d[4] for d in self.daily[-5:]) / 5
            slow = sum(d[4] for d in self.daily[-20:]) / 20
            if fast >= 0.85 * slow:
                return 0
            if mode == "calm_pressure" and p[3] <= 0.75 * p[1] + 0.25 * p[2]:
                return 0
            if mode == "coil" and not (self.daily[-2][2] < p[2] < p[1] < self.daily[-2][1]):
                return 0
        if mode == "weighted_position":
            if elapsed != start or len(self.daily) < 8:
                return 0
            last = self.daily[-3:]
            total_range = sum(b[1] - b[2] for b in last)
            score = sum(2 * b[3] - b[1] - b[2] for b in last) / total_range if total_range > 0 else 0
            return int(score > 1 / 3) - int(score < -1 / 3)
        if mode in ("closing_channel", "week_confirm", "week_retest", "week_failure", "week_mid",
                    "asym_channel", "quiet_week", "quality_week"):
            if len(self.daily) < 5:
                return 0
            last = self.daily[-5:]
            prior_high = max(b[1] for b in last)
            prior_low = min(b[2] for b in last)
            daily_mid = (p[1] + p[2]) / 2
            if mode == "closing_channel":
                prior_high, prior_low = max(b[3] for b in last), min(b[3] for b in last)
            elif mode == "week_retest":
                return (1 if self.day_high > prior_high > low and close > prior_high and clv > 0.5
                        else -1 if self.day_low < prior_low < high and close < prior_low and clv < -0.5 else 0)
            elif mode == "week_failure":
                return (1 if low < prior_low < close and clv > 0.5
                        else -1 if high > prior_high > close and clv < -0.5 else 0)
            elif mode == "week_mid":
                central = median((b[1] + b[2]) / 2 for b in last)
                width = sum(b[4] for b in last) / 10
                prior_high, prior_low = central + width, central - width
            elif mode == "asym_channel":
                prior_high = max(b[1] for b in last[-2:])
            elif mode == "quiet_week" and p[1] - p[2] >= median(b[1] - b[2] for b in last):
                return 0
            if mode == "week_confirm":
                return (1 if daily_mid < self.previous <= prior_high < close
                        else -1 if daily_mid > self.previous >= prior_low > close else 0)
            if mode == "quality_week":
                return (1 if p[3] > daily_mid and self.previous <= prior_high < close
                        else -1 if p[3] < daily_mid and self.previous >= prior_low > close else 0)
        if mode in ("two", "five", "calm_two", "coil"):
            count = 5 if mode == "five" else 2
            if len(self.daily) < count:
                return 0
            prior_high = max(d[1] for d in self.daily[-count:])
            prior_low = min(d[2] for d in self.daily[-count:])
        if mode == "nested":
            if len(self.daily) < 3:
                return 0
            a, b = self.daily[-3:-1]
            if not a[2] < b[2] < p[2] < p[1] < b[1] < a[1]:
                return 0
        if mode == "retest":
            return int(low < prior_high < close and self.previous <= prior_high and close > opening)
        if mode == "accept":
            return int(self.previous2 <= prior_high < self.previous < close and self.previous_clv > 0)
        if mode == "midcross":
            if len(self.daily) < 6:
                return 0
            levels = [(d[1] + d[2]) / 2 for d in self.daily[-6:]]
            return int(sum(levels[1:]) > sum(levels[:-1]) and self.previous <= levels[-1] < close)
        if mode == "swing":
            if len(self.daily) < 2:
                return 0
            old = self.daily[-2]
            return (1 if p[2] < old[2] < p[3] and self.previous <= p[3] + prior_atr < close
                    else -1 if p[1] > old[1] > p[3] and self.previous >= p[3] - prior_atr > close else 0)
        if mode == "pressure":
            if len(self.daily) < 2:
                return 0
            b = self.daily[-2]
            if not (b[3] > (b[1] + b[2]) / 2 and p[3] > (p[1] + p[2]) / 2 and p[1] > b[1]):
                return 0
        if mode == "drift":
            if len(self.daily) < 3 or not self.daily[-3][3] < self.daily[-2][3] < p[3]:
                return 0
            return int(self.previous <= (p[1] + p[2]) / 2 < close)
        if mode in ("prior", "open3", "inside4") and abs(clv) < 0.5:
            return 0
        return (1 if self.previous <= prior_high < close and clv >= 0
                else -1 if self.previous >= prior_low > close and clv <= 0 else 0)

    def regime(self, mode, elapsed, start, handoff, close):
        if len(self.daily) < 8:
            return 0
        if mode == "state_halfday" and not handoff:
            return 0
        if mode != "state_halfday" and not start <= elapsed < start + self.minutes:
            return 0
        history = self.daily[-8:]
        closes = [bar[3] for bar in history]
        previous, p = history[-2:]
        scale = sum(bar[4] for bar in history[-5:]) / 5
        midpoint = (p[1] + p[2]) / 2
        if mode == "state_median5":
            score = p[3] - median((b[1] + b[2]) / 2 for b in history[-6:-1])
            level = 0.25 * scale
        elif mode == "state_ema":
            fast, slow = closes[0], closes[0]
            for value in closes[1:]:
                fast += (value - fast) / 2
                slow += 2 * (value - slow) / 9
            score, level = fast - slow, 0.0
        elif mode == "state_channel":
            prior = closes[-6:-1]
            return 1 if p[3] > max(prior) else -1 if p[3] < min(prior) else 0
        elif mode == "state_flow":
            score = sum(b[3] - b[0] for b in history[-5:])
            level = sum(b[1] - b[2] for b in history[-5:]) / 5
        elif mode == "state_body":
            score = median(b[3] - b[0] for b in history[-3:])
            center = sum((b[1] + b[2]) / 2 for b in history[-3:]) / 3
            return 1 if score > 0 and p[3] > center else -1 if score < 0 and p[3] < center else 0
        elif mode == "state_drift":
            score, level = p[3] - median(closes[-4:-1]), 0.5 * scale
        elif mode == "state_er":
            score = closes[-1] - closes[-6]
            level = sum(abs(closes[k] - closes[k - 1]) for k in range(3, 8)) / 3
        elif mode == "state_rank":
            score = sum(int(closes[k] > closes[k - 1]) - int(closes[k] < closes[k - 1]) for k in range(4, 8))
            level = 1
        elif mode == "state_stop":
            upper = max(b[1] for b in history[-4:-1])
            lower = min(b[2] for b in history[-4:-1])
            score, level = p[3] - (upper + lower) / 2, (upper - lower) / 6
        elif mode == "state_position":
            score = sum((2 * b[3] - b[1] - b[2]) / (b[1] - b[2]) for b in history[-3:] if b[1] > b[2])
            level = 1
        elif mode == "state_double":
            middle = [(b[1] + b[2]) / 2 for b in history]
            fast = sum(middle[-3:]) - sum(middle[-4:-1])
            slow = sum(middle[-6:-3]) - sum(middle[-7:-4])
            return (1 if fast > 0 and slow > 0 and p[3] > midpoint else
                    -1 if fast < 0 and slow < 0 and p[3] < midpoint else 0)
        elif mode == "state_open":
            fair = (p[0] + p[1] + p[2] + p[3]) / 4
            return (1 if min(self.day_open, close) > fair + scale / 2 else
                    -1 if max(self.day_open, close) < fair - scale / 2 else 0)
        elif mode == "state_pullback":
            tilt = history[-3][3] - history[-6][3]
            mid = (previous[0] + previous[3]) / 2
            return (1 if tilt > scale and previous[3] < previous[0] and p[3] > mid else
                    -1 if tilt < -scale and previous[3] > previous[0] and p[3] < mid else 0)
        elif mode == "state_asymmetry":
            score = sum(b[3] - b[0] for b in history[-5:])
            level = sum(abs(b[3] - b[0]) for b in history[-5:]) / 3
        elif mode == "state_inventory":
            return 1 if self.day_open < p[2] < close else -1 if self.day_open > p[1] > close else 0
        else:
            third = (p[1] - p[2]) / 3
            mid = (self.night_high + self.night_low) / 2
            return (1 if close > mid and self.handoff_open < p[1] - third < close else
                    -1 if close < mid and self.handoff_open > p[2] + third > close else 0)
        return int(score > level) - int(score < -level)

    def exit(self, stop, close, high, low, minute, day_stop):
        side = self.position
        if stop == "state_channel":
            p = self.daily[-1]
            return (close < p[2] if side > 0 else close > p[1])
        if stop == "daymid":
            sample = self.daily[-2:]
            return side * (close - (max(b[1] for b in sample) + min(b[2] for b in sample)) / 2) < 0
        if stop == "session":
            return minute >= day_stop - 2 * self.minutes or side * (close - self.stop_line) < 0
        if stop == "channel":
            level = (min(b[1] for b in self.recent) if side > 0 else max(b[0] for b in self.recent))
            return side * (close - level) < 0 or side * (close - self.stop_line) < 0
        if side * (close - self.stop_line) < 0:
            return True
        edge = (close if stop == "slow" else high) if side > 0 else (close if stop == "slow" else low)
        if side * (edge - self.extreme) > 0:
            self.extreme = edge
            self.acceleration = min(0.08 if stop == "wick" else 0.10, self.acceleration + 0.01)
        next_stop = self.extreme - side * 4.5 * self.atr if stop == "atr" else (
            self.stop_line + self.acceleration * (self.extreme - self.stop_line)
        )
        bound = low if side > 0 else high
        self.stop_line = max(side * self.stop_line, min(side * bound, side * next_stop)) * side
        return False


class Squad9Strategy(BaseGoldStrategy):
    strategy_id = "builtin_w4_s9_session_range_position"
    strategy_name = "Wave4 · 三市场通用 3日CLV 换向状态机"
    description = "🧩 Wave4 跨市场全正冠军（XAU 30bp 0.322 · GC 3× 1.22 · MGC 3× 1.11 · AU 3× 1.21）：按标的交易日（AU夜盘/GC芝加哥/XAU纽约）滚动 3 日 CLV 均值超 ±1/3 状态换向。"
    category = "跨市场黄金"
    supported_instruments = ["XAU", "GC", "AU"]
    default_timeframe = "1h"

    def on_init(self):
        self.rule = Rule(self._instrument, {"1h": 60, "30m": 30, "15m": 15}[self._timeframe])

    def next(self):
        ts = self.bar_datetime()
        if self._trade_start_dt is not None and ts < self._trade_start_dt:
            self.observe(ts, False)
        super().next()

    def observe(self, ts, active):
        return self.rule.step(
            ts, self.data.open[0], self.data.high[0], self.data.low[0], self.data.close[0],
            self.data.volume[0], active,
        )

    def on_bar(self):
        target = self.observe(self.bar_datetime(), True)
        current = self.get_position()
        if current and target == 0:
            self.close_position()
        elif current == 0 and target:
            size = 3 if self._instrument == "XAU" else 1
            if target > 0:
                self.open_long(size=size)
            else:
                self.open_short(size=size)
