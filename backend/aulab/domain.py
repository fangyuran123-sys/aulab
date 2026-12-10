"""Core domain schemas and gold Instrument presets."""

from datetime import datetime, time
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationInfo, field_validator

InstrumentCode = Literal["AU", "GC", "XAU"]
CurrencyCode = Literal["CNY", "USD"]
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
    fixed_margin: float = Field(default=0.0, ge=0.0, validate_default=True)
    contract_size: float = Field(gt=0)
    commission_mode: CommissionMode
    commission_value: float = Field(ge=0)
    slippage_mode: SlippageMode
    slippage_value: float = Field(ge=0)

    @field_validator("fixed_margin")
    @classmethod
    def validate_fixed_margin(cls, value: float, info: ValidationInfo) -> float:
        stored_cost = (info.context or {}).get("stored_cost", False)
        if info.data.get("margin_mode") == "fixed_per_lot" and value <= 0 and not stored_cost:
            raise ValueError("fixed_margin must be greater than zero in fixed_per_lot mode")
        return value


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
    warmup_bars: int = Field(default=0, ge=0, le=1000)


class MultiStartRunPoint(BaseModel):
    """Backtest outcome evaluated from one distinct starting timestamp."""

    start_time: datetime
    end_time: datetime
    bars_count: int
    total_return_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float | None = None
    profit_factor: float | None = None
    total_trades: int
    win_rate_pct: float
    realized_pnl: float = 0.0


class MultiStartReport(BaseModel):
    """Aggregated distribution across multiple starting points for robustness check."""

    start_count: int
    warmup_bars: int
    positive_count: int
    positive_rate_pct: float
    mean_return_pct: float
    median_return_pct: float
    min_return_pct: float
    max_return_pct: float
    std_return_pct: float
    worst_drawdown_pct: float
    mean_sharpe: float | None = None
    runs: list[MultiStartRunPoint] = Field(default_factory=list)


class MultiStartRequest(BaseModel):
    """Parameters for running Multi-Start robustness analysis on a saved backtest."""

    start_count: int = Field(default=6, ge=2, le=20)
    warmup_bars: int = Field(default=250, ge=0, le=1000)
    close_on_end: bool = True


class BacktestResult(BaseModel):
    """Complete Backtest Run report payload."""

    metrics: PerformanceMetrics
    equity_curve: list[EquityPoint]
    executions: list[ExecutionRecord]
    trades: list[TradeRecord]
    rollovers: list[RolloverEvent] = Field(default_factory=list)
    bars_count: int = 0
    multi_start: MultiStartReport | None = None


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
    multi_start_count: int = Field(default=0, ge=0, le=20)
    warmup_bars: int = Field(default=250, ge=0, le=1000)
    walk_forward_folds: int = Field(default=0, ge=0, le=6)
    cost_override: TradingCostModel | None = None
    close_on_end: bool = True


class WalkForwardFoldResult(BaseModel):
    """Out-of-sample result for one Walk-Forward fold."""

    fold_index: int
    is_start: datetime
    is_end: datetime
    oos_start: datetime
    oos_end: datetime
    is_bars: int
    oos_bars: int
    selected_params: dict[str, Any]
    is_metrics: PerformanceMetrics
    oos_metrics: PerformanceMetrics


class WalkForwardSummary(BaseModel):
    """Aggregated Walk-Forward robustness summary across rolling folds."""

    fold_count: int
    positive_folds: int
    avg_oos_return_pct: float
    compounded_oos_return_pct: float
    worst_fold_drawdown_pct: float
    folds: list[WalkForwardFoldResult] = Field(default_factory=list)


class SweepTrialResult(BaseModel):
    """Evaluation summary for a single parameter combination."""

    trial_index: int
    params: dict[str, Any]
    is_metrics: PerformanceMetrics
    oos_metrics: PerformanceMetrics | None = None
    multi_start: MultiStartReport | None = None
    passed_min_trades: bool
    score: float


