"""Second-order Butterworth Low-Lag Trendline (LLT) with ATR slope filter and Chandelier exit."""

import backtrader as bt

from aulab.sdk import BaseGoldStrategy, ParamSpec


class LltIndicator(bt.Indicator):
    """2nd-order Butterworth Low-Lag Trendline (LLT) filter."""

    lines = ("llt",)
    params = (("period", 35),)

    def __init__(self) -> None:
        self.addminperiod(3)
        self._alpha = 2.0 / (max(2, int(self.p.period)) + 1.0)
        self._llt_1: float | None = None
        self._llt_2: float | None = None

    def next(self) -> None:
        c0 = float(self.data.close[0])
        c1 = float(self.data.close[-1])
        c2 = float(self.data.close[-2])
        if self._llt_1 is None or self._llt_2 is None:
            self._llt_2 = c2
            self._llt_1 = c1

        a = self._alpha
        a2 = a * a
        val = (
            (a - 0.25 * a2) * c0
            + 0.5 * a2 * c1
            - (a - 0.75 * a2) * c2
            + 2.0 * (1.0 - a) * self._llt_1
            - ((1.0 - a) ** 2) * self._llt_2
        )
        self._llt_2 = self._llt_1
        self._llt_1 = val
        self.lines.llt[0] = val


class LltTrendStrategy(BaseGoldStrategy):
    strategy_id = "builtin_llt_trend"
    strategy_name = "LLT 低延迟滤波趋势 + ATR 吊灯"
    category = "趋势跟踪"
    description = (
        "二阶巴特沃斯低延迟趋势线（LLT），以更小滞后捕捉黄金拐点并抑制高频毛刺。"
        "用 ATR 归一化趋势斜率顺势开仓，配合闭市价 ATR 吊灯止损与防重入过滤。"
    )
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="period", label="LLT 等效周期", type="int", default=70, min=5, max=150, step=5),
        ParamSpec(name="slope_atr_mult", label="斜率触发阈值(ATR倍)", type="float", default=0.08, min=0.0, max=0.5, step=0.02),
        ParamSpec(name="atr_period", label="ATR 周期", type="int", default=14, min=2, max=100),
        ParamSpec(name="stop_mult", label="吊灯回撤 ATR 倍数", type="float", default=5.5, min=0.5, max=10.0, step=0.5),
        ParamSpec(name="reentry_bars", label="同向重入冷却根数", type="int", default=10, min=0, max=200),
        ParamSpec(name="lots", label="固定手数", type="int", default=1, min=1, max=50),
        ParamSpec(name="risk_pct", label="每 ATR 权益占比%(0=固定手数)", type="float", default=0.0, min=0.0, max=5.0, step=0.05),
    )

    def on_init(self) -> None:
        self.llt = LltIndicator(self.data, period=int(self.param("period")))
        self.atr = bt.ind.ATR(self.data, period=int(self.param("atr_period")))
        self._prev_llt: float | None = None

    def on_bar(self) -> None:
        if self.is_placeholder_bar():
            return
        cur_llt = float(self.llt[0])
        prev_llt = self._prev_llt
        self._prev_llt = cur_llt
        if prev_llt is None:
            return

        atr_val = float(self.atr[0])
        if atr_val <= 1e-12:
            return

        norm_slope = (cur_llt - prev_llt) / atr_val
        thr = float(self.param("slope_atr_mult"))
        direction = 1 if norm_slope > thr else (-1 if norm_slope < -thr else 0)

        risk_pct = float(self.param("risk_pct"))
        lots = (
            self.atr_unit_size(atr_val, risk_pct)
            if risk_pct > 0
            else int(self.param("lots"))
        )
        self.trade_chandelier_signal(
            direction,
            lots,
            atr_val * float(self.param("stop_mult")),
            int(self.param("reentry_bars")),
        )
