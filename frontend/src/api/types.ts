export type InstrumentCode = 'AU' | 'GC' | 'XAU';
export type RollAdjustMethod = 'backward_additive' | 'ratio' | 'raw';
export type RunStatus = 'pending' | 'running' | 'succeeded' | 'failed' | 'cancelled';

export interface TradingCostModel {
  initial_capital: number;
  margin_mode: 'rate' | 'fixed_per_lot';
  margin_rate: number;
  fixed_margin: number;
  contract_size: number;
  commission_mode: 'per_lot' | 'ratio';
  commission_value: number;
  slippage_mode: 'price_tick' | 'bps';
  slippage_value: number;
}

export interface InstrumentSpec {
  code: InstrumentCode;
  name: string;
  asset_type: 'futures' | 'spot';
  currency: 'CNY' | 'USD';
  price_unit: string;
  price_tick: number;
  default_cost: TradingCostModel;
}

export interface ParamSpec {
  name: string;
  label: string;
  type: 'int' | 'float' | 'bool' | 'str' | 'enum';
  default: number | boolean | string;
  min?: number | null;
  max?: number | null;
  step?: number | null;
  options?: string[] | null;
  description?: string;
}

export interface StrategySummary {
  id: string;
  name: string;
  category: string;
  description: string;
  source_type: 'builtin' | 'web';
  readonly: boolean;
  supported_instruments: InstrumentCode[];
  default_timeframe: string;
  params: ParamSpec[];
  code: string;
  updated_at?: string | null;
}

export interface DataSourceMapping {
  id?: string | null;
  name: string;
  instrument: InstrumentCode;
  dsn?: string | null;
  schema_name: string;
  table_name: string;
  symbol_pattern: string;
  source_timeframe: string;
  source_timezone: string;
  ts_col: string;
  symbol_col: string;
  open_col: string;
  high_col: string;
  low_col: string;
  close_col: string;
  volume_col: string;
  oi_col?: string | null;
}

export interface DataSourcePreview {
  contracts: Array<{
    contract: string;
    min_ts: string | null;
    max_ts: string | null;
    count: number;
    total_volume?: number;
  }>;
  samples: Array<{
    timestamp: string | null;
    contract: string;
    open: number;
    high: number;
    low: number;
    close: number;
    volume: number;
  }>;
}

export interface ExecutionRecord {
  timestamp: string;
  side: 'BUY' | 'SELL';
  price: number;
  size: number;
  commission: number;
  value: number;
}

export interface TradeRecord {
  entry_time: string;
  exit_time: string;
  direction: 'LONG' | 'SHORT';
  size: number;
  entry_price: number;
  exit_price: number;
  gross_pnl: number;
  net_pnl: number;
  commission: number;
  bars_held: number;
}

export interface RolloverEvent {
  trading_day: string;
  from_contract: string | null;
  to_contract: string;
  price_offset: number;
  ratio_factor: number;
}

export interface EquityPoint {
  timestamp: string;
  equity: number;
  cash: number;
  drawdown_pct: number;
}

export interface PerformanceMetrics {
  currency: 'CNY' | 'USD';
  initial_capital: number;
  final_equity: number;
  total_return_pct: number;
  annualized_return_pct: number;
  max_drawdown_abs: number;
  max_drawdown_pct: number;
  max_drawdown_duration_bars: number;
  sharpe_ratio?: number | null;
  sortino_ratio?: number | null;
  calmar_ratio?: number | null;
  total_trades: number;
  win_rate_pct: number;
  profit_factor?: number | null;
  avg_bars_held: number;
  total_commission: number;
  realized_pnl?: number;
  unrealized_pnl?: number;
}

export interface BacktestResult {
  metrics: PerformanceMetrics;
  equity_curve: EquityPoint[];
  executions: ExecutionRecord[];
  trades: TradeRecord[];
  rollovers: RolloverEvent[];
  bars_count: number;
}

export interface BacktestRunSummary {
  id: string;
  status: RunStatus;
  strategy_id: string;
  strategy_name: string;
  strategy_source: 'builtin' | 'web';
  instrument: InstrumentCode;
  contract_mode: 'continuous' | 'single';
  contract?: string | null;
  timeframe: string;
  start_time: string;
  end_time: string;
  created_at?: string | null;
  finished_at?: string | null;
  metrics?: PerformanceMetrics | null;
  error_message?: string | null;
}

export interface BacktestRunDetail extends BacktestRunSummary {
  strategy_code_snapshot: string;
  params: Record<string, number | boolean | string>;
  datasource_id: string;
  roll_adjust: RollAdjustMethod;
  cost: TradingCostModel;
  logs: string;
  result?: BacktestResult | null;
}

export interface OhlcvBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface BacktestSubmitPayload {
  strategy_id: string;
  instrument: InstrumentCode;
  datasource_id: string;
  contract_mode: 'continuous' | 'single';
  contract?: string | null;
  roll_adjust: RollAdjustMethod;
  timeframe: '1m' | '5m' | '15m' | '1h' | '1d';
  start_time: string;
  end_time: string;
  params: Record<string, number | boolean | string>;
  cost_override?: TradingCostModel | null;
  close_on_end?: boolean;
}

export type SweepMethod = 'grid' | 'random';
export type SweepObjective =
  | 'sharpe_ratio'
  | 'calmar_ratio'
  | 'realized_pnl'
  | 'total_return_pct'
  | 'profit_factor';

export interface ParamAxisSpec {
  name: string;
  mode: 'fixed' | 'range' | 'values';
  value?: number | boolean | string | null;
  start?: number | null;
  stop?: number | null;
  step?: number | null;
  values?: Array<number | boolean | string> | null;
}

export interface SweepRequestPayload {
  strategy_id: string;
  instrument: InstrumentCode;
  datasource_id: string;
  contract_mode: 'continuous' | 'single';
  contract?: string | null;
  roll_adjust: RollAdjustMethod;
  timeframe: '1m' | '5m' | '15m' | '1h' | '1d';
  start_time: string;
  end_time: string;
  axes: ParamAxisSpec[];
  method: SweepMethod;
  max_trials: number;
  objective: SweepObjective;
  min_trades: number;
  oos_ratio: number;
  top_oos_count: number;
  cost_override?: TradingCostModel | null;
  close_on_end: boolean;
}

export interface SweepTrialResult {
  trial_index: number;
  params: Record<string, number | boolean | string>;
  is_metrics: PerformanceMetrics;
  oos_metrics?: PerformanceMetrics | null;
  passed_min_trades: boolean;
  score: number;
}

export interface SweepResult {
  total_bars: number;
  is_bars: number;
  oos_bars: number;
  split_time?: string | null;
  trials: SweepTrialResult[];
}

export interface SweepRunSummary {
  id: string;
  status: RunStatus;
  strategy_id: string;
  strategy_name: string;
  instrument: InstrumentCode;
  timeframe: string;
  progress_done: number;
  progress_total: number;
  created_at?: string | null;
  finished_at?: string | null;
  error_message?: string | null;
}

export interface SweepRunDetail extends SweepRunSummary {
  datasource_id: string;
  config: SweepRequestPayload;
  result?: SweepResult | null;
}