class SweepResult(BaseModel):
    """Aggregated Parameter Sweep output."""

    total_bars: int
    is_bars: int
    oos_bars: int
    split_time: datetime | None = None
    trials: list[SweepTrialResult]
    walk_forward: WalkForwardSummary | None = None


class LiveChartRequest(BaseModel):
    """Request payload for real-time chart bars, strategy overlays, and manual trade signals."""

    datasource_id: str = "xau-market-1m"
    instrument: InstrumentCode = "XAU"
    contract: str | None = "XAUUSD.OTC"
    timeframe: Literal["1m", "5m", "15m", "30m", "1h"] = "15m"
    strategy_id: str = "builtin_intraday_breakout_atr"
    params: dict[str, Any] = Field(default_factory=dict)
    lookback_days: int = Field(default=14, ge=2, le=60)
    manual_lots: float = Field(default=0.04, gt=0.0, le=50.0)
    lot_oz: float = Field(default=100.0, gt=0.0, le=1000.0)
    trade_start_time: datetime | None = None


class LiveOverlayPoint(BaseModel):
    """One timestamped point on a TradingView line overlay."""

    time: int
    value: float


class LiveOverlaySeries(BaseModel):
    """Named strategy indicator line rendered over the candlestick chart."""

    name: str
    color: str
    line_style: Literal["solid", "dashed"] = "solid"
    points: list[LiveOverlayPoint] = Field(default_factory=list)


class LiveSignalEvent(BaseModel):
    """Strategy signal captured on a closed bar (without 1-bar fill lag)."""

    id: str
    timestamp: datetime
    bar_time: int
    action: Literal["BUY", "SELL", "CLOSE"]
    price: float
    sl_price: float | None = None
    order_type: str = ""
    entry_low: float | None = None
    entry_high: float | None = None
    valid_until: datetime | None = None
    reason: str = ""
    is_latest_bar: bool = False


class LiveChartResponse(BaseModel):
    """Live chart snapshot with overlays, bar countdown, signal feed, and manual risk sizing."""

    instrument: InstrumentCode
    contract: str
    timeframe: str
    strategy_id: str
    strategy_name: str
    server_time: datetime
    latest_bar_time: datetime
    bar_close_time: datetime
    is_forming_bar: bool
    last_price: float
    atr_value: float
    suggested_sl_distance: float
    manual_lots: float
    lot_oz: float
    estimated_risk_usd: float
    suggested_long_sl: float
    suggested_short_sl: float
    position_state: Literal["FLAT", "LONG", "SHORT"]
    latest_signal: LiveSignalEvent | None = None
    forming_hint: str | None = None
    hint_details: list[str] = Field(default_factory=list)
    bars: list[dict[str, float | int]] = Field(default_factory=list)
    overlays: list[LiveOverlaySeries] = Field(default_factory=list)
    signals: list[LiveSignalEvent] = Field(default_factory=list)


class TelegramWatchTarget(BaseModel):
    """One strategy + timeframe combination monitored for Telegram signal alerts."""

    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    name: str = ""
    enabled: bool = True
    strategy_id: str
    datasource_id: str = "xau-market-1m"
    contract: str = "XAUUSD.OTC"
    timeframe: Literal["1m", "5m", "15m", "30m", "1h"] = "15m"
    chat_id: str = ""
    manual_lots: float = Field(default=0.04, gt=0.0, le=50.0)
    lot_oz: float = Field(default=100.0, gt=0.0, le=1000.0)
    trade_start_time: datetime | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class TelegramConfigUpdate(BaseModel):
    """UI payload to save Telegram alert credentials and watched strategies."""

    enabled: bool = False
    bot_token: str | None = None
    clear_bot_token: bool = False
    chat_id: str = ""
    datasource_id: str = "xau-market-1m"
    contract: str = "XAUUSD.OTC"
    manual_lots: float = Field(default=0.04, gt=0.0, le=50.0)
    lot_oz: float = Field(default=100.0, gt=0.0, le=1000.0)
    poll_interval_sec: int = Field(default=20, ge=10, le=300)
    watches: list[TelegramWatchTarget] = Field(default_factory=list)
    macro_alerts_enabled: bool = True
    macro_chat_id: str = ""
    macro_yellow_enabled: bool = True
    macro_red_enabled: bool = True


