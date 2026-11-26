"""Core domain schemas and gold Instrument presets."""

from datetime import datetime, time
from typing import Any, Literal

from pydantic import BaseModel, Field

InstrumentCode = Literal["AU", "GC", "XAU"]
AssetType = Literal["futures", "spot"]
RollAdjustMethod = Literal["backward_additive", "ratio", "raw"]
CommissionMode = Literal["per_lot", "ratio"]
MarginMode = Literal["rate", "fixed_per_lot"]
SlippageMode = Literal["price_tick", "bps"]
ParamType = Literal["int", "float", "bool", "str", "enum"]
RunStatus = Literal["pending", "running", "succeeded", "failed", "cancelled"]
StrategySource = Literal["builtin", "web"]


class SessionWindow(BaseModel):
    """Intraday open/close window in instrument local timezone."""

    start: time
    end: time
    overnight: bool = False


class TradingSessionSpec(BaseModel):
    """Trading day boundary and session windows for an Instrument."""

    timezone: str
    day_roll_time: time  # Times >= day_roll_time belong to the next trading day
    windows: list[SessionWindow]
    skip_weekends: bool = True


class TradingCostModel(BaseModel):
    """Margin, contract multiplier, commission, and slippage rules."""

    initial_capital: float = Field(gt=0)
    margin_mode: MarginMode = "rate"
    margin_rate: float = Field(gt=0, le=1.0)
    fixed_margin: float = Field(default=0.0, ge=0.0)
    contract_size: float = Field(gt=0)
    commission_mode: CommissionMode
    commission_value: float = Field(ge=0)
    slippage_mode: SlippageMode
    slippage_value: float = Field(ge=0)


class InstrumentSpec(BaseModel):
    """Canonical specification for AU, GC, or XAU."""

    code: InstrumentCode
    name: str
    asset_type: AssetType
    currency: Literal["CNY", "USD"]
    price_unit: str
    price_tick: float
    default_cost: TradingCostModel
    session: TradingSessionSpec


INSTRUMENT_PRESETS: dict[InstrumentCode, InstrumentSpec] = {
    "AU": InstrumentSpec(
        code="AU",
        name="沪金期货 (SHFE AU)",
        asset_type="futures",
        currency="CNY",
        price_unit="CNY/g",
        price_tick=0.02,
        default_cost=TradingCostModel(
            initial_capital=1_000_000.0,
            margin_rate=0.12,
            contract_size=1000.0,
            commission_mode="per_lot",
            commission_value=10.0,
            slippage_mode="price_tick",
            slippage_value=1.0,
        ),
        session=TradingSessionSpec(
            timezone="Asia/Shanghai",
            day_roll_time=time(21, 0),
            windows=[
                SessionWindow(start=time(21, 0), end=time(2, 30), overnight=True),
                SessionWindow(start=time(9, 0), end=time(10, 15)),
                SessionWindow(start=time(10, 30), end=time(11, 30)),
                SessionWindow(start=time(13, 30), end=time(15, 0)),
            ],
        ),
    ),
    "GC": InstrumentSpec(
        code="GC",
        name="COMEX 黄金期货 (GC)",
        asset_type="futures",
        currency="USD",
        price_unit="USD/oz",
        price_tick=0.10,
        default_cost=TradingCostModel(
            initial_capital=100_000.0,
            margin_rate=0.10,
            contract_size=100.0,
            commission_mode="per_lot",
            commission_value=2.5,
            slippage_mode="price_tick",
            slippage_value=1.0,
        ),
        session=TradingSessionSpec(
            timezone="America/Chicago",
            day_roll_time=time(17, 0),
            windows=[
                SessionWindow(start=time(17, 0), end=time(16, 0), overnight=True),
            ],
        ),
    ),
    "XAU": InstrumentSpec(
        code="XAU",
        name="现货黄金 (XAU/USD)",
        asset_type="spot",
        currency="USD",
        price_unit="USD/oz",
        price_tick=0.01,
        default_cost=TradingCostModel(
            initial_capital=100_000.0,
            margin_rate=0.05,
            contract_size=1.0,
            commission_mode="ratio",
            commission_value=0.0001,
            slippage_mode="bps",
            slippage_value=1.0,
        ),
        session=TradingSessionSpec(
            timezone="America/New_York",
            day_roll_time=time(17, 0),
            windows=[
                SessionWindow(start=time(17, 0), end=time(17, 0), overnight=True),
            ],
        ),
    ),
}


class ParamSpec(BaseModel):
    """Typed parameter definition shared by UI form rendering and future AI generation."""

    name: str
    label: str
    type: ParamType
    default: int | float | bool | str
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: list[str] | None = None
    description: str = ""


class StrategySummary(BaseModel):
    """Metadata and source descriptor for both builtin and web-edited strategies."""

    id: str
    name: str
    category: str = "自定义"
    description: str
    source_type: StrategySource
    readonly: bool
    supported_instruments: list[InstrumentCode] = ["AU", "GC", "XAU"]
    default_timeframe: str = "15m"
    params: list[ParamSpec] = Field(default_factory=list)
    code: str
    updated_at: datetime | None = None


