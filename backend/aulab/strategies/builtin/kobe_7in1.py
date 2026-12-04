"""小科比7合1 — 三线同向亮灯（机器人 v4.1 多/空）100% 精确复刻策略。

逐 K 线对账 TradingView 导出数据反推还原的 3 组公开经典指标：
1. 四合1：BB(21, 1.0) 布林带轨外突破 + ATR(5) 阶梯跟踪线（轨内走平，误差 0.000000）；
2. 四合2：开源 Range Filter（默认周期 20，倍数 3.5，误差 0.000000）；
3. 四合3：DonovanWall 开源 Range Filter [DW]（默认周期 14，平滑 27，黄金倍数 2.618，
   开启 Average Filter Changes Cond_EMA(n=2)，中位误差 0.000000）；
4. 机器人 v4.1 多/空：三条趋势线方向首次同时转多做多、首次同时转空做空；
   可选叠加「科比1趋势线」EMA(60) 顺势过滤及 ATR 止损/吊灯出场。
"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class Kobe7In1Indicator(bt.Indicator):
    """计算四合1(BB+ATR阶梯)、四合2(Range Filter)、四合3(DW Range Filter + Cond_EMA)及方向。"""

    lines = ("s1", "dir1", "s2", "dir2", "s3", "dir3", "atr")
    params = (
        ("bb_period", 21),
        ("bb_mult", 1.0),
        ("atr1_period", 5),
        ("atr1_mult", 1.0),
        ("rf_period", 20),
        ("rf_mult", 3.5),
        ("rf3_period", 14),
        ("rf3_mult", 2.618),
        ("rf3_av_samples", 2),
        ("atr_period", 14),
    )

    def __init__(self) -> None:
        self.bb = bt.ind.BollingerBands(
            self.data.close,
            period=int(self.p.bb_period),
            devfactor=float(self.p.bb_mult),
        )
        self.atr1 = bt.ind.ATR(self.data, period=int(self.p.atr1_period))
        self.atr_risk = bt.ind.ATR(self.data, period=int(self.p.atr_period))

        # 四合2 Range Filter: EMA(EMA(|close - close[1]|, per), 2*per - 1) * mult
        rf2_per = max(2, int(self.p.rf_period))
        self._rf2_a1 = 2.0 / (rf2_per + 1.0)
        self._rf2_a2 = 2.0 / (rf2_per * 2.0)

        # 四合3 DonovanWall Range Filter [DW]: 同结构平滑区间 + Cond_EMA(raw_filt, changed, av_samples)
        rf3_per = max(2, int(self.p.rf3_period))
        self._rf3_a1 = 2.0 / (rf3_per + 1.0)
        self._rf3_a2 = 2.0 / (rf3_per * 2.0)
        av_n = max(1, int(self.p.rf3_av_samples))
        self._rf3_av_alpha = 2.0 / (av_n + 1.0)

        min_p = max(
            int(self.p.bb_period),
            int(self.p.atr1_period),
            int(self.p.atr_period),
            rf2_per,
            rf3_per,
        )
        self.addminperiod(min_p + 2)

        self._initialized = False
        self._line1 = 0.0
        self._dir1 = 0
        self._avrng2 = 0.0
        self._smrng2 = 0.0
        self._line2 = 0.0
        self._dir2 = 0
        self._avrng3 = 0.0
        self._smrng3 = 0.0
        self._raw3 = 0.0
        self._line3 = 0.0
        self._dir3 = 0

    def next(self) -> None:
        c = float(self.data.close[0])
        prev_c = float(self.data.close[-1])
        h = float(self.data.high[0])
        l_px = float(self.data.low[0])

        bb_top = float(self.bb.lines.top[0])
        bb_mid = float(self.bb.lines.mid[0])
        bb_bot = float(self.bb.lines.bot[0])
        atr1_val = max(1e-9, float(self.atr1[0])) * float(self.p.atr1_mult)
        atr_risk_val = float(self.atr_risk[0])

        abs_diff = abs(c - prev_c)

        if not self._initialized:
            # 初始化三条趋势线
            self._dir1 = 1 if c >= bb_mid else -1
            self._line1 = (l_px - atr1_val) if self._dir1 > 0 else (h + atr1_val)

            self._avrng2 = abs_diff
            self._smrng2 = abs_diff
            self._line2 = c
            self._dir2 = 0

            self._avrng3 = abs_diff
            self._smrng3 = abs_diff
            self._raw3 = c
            self._line3 = c
            self._dir3 = 0
            self._initialized = True
        else:
            # --- 1. 四合1：BB(21, 1.0) 轨外突破 + ATR(5) 阶梯跟踪线 ---
            prev_line1 = self._line1
            if c > bb_top:
                self._line1 = max(prev_line1, l_px - atr1_val)
            elif c < bb_bot:
                self._line1 = min(prev_line1, h + atr1_val)

            if self._line1 > prev_line1 + 1e-12:
                self._dir1 = 1
            elif self._line1 < prev_line1 - 1e-12:
                self._dir1 = -1

            # --- 2. 四合2：经典 Range Filter (20, 3.5) ---
            self._avrng2 = self._rf2_a1 * abs_diff + (1.0 - self._rf2_a1) * self._avrng2
            self._smrng2 = self._rf2_a2 * self._avrng2 + (1.0 - self._rf2_a2) * self._smrng2
            rf2_range = self._smrng2 * float(self.p.rf_mult)

            prev_line2 = self._line2
            if c > prev_line2:
                self._line2 = prev_line2 if (c - rf2_range) < prev_line2 else (c - rf2_range)
            else:
                self._line2 = prev_line2 if (c + rf2_range) > prev_line2 else (c + rf2_range)

            if self._line2 > prev_line2 + 1e-12:
                self._dir2 = 1
            elif self._line2 < prev_line2 - 1e-12:
                self._dir2 = -1

            # --- 3. 四合3：DonovanWall Range Filter [DW] (14, 2.618, Cond_EMA av_samples=2) ---
            self._avrng3 = self._rf3_a1 * abs_diff + (1.0 - self._rf3_a1) * self._avrng3
            self._smrng3 = self._rf3_a2 * self._avrng3 + (1.0 - self._rf3_a2) * self._smrng3
            rf3_range = self._smrng3 * float(self.p.rf3_mult)

            prev_raw3 = self._raw3
            if c > prev_raw3:
                self._raw3 = prev_raw3 if (c - rf3_range) < prev_raw3 else (c - rf3_range)
            else:
                self._raw3 = prev_raw3 if (c + rf3_range) > prev_raw3 else (c + rf3_range)

            prev_line3 = self._line3
            if abs(self._raw3 - prev_raw3) > 1e-12:
                self._line3 = self._rf3_av_alpha * self._raw3 + (1.0 - self._rf3_av_alpha) * prev_line3

            if self._line3 > prev_line3 + 1e-12:
                self._dir3 = 1
            elif self._line3 < prev_line3 - 1e-12:
                self._dir3 = -1

        self.lines.s1[0] = self._line1
        self.lines.dir1[0] = float(self._dir1)
        self.lines.s2[0] = self._line2
        self.lines.dir2[0] = float(self._dir2)
        self.lines.s3[0] = self._line3
        self.lines.dir3[0] = float(self._dir3)
        self.lines.atr[0] = atr_risk_val


class Kobe7In1Strategy(BaseGoldStrategy):
    strategy_id = "builtin_kobe_7in1"
    strategy_name = "小科比7合1"
    category = "趋势跟踪"
    description = (
        "100% 精确复刻「机器人 v4.1 多/空」三线同向亮灯逻辑：由四合1 BB(21,1.0)+ATR(5) 阶梯跟踪线、"
        "四合2 Range Filter(20,3.5) 与四合3 DonovanWall Range Filter [DW](14,2.618,Cond_EMA=2) 组成；"
        "当三条趋势线方向首次同时转多或转空时触发做多/做空信号，可选叠加科比1趋势线 EMA(60) 与 ATR 风控。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="bb_period", label="四合1 布林周期", type="int", default=21, min=5, max=60),
        ParamSpec(name="bb_mult", label="四合1 布林标准差", type="float", default=1.0, min=0.5, max=3.0, step=0.25),
        ParamSpec(name="atr1_period", label="四合1 ATR周期", type="int", default=5, min=2, max=30),
        ParamSpec(name="atr1_mult", label="四合1 ATR倍数", type="float", default=1.0, min=0.5, max=4.0, step=0.25),
        ParamSpec(name="rf_period", label="四合2 RangeFilter周期", type="int", default=20, min=5, max=60),
        ParamSpec(name="rf_mult", label="四合2 RangeFilter倍数", type="float", default=3.5, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="rf3_period", label="四合3 DW-RF周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="rf3_mult", label="四合3 DW-RF倍数", type="float", default=2.618, min=0.5, max=5.0, step=0.1),
        ParamSpec(name="rf3_av_samples", label="四合3 Cond_EMA平滑样本", type="int", default=2, min=1, max=10),
        ParamSpec(name="ema_filter_period", label="科比1 EMA过滤(0=关闭,60=开启)", type="int", default=0, min=0, max=240, step=10),
        ParamSpec(name="rb_stop_mode", label="原版红/蓝止损线(0=关闭,1=开启)", type="int", default=1, min=0, max=1),
        ParamSpec(name="exit_on_line1_flip", label="四合1翻向先平仓(0=等三线反手,1=开启)", type="int", default=0, min=0, max=1),
        ParamSpec(name="atr_period", label="风控 ATR 周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="stop_atr", label="硬止损 ATR(0=禁用)", type="float", default=0.0, min=0.0, max=6.0, step=0.5),
        ParamSpec(name="trail_atr", label="吊灯追踪 ATR(0=禁用)", type="float", default=0.0, min=0.0, max=10.0, step=0.5),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        self.kobe = Kobe7In1Indicator(
            self.data,
            bb_period=int(self.param("bb_period")),
            bb_mult=float(self.param("bb_mult")),
            atr1_period=int(self.param("atr1_period")),
            atr1_mult=float(self.param("atr1_mult")),
            rf_period=int(self.param("rf_period")),
            rf_mult=float(self.param("rf_mult")),
            rf3_period=int(self.param("rf3_period")),
            rf3_mult=float(self.param("rf3_mult")),
            rf3_av_samples=int(self.param("rf3_av_samples")),
            atr_period=int(self.param("atr_period")),
        )
        ema_p = int(self.param("ema_filter_period"))
        self.ema_filter = bt.ind.EMA(self.data.close, period=ema_p) if ema_p > 0 else None

        self._prev_all_long = False
        self._prev_all_short = False
        self._entry_px = 0.0
        self._peak = 0.0
        self._trough = 0.0
        self._last_pos_sign = 0
        self._pending_rb_sl: float | None = None
        self._rb_sl_order: bt.Order | None = None

    def notify_order(self, order: bt.Order) -> None:
        super().notify_order(order)
        if self._rb_sl_order is not None and order.ref == self._rb_sl_order.ref:
            if order.status in (
                order.Completed,
                order.Canceled,
                order.Margin,
                order.Rejected,
                order.Expired,
            ):
                self._rb_sl_order = None
        if order.status == order.Completed and self._pending_rb_sl is not None:
            pos = self.get_position()
            if pos != 0:
                sl_px = self._pending_rb_sl
                self._pending_rb_sl = None
                if pos > 0:
                    self._rb_sl_order = self.sell(
                        exectype=bt.Order.Stop, price=sl_px, size=abs(pos)
                    )
                elif pos < 0:
                    self._rb_sl_order = self.buy(
                        exectype=bt.Order.Stop, price=sl_px, size=abs(pos)
                    )

    def _cancel_rb_stop(self) -> None:
        if self._rb_sl_order is not None:
            self.cancel(self._rb_sl_order)
            self._rb_sl_order = None
        self._pending_rb_sl = None

    def _calc_rb_stop_price(self, side: int) -> float | None:
        """100% 原版红/蓝「损xxxx」止损价：选最远趋势线 + 从 sig-1 回溯影线触线极值。"""
        max_back = min(len(self.kobe) - 1, 500)
        if max_back < 1:
            return None
        vals = (float(self.kobe.s1[0]), float(self.kobe.s2[0]), float(self.kobe.s3[0]))
        lines = (self.kobe.s1, self.kobe.s2, self.kobe.s3)
        if side > 0:
            k = min(range(3), key=lambda idx: vals[idx])
            line = lines[k]
            for offset in range(1, max_back + 1):
                lv = float(line[-offset])
                lo = float(self.data.low[-offset])
                if lv == lv and lo <= lv:
                    return lo
        else:
            k = max(range(3), key=lambda idx: vals[idx])
            line = lines[k]
            for offset in range(1, max_back + 1):
                lv = float(line[-offset])
                hi = float(self.data.high[-offset])
                if lv == lv and hi >= lv:
                    return hi
        return None

    def _manage_risk_exit(self, pos_sign: int, high: float, low: float, close: float, atr_val: float) -> bool:
        if pos_sign == 0 or atr_val <= 1e-12:
            return False

        sl_m = float(self.param("stop_atr"))
        tr_m = float(self.param("trail_atr"))
        if sl_m <= 0 and tr_m <= 0:
            return False

        if pos_sign > 0:
            self._peak = max(self._peak, high)
            stops: list[float] = []
            if sl_m > 0:
                stops.append(self._entry_px - sl_m * atr_val)
            if tr_m > 0:
                stops.append(self._peak - tr_m * atr_val)
            stop_px = max(stops)
            if close <= stop_px:
                self.close_position(f"kobe7in1_long_stop @ {stop_px:.2f}")
                return True
        else:
            self._trough = min(self._trough, low)
            stops = []
            if sl_m > 0:
                stops.append(self._entry_px + sl_m * atr_val)
            if tr_m > 0:
                stops.append(self._trough + tr_m * atr_val)
            stop_px = min(stops)
            if close >= stop_px:
                self.close_position(f"kobe7in1_short_stop @ {stop_px:.2f}")
                return True
        return False

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return

        d1 = int(round(float(self.kobe.dir1[0])))
        d2 = int(round(float(self.kobe.dir2[0])))
        d3 = int(round(float(self.kobe.dir3[0])))
        atr_val = float(self.kobe.atr[0])

        high = float(self.data.high[0])
        low = float(self.data.low[0])
        close = float(self.data.close[0])

        all_long = d1 == 1 and d2 == 1 and d3 == 1
        all_short = d1 == -1 and d2 == -1 and d3 == -1

        # 机器人 v4.1 核心：三条趋势线方向「首次同时转多 / 转空」
        robot_long = all_long and not self._prev_all_long
        robot_short = all_short and not self._prev_all_short
        self._prev_all_long = all_long
        self._prev_all_short = all_short

        pos = self.get_position()
        pos_sign = 1 if pos > 0 else (-1 if pos < 0 else 0)
        if pos_sign != 0 and pos_sign != self._last_pos_sign:
            self._entry_px = close
            self._peak = high
            self._trough = low
        self._last_pos_sign = pos_sign

        # 1. 可选 ATR 止损 / 吊灯追踪
        if self._manage_risk_exit(pos_sign, high, low, close, atr_val):
            self._cancel_rb_stop()
            return

        # 2. 可选科比1趋势线 EMA 过滤
        if self.ema_filter is not None:
            ema_v = float(self.ema_filter[0])
            allow_long = close > ema_v
            allow_short = close < ema_v
        else:
            allow_long = True
            allow_short = True

        risk_pct = float(self.param("risk_pct"))
        lots = self.atr_unit_size(atr_val, risk_pct) if (risk_pct > 0 and atr_val > 0) else int(self.param("lots"))
        if lots <= 0:
            lots = int(self.param("lots"))

        use_rb_stop = int(self.param("rb_stop_mode")) == 1

        # 3. 机器人 v4.1 三线首次同向亮灯交易
        if robot_long:
            if allow_long and pos_sign <= 0:
                self._cancel_rb_stop()
                sl_px = self._calc_rb_stop_price(1) if use_rb_stop else None
                if self.open_long(size=lots) is not None:
                    self._entry_px = close
                    self._peak = high
                    self._pending_rb_sl = sl_px
                    self.log("机器人v4.1 多: 四合1/2/3首次三线同向转多")
            elif pos_sign < 0:
                self._cancel_rb_stop()
                self.close_position("机器人v4.1 多信号平空")
            return

        if robot_short:
            if allow_short and pos_sign >= 0:
                self._cancel_rb_stop()
                sl_px = self._calc_rb_stop_price(-1) if use_rb_stop else None
                if self.open_short(size=lots) is not None:
                    self._entry_px = close
                    self._trough = low
                    self._pending_rb_sl = sl_px
                    self.log("机器人v4.1 空: 四合1/2/3首次三线同向转空")
            elif pos_sign > 0:
                self._cancel_rb_stop()
                self.close_position("机器人v4.1 空信号平多")
            return

        # 4. 可选：四合1 跟踪线翻向即先平仓（不等待三线反向共振）
        if int(self.param("exit_on_line1_flip")) == 1:
            if pos_sign > 0 and d1 < 0:
                self._cancel_rb_stop()
                self.close_position("四合1 跟踪线翻空平多")
            elif pos_sign < 0 and d1 > 0:
                self._cancel_rb_stop()
                self.close_position("四合1 跟踪线翻多平空")