class TelegramConfigView(BaseModel):
    """Safe API representation of Telegram alert configuration (masking bot token)."""

    enabled: bool
    has_bot_token: bool
    bot_token_masked: str
    chat_id: str
    datasource_id: str
    contract: str
    manual_lots: float
    lot_oz: float
    poll_interval_sec: int
    watches: list[TelegramWatchTarget]
    macro_alerts_enabled: bool = True
    macro_chat_id: str = ""
    macro_yellow_enabled: bool = True
    macro_red_enabled: bool = True
    last_checked_at: datetime | None = None
    last_sent_at: datetime | None = None
    last_error: str | None = None


class TelegramTestRequest(BaseModel):
    """Optional overrides when sending a test message before saving."""

    bot_token: str | None = None
    chat_id: str | None = None
    label: str | None = None
    macro_test: bool = False


class LeaderboardEntry(BaseModel):
    """Unified ranked strategy+parameter entry from Arena, Backtest, or Sweep runs."""

    entry_id: str
    source_type: Literal["arena", "backtest", "sweep"]
    label: str
    run_id: str | None = None
    sweep_id: str | None = None
    strategy_id: str
    strategy_name: str
    instrument: InstrumentCode
    datasource_id: str
    contract_mode: Literal["continuous", "single"] = "single"
    contract: str | None = None
    roll_adjust: RollAdjustMethod = "backward_additive"
    timeframe: str
    start_time: datetime
    end_time: datetime
    params: dict[str, Any] = Field(default_factory=dict)
    cost: TradingCostModel
    metrics: PerformanceMetrics
    multi_start: MultiStartReport | None = None
    created_at: datetime | None = None


class ArenaRequest(BaseModel):
    """Request payload to benchmark all built-in + custom strategies on identical data & cost."""

    instrument: InstrumentCode = "XAU"
    datasource_id: str = "xau-market-1m"
    contract_mode: Literal["continuous", "single"] = "single"
    contract: str | None = "XAUUSD.OTC"
    roll_adjust: RollAdjustMethod = "backward_additive"
    timeframe_mode: Literal["auto", "5m", "15m", "1h", "1d"] = "auto"
    start_time: datetime
    end_time: datetime
    multi_start_count: int = Field(default=6, ge=0, le=16)
    warmup_bars: int = Field(default=250, ge=0, le=1000)
    close_on_end: bool = True
    cost_override: TradingCostModel | None = None


class ArenaRunDetail(BaseModel):
    """Status and ranked entries of a multi-strategy Arena benchmark run."""

    id: str
    status: RunStatus
    instrument: InstrumentCode
    datasource_id: str
    config: ArenaRequest
    progress_done: int = 0
    progress_total: int = 0
    entries: list[LeaderboardEntry] = Field(default_factory=list)
    error_message: str | None = None
    created_at: datetime | None = None
    finished_at: datetime | None = None


PortfolioAllocationMode = Literal["fixed_weights", "wf_erc", "wf_erc_deadband"]


class PortfolioSavedLegSpec(BaseModel):
    """Reference to a completed Backtest Run included in a portfolio analysis."""

    run_id: str
    weight: float = Field(default=1.0, gt=0.0, le=100.0)
    label: str | None = None


class PortfolioAnalyzeRequest(BaseModel):
    """Analyze correlation and combined equity curve from saved Backtest Runs."""

    items: list[PortfolioSavedLegSpec] = Field(min_length=2, max_length=24)
    base_capital: float = Field(default=10000.0, gt=0.0, le=1e9)
    allocation_mode: PortfolioAllocationMode = "fixed_weights"
    erc_lookback_days: int = Field(default=252, ge=30, le=504)
    deadband_pct: float = Field(default=3.0, ge=0.0, le=20.0)
    rebalance_turnover_bps: float = Field(default=5.0, ge=0.0, le=50.0)


