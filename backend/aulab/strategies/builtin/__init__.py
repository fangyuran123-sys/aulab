"""Seed built-in gold strategies shipped with AuLab."""

from aulab.sdk.strategy import BaseGoldStrategy
from aulab.strategies.builtin.bollinger_reversion import BollingerReversionStrategy
from aulab.strategies.builtin.dual_ma_atr import DualMaAtrStrategy
from aulab.strategies.builtin.intraday_breakout import IntradayBreakoutStrategy

BUILTIN_STRATEGIES: dict[str, type[BaseGoldStrategy]] = {
    s.strategy_id: s
    for s in (
        DualMaAtrStrategy,
        BollingerReversionStrategy,
        IntradayBreakoutStrategy,
    )
}

__all__ = [
    "BUILTIN_STRATEGIES",
    "DualMaAtrStrategy",
    "BollingerReversionStrategy",
    "IntradayBreakoutStrategy",
]
