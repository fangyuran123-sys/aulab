"""Range Filter 阶梯回踩趋势 — 专业重构版（去冗余双阶梯支撑回踩 + 宏观趋势过滤 + ATR 动态风险定仓 + 吊灯追踪）。

从经典波动率阶梯（Range Filter & BB-ATR Step）剥离出真正有效的「动态趋势支撑/阻力台阶」内核：
1. 剔除冗余的重复三线追高，仅保留核心 Range Filter (14, 4.25) 确立中周期趋势方向与主支撑台阶，
   辅以 BB(21, 1.0) + ATR(5) 快速阶梯线构成回踩缓冲带，并叠加 EMA(150) 宏观顺势过滤；
2. 不追高突破，等待趋势中价格回踩触碰动态阶梯支撑/阻力带（±0.5 ATR）且当根 K 线收阳/收阴企稳后右侧入场；
3. 采用 ATR 风险预算定仓（默认每 1 ATR 风险占权益 0.25%）统一跨年度波动率敞口；
4. 采用收盘确认式 ATR 吊灯追踪止盈（默认 4.5 ATR）与冷却突破重入机制，避免利润大幅回吐。
"""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class RangeFilterStepIndicator(bt.Indicator):
    """独立计算 BB-ATR 快速阶梯线 (s1)、Range Filter 主阶梯线 (s2/dir2) 与 Wilder ATR。"""

    lines = ("s1", "s2", "dir2", "atr")
    params = (
        ("bb_period", 21),
        ("bb_mult", 1.0),
        ("atr1_period", 5),
        ("atr1_mult", 1.0),
        ("rf_period", 14),
        ("rf_mult", 4.25),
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

        rf_per = max(2, int(self.p.rf_period))
        self._rf_a1 = 2.0 / (rf_per + 1.0)
        self._rf_a2 = 2.0 / (rf_per * 2.0)

        min_p = max(
            int(self.p.bb_period),
            int(self.p.atr1_period),
            int(self.p.atr_period),
            rf_per,
        )
        self.addminperiod(min_p + 2)

        self._initialized = False
        self._line1 = 0.0
        self._avrng2 = 0.0
        self._smrng2 = 0.0
        self._line2 = 0.0
        self._dir2 = 0

    def next(self) -> None:
        c = float(self.data.close[0])
        prev_c = float(self.data.close[-1])
        h = float(self.data.high[0])
        lo = float(self.data.low[0])

        bb_top = float(self.bb.lines.top[0])
        bb_mid = float(self.bb.lines.mid[0])
        bb_bot = float(self.bb.lines.bot[0])
        a1 = max(1e-9, float(self.atr1[0])) * float(self.p.atr1_mult)
        atr_val = float(self.atr_risk[0])
        abs_diff = abs(c - prev_c)

        if not self._initialized:
            self._line1 = (lo - a1) if c >= bb_mid else (h + a1)
            self._avrng2 = abs_diff
            self._smrng2 = abs_diff
            self._line2 = c
            self._dir2 = 0
            self._initialized = True
        else:
            prev1 = self._line1
            if c > bb_top:
                self._line1 = max(prev1, lo - a1)
            elif c < bb_bot:
                self._line1 = min(prev1, h + a1)

            self._avrng2 = self._rf_a1 * abs_diff + (1.0 - self._rf_a1) * self._avrng2
            self._smrng2 = self._rf_a2 * self._avrng2 + (1.0 - self._rf_a2) * self._smrng2
            rf_range = self._smrng2 * float(self.p.rf_mult)

            prev2 = self._line2
            if c > prev2:
                self._line2 = prev2 if (c - rf_range) < prev2 else (c - rf_range)
            else:
                self._line2 = prev2 if (c + rf_range) > prev2 else (c + rf_range)

            if self._line2 > prev2 + 1e-12:
                self._dir2 = 1
            elif self._line2 < prev2 - 1e-12:
                self._dir2 = -1

        self.lines.s1[0] = self._line1
        self.lines.s2[0] = self._line2
        self.lines.dir2[0] = float(self._dir2)
        self.lines.atr[0] = atr_val


class RangeFilterPullbackStrategy(BaseGoldStrategy):
    strategy_id = "builtin_range_filter_pullback"
    strategy_name = "Range Filter 阶梯回踩趋势"
    category = "趋势跟踪"
    description = (
        "专业重构版波动率阶梯趋势策略：以 Range Filter (14,4.25) + EMA(150) 锚定主趋势，"
        "摒弃滞后追高，等待价格回踩触碰动态阶梯支撑/阻力带（BB-ATR / Range Filter ± 0.5 ATR）"
        "并收阳/收阴企稳后右侧入场，配合 0.25%/ATR 动态风控定仓与 4.5 ATR 收盘吊灯追踪止盈。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="bb_period", label="快阶梯布林周期", type="int", default=21, min=5, max=60),
        ParamSpec(name="bb_mult", label="快阶梯布林倍数", type="float", default=1.0, min=0.5, max=3.0, step=0.25),
        ParamSpec(name="atr1_period", label="快阶梯ATR周期", type="int", default=5, min=2, max=30),
        ParamSpec(name="rf_period", label="RangeFilter周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="rf_mult", label="RangeFilter倍数", type="float", default=4.25, min=1.0, max=6.0, step=0.25),
        ParamSpec(name="macro_ema", label="宏观趋势EMA", type="int", default=150, min=50, max=400, step=10),
        ParamSpec(name="pullback_atr", label="回踩触带容差(ATR)", type="float", default=0.5, min=0.0, max=2.0, step=0.1),
        ParamSpec(name="atr_period", label="风控ATR周期", type="int", default=14, min=5, max=60),
        ParamSpec(name="trail_atr", label="吊灯追踪倍数(ATR)", type="float", default=4.5, min=1.5, max=10.0, step=0.25),
        ParamSpec(name="reentry_bars", label="止损冷却重入根数", type="int", default=16, min=0, max=60, step=2),
        ParamSpec(name="risk_pct", label="每ATR权益风险%(0=固定手数)", type="float", default=0.25, min=0.0, max=2.0, step=0.05),
        ParamSpec(name="lots", label="固定手数(risk_pct=0生效)", type="int", default=1, min=1, max=50),
    )

    def on_init(self) -> None:
        self.rf = RangeFilterStepIndicator(
            self.data,
            bb_period=int(self.param("bb_period")),
            bb_mult=float(self.param("bb_mult")),
            atr1_period=int(self.param("atr1_period")),
            rf_period=int(self.param("rf_period")),
            rf_mult=float(self.param("rf_mult")),
            atr_period=int(self.param("atr_period")),
        )
        self.macro = bt.ind.EMA(self.data.close, period=int(self.param("macro_ema")))

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return

        atr = float(self.rf.atr[0])
        if atr <= 0:
            return

        o = float(self.data.open[0])
        h = float(self.data.high[0])
        lo = float(self.data.low[0])
        c = float(self.data.close[0])

        s1 = float(self.rf.s1[0])
        s2 = float(self.rf.s2[0])
        d2 = int(round(float(self.rf.dir2[0])))
        macro_v = float(self.macro[0])
        tol = float(self.param("pullback_atr")) * atr

        direction = 0
        if d2 == 1 and c > macro_v and c > s2 and c > o and (lo <= s1 + tol or lo <= s2 + tol):
            direction = 1
        elif d2 == -1 and c < macro_v and c < s2 and c < o and (h >= s1 - tol or h >= s2 - tol):
            direction = -1

        risk_pct = float(self.param("risk_pct"))
        lots = self.atr_unit_size(atr, risk_pct) if risk_pct > 0 else int(self.param("lots"))
        self.trade_chandelier_signal(
            direction=direction,
            size=lots,
            stop_distance=atr * float(self.param("trail_atr")),
            reentry_bars=int(self.param("reentry_bars")),
        )