class PortfolioSimulateLegSpec(BaseModel):
    """One strategy leg specification for a parallel portfolio simulation."""

    strategy_id: str
    timeframe: Literal["1m", "5m", "15m", "1h", "1d"] = "1h"
    params: dict[str, Any] = Field(default_factory=dict)
    weight: float = Field(default=1.0, gt=0.0, le=100.0)
    label: str | None = None


class PortfolioSimulateRequest(BaseModel):
    """Run multiple strategies on shared market data and combine their equity curves."""

    instrument: InstrumentCode = "XAU"
    datasource_id: str = "xau-market-1m"
    contract_mode: Literal["continuous", "single"] = "single"
    contract: str | None = "XAUUSD.OTC"
    roll_adjust: RollAdjustMethod = "backward_additive"
    start_time: datetime
    end_time: datetime
    warmup_bars: int = Field(default=250, ge=0, le=1000)
    close_on_end: bool = True
    cost_override: TradingCostModel | None = None
    base_capital: float = Field(default=10000.0, gt=0.0, le=1e9)
    allocation_mode: PortfolioAllocationMode = "fixed_weights"
    erc_lookback_days: int = Field(default=252, ge=30, le=504)
    deadband_pct: float = Field(default=3.0, ge=0.0, le=20.0)
    rebalance_turnover_bps: float = Field(default=5.0, ge=0.0, le=50.0)
    legs: list[PortfolioSimulateLegSpec] = Field(min_length=2, max_length=24)


class PortfolioLegSummary(BaseModel):
    """Per-leg aligned performance summary over the shared overlap window."""

    label: str
    strategy_id: str
    strategy_name: str
    timeframe: str
    weight: float
    normalized_weight: float
    total_return_pct: float
    annualized_return_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float | None = None
    calmar_ratio: float | None = None
    volatility_pct: float | None = None
    total_trades: int = 0


class PortfolioCurvePoint(BaseModel):
    """Timestamped point on the combined portfolio equity & return comparison curve."""

    timestamp: datetime
    portfolio_equity: float
    portfolio_return_pct: float
    portfolio_drawdown_pct: float
    leg_returns_pct: dict[str, float] = Field(default_factory=dict)


class PortfolioSummaryMetrics(BaseModel):
    """Combined portfolio metrics and diversification effect vs single legs."""

    currency: CurrencyCode
    base_capital: float
    final_equity: float
    total_return_pct: float
    annualized_return_pct: float
    max_drawdown_abs: float
    max_drawdown_pct: float
    sharpe_ratio: float | None = None
    sortino_ratio: float | None = None
    calmar_ratio: float | None = None
    volatility_pct: float | None = None
    weighted_avg_drawdown_pct: float
    drawdown_reduction_pct: float
    avg_pairwise_correlation: float | None = None
    overlap_start: datetime
    overlap_end: datetime
    sample_bars: int
    correlation_days: int
    allocation_mode: PortfolioAllocationMode = "fixed_weights"
    annualized_turnover_pct: float | None = None
    rebalance_count: int = 0
    effective_n: float | None = None


class PortfolioAnalysisResponse(BaseModel):
    """Complete portfolio equity overlay and daily return correlation analysis."""

    metrics: PortfolioSummaryMetrics
    legs: list[PortfolioLegSummary]
    correlation_labels: list[str]
    correlation_matrix: list[list[float]]
    curve: list[PortfolioCurvePoint]


class SignalAiReviewResponse(BaseModel):
    """Structured StartLux-Decision review for a live chart signal or market state."""

    model: str
    latency_ms: float = 0.0
    regime_choice: str | None = None
    regime_confidence: float | None = None
    execute_prob: float | None = None
    quality_score: float | None = None
    quality_probs: dict[str, float] = Field(default_factory=dict)
    summary: str


class SweepTrialAiAudit(BaseModel):
    """StartLux-Decision overfitting and robustness evaluation for one sweep trial."""

    trial_index: int
    overfit_prob: float
    robust_score: float
    verdict_choice: str | None = None
    verdict_confidence: float | None = None


class SweepAiAuditRequest(BaseModel):
    """Request payload to audit top sweep trials with StartLux-Decision."""

    top_n: int = Field(default=6, ge=1, le=12)