class DataSourceMapping(BaseModel):
    """Read-only mapping onto an existing PostgreSQL market bars table."""

    id: str | None = None
    name: str
    instrument: InstrumentCode
    dsn: str | None = None  # Falls back to settings.market_pg_dsn when omitted
    schema_name: str = "public"
    table_name: str
    symbol_pattern: str = "%"  # SQL LIKE pattern on symbol_col, e.g. 'au%.SHFE'
    source_timeframe: str = "1m"
    source_timezone: str = "Asia/Shanghai"
    ts_col: str = "data_timestamp"
    symbol_col: str = "vt_symbol"
    open_col: str = "open_price"
    high_col: str = "high_price"
    low_col: str = "low_price"
    close_col: str = "close_price"
    volume_col: str = "volume"
    oi_col: str | None = None


class Bar(BaseModel):
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    contract: str | None = None


class ExecutionRecord(BaseModel):
    """Single fill recorded during simulated matching."""

    timestamp: datetime
    side: Literal["BUY", "SELL"]
    price: float
    size: float
    commission: float
    slippage_cost: float = 0.0
    value: float = 0.0
    contract: str | None = None


class TradeRecord(BaseModel):
    """Closed round-trip position from entry to flat."""

    entry_time: datetime
    exit_time: datetime
    direction: Literal["LONG", "SHORT"]
    size: float
    entry_price: float
    exit_price: float
    gross_pnl: float
    net_pnl: float
    commission: float
    bars_held: int


class RolloverEvent(BaseModel):
    trading_day: str
    from_contract: str | None
    to_contract: str
    price_offset: float
    ratio_factor: float = 1.0


class EquityPoint(BaseModel):
    timestamp: datetime
    equity: float
    cash: float
    drawdown_pct: float


class PerformanceMetrics(BaseModel):
    currency: Literal["CNY", "USD"]
    initial_capital: float
    final_equity: float
    total_return_pct: float
    annualized_return_pct: float
    max_drawdown_abs: float
    max_drawdown_pct: float
    max_drawdown_duration_bars: int
    sharpe_ratio: float | None = None
    sortino_ratio: float | None = None
    calmar_ratio: float | None = None
    total_trades: int
    win_rate_pct: float
    profit_factor: float | None = None
    avg_bars_held: float
    total_commission: float
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0


class BacktestRequest(BaseModel):
    """Submission payload to launch an isolated Backtest Run."""

    strategy_id: str
    instrument: InstrumentCode
    datasource_id: str
    contract_mode: Literal["continuous", "single"] = "continuous"
    contract: str | None = None
    roll_adjust: RollAdjustMethod = "backward_additive"
    timeframe: Literal["1m", "5m", "15m", "1h", "1d"] = "15m"
    start_time: datetime
    end_time: datetime
    params: dict[str, Any] = Field(default_factory=dict)
    cost_override: TradingCostModel | None = None
    close_on_end: bool = False


class BacktestResult(BaseModel):
    """Complete Backtest Run report payload."""

    metrics: PerformanceMetrics
    equity_curve: list[EquityPoint]
    executions: list[ExecutionRecord]
    trades: list[TradeRecord]
    rollovers: list[RolloverEvent] = Field(default_factory=list)
    bars_count: int = 0


SweepMethod = Literal["grid", "random"]
SweepObjective = Literal[
    "sharpe_ratio",
    "calmar_ratio",
    "realized_pnl",
    "total_return_pct",
    "profit_factor",
]


class ParamAxisSpec(BaseModel):
    """Configuration for one strategy parameter axis in a Parameter Sweep."""

    name: str
    mode: Literal["fixed", "range", "values"] = "fixed"
    value: int | float | bool | str | None = None
    start: float | None = None
    stop: float | None = None
    step: float | None = None
    values: list[int | float | bool | str] | None = None


class SweepRequest(BaseModel):
    """Submission payload to launch a Parameter Sweep with optional IS/OOS validation."""

    strategy_id: str
    instrument: InstrumentCode
    datasource_id: str
    contract_mode: Literal["continuous", "single"] = "continuous"
    contract: str | None = None
    roll_adjust: RollAdjustMethod = "backward_additive"
    timeframe: Literal["1m", "5m", "15m", "1h", "1d"] = "1h"
    start_time: datetime
    end_time: datetime
    axes: list[ParamAxisSpec] = Field(default_factory=list)
    method: SweepMethod = "grid"
    max_trials: int = Field(default=150, ge=1, le=500)
    objective: SweepObjective = "sharpe_ratio"
    min_trades: int = Field(default=10, ge=0)
    oos_ratio: float = Field(default=0.3, ge=0.0, le=0.5)
    top_oos_count: int = Field(default=5, ge=1, le=20)
    cost_override: TradingCostModel | None = None
    close_on_end: bool = True


class SweepTrialResult(BaseModel):
    """Evaluation summary for a single parameter combination."""

    trial_index: int
    params: dict[str, Any]
    is_metrics: PerformanceMetrics
    oos_metrics: PerformanceMetrics | None = None
    passed_min_trades: bool
    score: float


class SweepResult(BaseModel):
    """Aggregated Parameter Sweep output."""

    total_bars: int
    is_bars: int
    oos_bars: int
    split_time: datetime | None = None
    trials: list[SweepTrialResult]