class SweepAiAuditResponse(BaseModel):
    """Aggregated StartLux-Decision audit across top sweep trials."""

    model: str
    audits: list[SweepTrialAiAudit]


# --- Monitor Homepage (4x4 Strategy Matrix & Market Synthesis) --------------


MonitorChaseStatus = Literal[
    "FRESH_ENTRY",
    "PULLBACK_OK",
    "DO_NOT_CHASE",
    "MACRO_BLOCKED",
    "FLAT",
]
MacroGuardLevel = Literal["GREEN", "YELLOW", "RED"]
MacroEventCode = Literal[
    "US_NFP",
    "US_CPI",
    "US_FOMC",
    "US_PCE",
    "US_CLAIMS",
    "US_PPI",
    "US_RETAIL",
    "US_ADP",
    "US_FED_SPEAK",
    "US_GDP",
    "MONDAY_OPEN",
    "US_MACRO_DATA",
]


class MonitorTileItem(BaseModel):
    """Single strategy live status tile for the monitor dashboard."""

    rank: int
    tier: Literal["S", "A", "B", "C"]
    pinned: bool = False
    is_core5: bool = False
    core5_weight_pct: float | None = None
    composite_score: float
    strategy_id: str
    strategy_name: str
    archetype: str
    archetype_label: str
    family_key: str | None = None
    family_label: str | None = None
    family_role: Literal["PRIMARY", "SIBLING"] | None = None
    vote_weight: float = 1.0
    timeframe: str
    params: dict[str, Any] = Field(default_factory=dict)
    sharpe: float
    total_return_pct: float
    max_drawdown_pct: float
    ret_mdd: float
    position_state: Literal["LONG", "SHORT", "FLAT"]
    entry_price: float | None = None
    unrealized_pts: float | None = None
    unrealized_pct: float | None = None
    bars_held: int = 0
    suggested_sl: float | None = None
    drift_atr: float | None = None
    sl_distance_pts: float | None = None
    sl_distance_atr: float | None = None
    chase_status: MonitorChaseStatus = "FLAT"
    chase_label: str = "空仓待机"
    chase_reason: str = ""
    last_action: Literal["BUY", "SELL", "CLOSE"] | None = None
    last_action_time: datetime | None = None
    last_action_reason: str = ""
    is_fresh_signal: bool = False
    forming_hint: str | None = None
    has_ea: bool = False


class MonitorMacroEvent(BaseModel):
    """Upcoming or active high-impact gold macro catalyst with DST-aware countdown."""

    code: MacroEventCode
    impact: Literal["CRITICAL", "HIGH", "MEDIUM"]
    title: str
    release_time_utc: datetime
    minutes_until: int
    guard_level: MacroGuardLevel
    guidance: str
    forecast: str = ""
    previous: str = ""
    source: Literal["live_sync", "builtin"] = "builtin"


class MacroTimelineEvent(BaseModel):
    """Rich timeline item for the dedicated Gold Macro Event Calendar view."""

    id: str
    code: MacroEventCode
    impact: Literal["CRITICAL", "HIGH", "MEDIUM"]
    title: str
    raw_title: str = ""
    release_time_utc: datetime
    minutes_until: int
    status: Literal["PAST", "ACTIVE", "UPCOMING"]
    guard_level: MacroGuardLevel
    yellow_window_start_utc: datetime | None = None
    red_window_start_utc: datetime | None = None
    red_window_end_utc: datetime | None = None
    forecast: str = ""
    previous: str = ""
    source: Literal["live_sync", "builtin"] = "builtin"
    guidance: str
    gold_impact_note: str


class MacroCalendarResponse(BaseModel):
    """Complete Gold Macro Event Calendar timeline + live sync status."""

    server_time: datetime
    instrument: InstrumentCode = "XAU"
    guard_level: MacroGuardLevel
    guard_title: str
    guard_detail: str
    sync_source: Literal["forexfactory_live", "builtin_schedule"]
    last_synced_at: datetime | None = None
    auto_sync_interval_hours: int = 6
    live_event_count: int = 0
    sync_error: str | None = None
    events: list[MacroTimelineEvent] = Field(default_factory=list)


class MonitorRiskAlert(BaseModel):
    """Active liquidity or macro event risk window alert for live monitoring."""

    code: MacroEventCode
    severity: Literal["danger", "warning", "info"]
    title: str
    detail: str


class MonitorArchetypeSummary(BaseModel):
    """Consensus breakdown for one heterogeneous strategy archetype."""

    key: str
    label: str
    long_count: int
    short_count: int
    flat_count: int
    total_count: int
    bias: Literal["BULLISH", "BEARISH", "MIXED", "NEUTRAL"]
    insight: str


class MonitorTransitionEvent(BaseModel):
    """Recent cross-strategy open/close/reversal event for the transition feed."""

    timestamp: datetime
    strategy_id: str
    strategy_name: str
    tier: Literal["S", "A", "B", "C"]
    timeframe: str
    action: Literal["BUY", "SELL", "CLOSE"]
    price: float
    reason: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class MonitorPriceCluster(BaseModel):
    """Aggregated protective stop-loss band across active positions on one side."""

    side: Literal["LONG", "SHORT"]
    count: int
    min_price: float
    max_price: float
    median_price: float
    distance_pts: float


class MonitorScoutItem(BaseModel):
    """One fast 15m/30m scout strategy providing early turn warnings ahead of 1h."""

    strategy_id: str
    strategy_name: str
    short_label: str
    timeframe: Literal["15m", "30m"]
    position_state: Literal["LONG", "SHORT", "FLAT"]
    entry_price: float | None = None
    unrealized_pts: float | None = None
    bars_held: int = 0
    last_action_time: datetime | None = None
    is_fresh_signal: bool = False
    params: dict[str, Any] = Field(default_factory=dict)


class MonitorShortTermRadar(BaseModel):
    """Dual-frequency 15m/30m early-warning scout radar compared against 1h consensus."""

    available: bool = True
    note: str = ""
    long_count: int = 0
    short_count: int = 0
    flat_count: int = 0
    total_count: int = 0
    short_bias: Literal["BULLISH", "BEARISH", "MIXED", "NEUTRAL"] = "NEUTRAL"
    alignment_code: Literal[
        "RESONANCE_BULL",
        "RESONANCE_BEAR",
        "EARLY_PULLBACK",
        "EARLY_BOUNCE",
        "EARLY_BREAKOUT",
        "WAIT",
    ] = "WAIT"
    alignment_label: str = "短线观望"
    diagnosis: str = ""
    scouts: list[MonitorScoutItem] = Field(default_factory=list)


class MonitorMarketSummary(BaseModel):
    """Deterministic 6-layer synthesis of all monitored strategies for market judgment."""

    total_count: int
    long_count: int
    short_count: int
    flat_count: int
    weighted_consensus: float
    regime_code: Literal[
        "STRONG_BULL", "BULL_BIAS", "MIXED_CHOP", "BEAR_BIAS", "STRONG_BEAR"
    ]
    regime_label: str
    s_tier_total: int
    s_tier_long: int
    s_tier_short: int
    s_tier_flat: int
    avg_bars_held: float
    crowding_level: Literal["FRESH", "HEALTHY", "CROWDED", "IDLE"]
    crowding_label: str
    holding_count: int
    profitable_count: int
    archetypes: list[MonitorArchetypeSummary] = Field(default_factory=list)
    long_sl_cluster: MonitorPriceCluster | None = None
    short_sl_cluster: MonitorPriceCluster | None = None
    forming_alert_count: int = 0
    recent_transitions: list[MonitorTransitionEvent] = Field(default_factory=list)
    takeaways: list[str] = Field(default_factory=list)
    short_term_radar: MonitorShortTermRadar | None = None
    effective_strategy_count: int = 0
    family_dedup_count: int = 0
    risk_alerts: list[MonitorRiskAlert] = Field(default_factory=list)
    macro_guard_level: MacroGuardLevel = "GREEN"
    macro_guard_title: str = "宏观窗口正常"
    macro_guard_detail: str = ""
    upcoming_macro_events: list[MonitorMacroEvent] = Field(default_factory=list)
    fresh_actionable_count: int = 0
    do_not_chase_count: int = 0
    core5_total_count: int = 0
    core5_long_count: int = 0
    core5_short_count: int = 0
    core5_flat_count: int = 0
    core5_net_exposure_pct: float = 0.0


class MonitorBoardResponse(BaseModel):
    """Complete Monitor Homepage payload (ticker + 4x4 matrix + 6-layer summary)."""

    datasource_id: str
    instrument: InstrumentCode
    contract: str
    server_time: datetime
    latest_bar_time: datetime
    bar_close_time: datetime
    last_price: float
    change_24h_pct: float | None = None
    atr_value: float
    arena_id: str | None = None
    cached: bool = False
    tiles: list[MonitorTileItem] = Field(default_factory=list)
    summary: MonitorMarketSummary


class MonitorAiReviewResponse(BaseModel):
    """Optional on-demand StartLux-Decision macro synthesis of the 4x4 monitor board."""

    model: str
    latency_ms: float = 0.0
    regime_choice: str | None = None
    regime_confidence: float | None = None
    action_prob: float | None = None
    conviction_score: float | None = None
    summary: str


# --- Live Trade Journal & MT5 Statement Reconciliation ----------------------


class JournalAnalyzeRequest(BaseModel):
    """Upload payload (base64 encoded HTML or CSV from MT5 Account History)."""

    filename: str = "mt5_report.csv"
    content_base64: str
    broker_utc_offset_hours: int = Field(default=2, ge=-12, le=14)


class JournalTradeItem(BaseModel):
    """One parsed closed trade from an MT5 statement enriched with strategy & macro tags."""

    ticket: str
    symbol: str
    direction: Literal["BUY", "SELL"]
    volume_lots: float
    open_time_utc: datetime
    close_time_utc: datetime
    open_price: float
    close_price: float
    commission_usd: float = 0.0
    swap_usd: float = 0.0
    profit_usd: float = 0.0
    net_pnl_usd: float = 0.0
    magic: int = 0
    is_manual: bool = True
    strategy_id: str | None = None
    strategy_name: str = "手动干预 / 人工单"
    comment: str = ""
    holding_hours: float = 0.0
    session_label: str = ""
    macro_guard_level: MacroGuardLevel = "GREEN"
    macro_event_title: str = ""


class JournalBucketStats(BaseModel):
    """Aggregated performance stats for one attribution bucket (strategy, session, macro, EA/manual)."""

    key: str
    label: str
    trades: int
    wins: int
    losses: int
    win_rate_pct: float
    net_pnl_usd: float
    avg_pnl_usd: float
    profit_factor: float | None = None
    avg_holding_hours: float = 0.0


class JournalCurvePoint(BaseModel):
    """Cumulative realized PnL & drawdown point after each closed trade."""

    index: int
    close_time_utc: datetime
    cumulative_pnl_usd: float
    drawdown_usd: float
    trade_pnl_usd: float
    label: str


class JournalAnalysisResponse(BaseModel):
    """Complete live MT5 reconciliation and attribution report."""

    filename: str
    broker_utc_offset_hours: int
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    net_pnl_usd: float
    gross_profit_usd: float
    gross_loss_usd: float
    total_commission_usd: float
    total_swap_usd: float
    profit_factor: float | None = None
    expectancy_usd: float
    max_drawdown_usd: float
    max_consecutive_losses: int
    avg_holding_hours: float
    ea_vs_manual: list[JournalBucketStats] = Field(default_factory=list)
    by_strategy: list[JournalBucketStats] = Field(default_factory=list)
    by_session: list[JournalBucketStats] = Field(default_factory=list)
    by_macro_guard: list[JournalBucketStats] = Field(default_factory=list)
    equity_curve: list[JournalCurvePoint] = Field(default_factory=list)
    takeaways: list[str] = Field(default_factory=list)
    trades: list[JournalTradeItem] = Field(default_factory=list)
