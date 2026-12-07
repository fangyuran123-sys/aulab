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

export interface MultiStartRunPoint {
  start_time: string;
  end_time: string;
  bars_count: number;
  total_return_pct: number;
  max_drawdown_pct: number;
  sharpe_ratio?: number | null;
  profit_factor?: number | null;
  total_trades: number;
  win_rate_pct: number;
  realized_pnl: number;
}

export interface MultiStartReport {
  start_count: number;
  warmup_bars: number;
  positive_count: number;
  positive_rate_pct: number;
  mean_return_pct: number;
  median_return_pct: number;
  min_return_pct: number;
  max_return_pct: number;
  std_return_pct: number;
  worst_drawdown_pct: number;
  mean_sharpe?: number | null;
  runs: MultiStartRunPoint[];
}

export interface BacktestResult {
  metrics: PerformanceMetrics;
  equity_curve: EquityPoint[];
  executions: ExecutionRecord[];
  trades: TradeRecord[];
  rollovers: RolloverEvent[];
  bars_count: number;
  multi_start?: MultiStartReport | null;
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
  warmup_bars?: number;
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
  multi_start_count?: number;
  warmup_bars?: number;
  walk_forward_folds?: number;
  cost_override?: TradingCostModel | null;
  close_on_end: boolean;
}

export interface WalkForwardFoldResult {
  fold_index: number;
  is_start: string;
  is_end: string;
  oos_start: string;
  oos_end: string;
  is_bars: number;
  oos_bars: number;
  selected_params: Record<string, number | boolean | string>;
  is_metrics: PerformanceMetrics;
  oos_metrics: PerformanceMetrics;
}

export interface WalkForwardSummary {
  fold_count: number;
  positive_folds: number;
  avg_oos_return_pct: number;
  compounded_oos_return_pct: number;
  worst_fold_drawdown_pct: number;
  folds: WalkForwardFoldResult[];
}

export interface SweepTrialResult {
  trial_index: number;
  params: Record<string, number | boolean | string>;
  is_metrics: PerformanceMetrics;
  oos_metrics?: PerformanceMetrics | null;
  multi_start?: MultiStartReport | null;
  passed_min_trades: boolean;
  score: number;
}

export interface SweepResult {
  total_bars: number;
  is_bars: number;
  oos_bars: number;
  split_time?: string | null;
  trials: SweepTrialResult[];
  walk_forward?: WalkForwardSummary | null;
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

export interface LiveChartRequestPayload {
  datasource_id: string;
  instrument: InstrumentCode;
  contract?: string | null;
  timeframe: '1m' | '5m' | '15m' | '30m' | '1h';
  strategy_id: string;
  params: Record<string, number | boolean | string>;
  lookback_days: number;
  manual_lots: number;
  lot_oz: number;
  trade_start_time?: string | null;
}

export interface LiveOverlayPoint {
  time: number;
  value: number;
}

export interface LiveOverlaySeries {
  name: string;
  color: string;
  line_style: 'solid' | 'dashed';
  points: LiveOverlayPoint[];
}

export interface LiveSignalEvent {
  id: string;
  timestamp: string;
  bar_time: number;
  action: 'BUY' | 'SELL' | 'CLOSE';
  price: number;
  sl_price?: number | null;
  order_type?: string;
  entry_low?: number | null;
  entry_high?: number | null;
  valid_until?: string | null;
  reason: string;
  is_latest_bar: boolean;
}

export interface LiveChartResponse {
  instrument: InstrumentCode;
  contract: string;
  timeframe: string;
  strategy_id: string;
  strategy_name: string;
  server_time: string;
  latest_bar_time: string;
  bar_close_time: string;
  is_forming_bar: boolean;
  last_price: number;
  atr_value: number;
  suggested_sl_distance: number;
  manual_lots: number;
  lot_oz: number;
  estimated_risk_usd: number;
  suggested_long_sl: number;
  suggested_short_sl: number;
  position_state: 'FLAT' | 'LONG' | 'SHORT';
  latest_signal?: LiveSignalEvent | null;
  forming_hint?: string | null;
  hint_details: string[];
  bars: OhlcvBar[];
  overlays: LiveOverlaySeries[];
  signals: LiveSignalEvent[];
}

export interface TelegramWatchTarget {
  id: string;
  name: string;
  enabled: boolean;
  strategy_id: string;
  datasource_id: string;
  contract: string;
  timeframe: '1m' | '5m' | '15m' | '30m' | '1h';
  chat_id: string;
  manual_lots: number;
  lot_oz: number;
  trade_start_time?: string | null;
  params: Record<string, number | boolean | string>;
}

export interface TelegramConfigUpdatePayload {
  enabled: boolean;
  bot_token?: string | null;
  clear_bot_token?: boolean;
  chat_id: string;
  datasource_id: string;
  contract: string;
  manual_lots: number;
  lot_oz: number;
  poll_interval_sec: number;
  watches: TelegramWatchTarget[];
  macro_alerts_enabled?: boolean;
  macro_chat_id?: string;
  macro_yellow_enabled?: boolean;
  macro_red_enabled?: boolean;
}

export interface TelegramConfigView {
  enabled: boolean;
  has_bot_token: boolean;
  bot_token_masked: string;
  chat_id: string;
  datasource_id: string;
  contract: string;
  manual_lots: number;
  lot_oz: number;
  poll_interval_sec: number;
  watches: TelegramWatchTarget[];
  macro_alerts_enabled?: boolean;
  macro_chat_id?: string;
  macro_yellow_enabled?: boolean;
  macro_red_enabled?: boolean;
  last_checked_at?: string | null;
  last_sent_at?: string | null;
  last_error?: string | null;
}

export interface LeaderboardEntry {
  entry_id: string;
  source_type: 'arena' | 'backtest' | 'sweep';
  label: string;
  run_id?: string | null;
  sweep_id?: string | null;
  strategy_id: string;
  strategy_name: string;
  instrument: InstrumentCode;
  datasource_id: string;
  contract_mode: 'continuous' | 'single';
  contract?: string | null;
  roll_adjust: RollAdjustMethod;
  timeframe: string;
  start_time: string;
  end_time: string;
  params: Record<string, number | boolean | string>;
  cost: TradingCostModel;
  metrics: PerformanceMetrics;
  multi_start?: MultiStartReport | null;
  created_at?: string | null;
}

export interface ArenaRequestPayload {
  instrument: InstrumentCode;
  datasource_id: string;
  contract_mode: 'continuous' | 'single';
  contract?: string | null;
  roll_adjust: RollAdjustMethod;
  timeframe_mode: 'auto' | '5m' | '15m' | '1h' | '1d';
  start_time: string;
  end_time: string;
  multi_start_count: number;
  warmup_bars: number;
  close_on_end: boolean;
  cost_override?: TradingCostModel | null;
}

export interface ArenaRunDetail {
  id: string;
  status: RunStatus;
  instrument: InstrumentCode;
  datasource_id: string;
  config: ArenaRequestPayload;
  progress_done: number;
  progress_total: number;
  entries: LeaderboardEntry[];
  error_message?: string | null;
  created_at?: string | null;
  finished_at?: string | null;
}

export interface LiveChartPreset {
  strategy_id: string;
  timeframe: '1m' | '5m' | '15m' | '30m' | '1h';
  params: Record<string, number | boolean | string>;
  datasource_id?: string;
}

export type PortfolioAllocationMode = 'fixed_weights' | 'wf_erc' | 'wf_erc_deadband';

export interface PortfolioSavedLegPayload {
  run_id: string;
  weight: number;
  label?: string;
}

export interface PortfolioAnalyzePayload {
  items: PortfolioSavedLegPayload[];
  base_capital: number;
  allocation_mode?: PortfolioAllocationMode;
  erc_lookback_days?: number;
  deadband_pct?: number;
  rebalance_turnover_bps?: number;
}

export interface PortfolioSimulateLegPayload {
  strategy_id: string;
  timeframe: '1m' | '5m' | '15m' | '1h' | '1d';
  params: Record<string, number | boolean | string>;
  weight: number;
  label?: string;
}

export interface PortfolioSimulatePayload {
  instrument: InstrumentCode;
  datasource_id: string;
  contract_mode: 'continuous' | 'single';
  contract?: string | null;
  roll_adjust: RollAdjustMethod;
  start_time: string;
  end_time: string;
  warmup_bars: number;
  close_on_end: boolean;
  cost_override?: TradingCostModel | null;
  base_capital: number;
  allocation_mode?: PortfolioAllocationMode;
  erc_lookback_days?: number;
  deadband_pct?: number;
  rebalance_turnover_bps?: number;
  legs: PortfolioSimulateLegPayload[];
}

export interface PortfolioLegSummary {
  label: string;
  strategy_id: string;
  strategy_name: string;
  timeframe: string;
  weight: number;
  normalized_weight: number;
  total_return_pct: number;
  annualized_return_pct: number;
  max_drawdown_pct: number;
  sharpe_ratio?: number | null;
  calmar_ratio?: number | null;
  volatility_pct?: number | null;
  total_trades: number;
}

export interface PortfolioCurvePoint {
  timestamp: string;
  portfolio_equity: number;
  portfolio_return_pct: number;
  portfolio_drawdown_pct: number;
  leg_returns_pct: Record<string, number>;
}

export interface PortfolioSummaryMetrics {
  currency: 'CNY' | 'USD';
  base_capital: number;
  final_equity: number;
  total_return_pct: number;
  annualized_return_pct: number;
  max_drawdown_abs: number;
  max_drawdown_pct: number;
  sharpe_ratio?: number | null;
  sortino_ratio?: number | null;
  calmar_ratio?: number | null;
  volatility_pct?: number | null;
  weighted_avg_drawdown_pct: number;
  drawdown_reduction_pct: number;
  avg_pairwise_correlation?: number | null;
  overlap_start: string;
  overlap_end: string;
  sample_bars: number;
  correlation_days: number;
  allocation_mode?: PortfolioAllocationMode;
  annualized_turnover_pct?: number | null;
  rebalance_count?: number;
  effective_n?: number | null;
}

export interface PortfolioAnalysisResponse {
  metrics: PortfolioSummaryMetrics;
  legs: PortfolioLegSummary[];
  correlation_labels: string[];
  correlation_matrix: number[][];
  curve: PortfolioCurvePoint[];
}

export interface SignalAiReviewResponse {
  model: string;
  latency_ms: number;
  regime_choice?: string | null;
  regime_confidence?: number | null;
  execute_prob?: number | null;
  quality_score?: number | null;
  quality_probs: Record<string, number>;
  summary: string;
}

export interface SweepTrialAiAudit {
  trial_index: number;
  overfit_prob: number;
  robust_score: number;
  verdict_choice?: string | null;
  verdict_confidence?: number | null;
}

export interface SweepAiAuditResponse {
  model: string;
  audits: SweepTrialAiAudit[];
}

export interface EaCatalogItem {
  filename: string;
  strategy_id: string;
  title: string;
  category: string;
  timeframe: string;
  recommended: boolean;
  summary: string;
  size_bytes: number;
  supports_hedging: boolean;
  has_dark_hud: boolean;
  hedging_magic: number;
  hedging_download_url: string;
  netting_download_url: string;
  raw_download_url: string;
  arena_rank?: number | null;
  arena_total?: number | null;
  sharpe?: number | null;
  total_return_pct?: number | null;
  max_drawdown_pct?: number | null;
  ret_mdd?: number | null;
  profit_factor?: number | null;
  win_rate_pct?: number | null;
  total_trades?: number | null;
}

export interface EaPreviewResponse {
  filename: string;
  mode: 'hedging' | 'netting' | 'raw';
  magic: number;
  source: string;
}

export type MonitorChaseStatus =
  | 'FRESH_ENTRY'
  | 'PULLBACK_OK'
  | 'DO_NOT_CHASE'
  | 'MACRO_BLOCKED'
  | 'FLAT';

export type MacroGuardLevel = 'GREEN' | 'YELLOW' | 'RED';

export type MacroEventCode =
  | 'US_NFP'
  | 'US_CPI'
  | 'US_FOMC'
  | 'US_PCE'
  | 'US_CLAIMS'
  | 'MONDAY_OPEN'
  | 'US_MACRO_DATA';

export interface MonitorTileItem {
  rank: number;
  tier: 'S' | 'A' | 'B' | 'C';
  pinned?: boolean;
  is_core5?: boolean;
  core5_weight_pct?: number | null;
  composite_score: number;
  strategy_id: string;
  strategy_name: string;
  archetype: string;
  archetype_label: string;
  family_key?: string | null;
  family_label?: string | null;
  family_role?: 'PRIMARY' | 'SIBLING' | null;
  vote_weight?: number;
  timeframe: string;
  params: Record<string, number | boolean | string>;
  sharpe: number;
  total_return_pct: number;
  max_drawdown_pct: number;
  ret_mdd: number;
  position_state: 'LONG' | 'SHORT' | 'FLAT';
  entry_price?: number | null;
  unrealized_pts?: number | null;
  unrealized_pct?: number | null;
  bars_held: number;
  suggested_sl?: number | null;
  drift_atr?: number | null;
  sl_distance_pts?: number | null;
  sl_distance_atr?: number | null;
  chase_status?: MonitorChaseStatus;
  chase_label?: string;
  chase_reason?: string;
  last_action?: 'BUY' | 'SELL' | 'CLOSE' | null;
  last_action_time?: string | null;
  last_action_reason: string;
  is_fresh_signal: boolean;
  forming_hint?: string | null;
  has_ea: boolean;
}

export interface MonitorArchetypeSummary {
  key: string;
  label: string;
  long_count: number;
  short_count: number;
  flat_count: number;
  total_count: number;
  bias: 'BULLISH' | 'BEARISH' | 'MIXED' | 'NEUTRAL';
  insight: string;
}

export interface MonitorTransitionEvent {
  timestamp: string;
  strategy_id: string;
  strategy_name: string;
  tier: 'S' | 'A' | 'B' | 'C';
  timeframe: string;
  action: 'BUY' | 'SELL' | 'CLOSE';
  price: number;
  reason: string;
  params: Record<string, number | boolean | string>;
}

export interface MonitorPriceCluster {
  side: 'LONG' | 'SHORT';
  count: number;
  min_price: number;
  max_price: number;
  median_price: number;
  distance_pts: number;
}

export interface MonitorScoutItem {
  strategy_id: string;
  strategy_name: string;
  short_label: string;
  timeframe: '15m' | '30m';
  position_state: 'LONG' | 'SHORT' | 'FLAT';
  entry_price?: number | null;
  unrealized_pts?: number | null;
  bars_held: number;
  last_action_time?: string | null;
  is_fresh_signal: boolean;
  params: Record<string, number | boolean | string>;
}

export interface MonitorShortTermRadar {
  available: boolean;
  note: string;
  long_count: number;
  short_count: number;
  flat_count: number;
  total_count: number;
  short_bias: 'BULLISH' | 'BEARISH' | 'MIXED' | 'NEUTRAL';
  alignment_code:
    | 'RESONANCE_BULL'
    | 'RESONANCE_BEAR'
    | 'EARLY_PULLBACK'
    | 'EARLY_BOUNCE'
    | 'EARLY_BREAKOUT'
    | 'WAIT';
  alignment_label: string;
  diagnosis: string;
  scouts: MonitorScoutItem[];
}

export interface MonitorMacroEvent {
  code: MacroEventCode;
  impact: 'CRITICAL' | 'HIGH' | 'MEDIUM';
  title: string;
  release_time_utc: string;
  minutes_until: number;
  guard_level: MacroGuardLevel;
  guidance: string;
  forecast?: string;
  previous?: string;
  source?: 'live_sync' | 'builtin';
}

export interface MacroTimelineEvent {
  id: string;
  code: MacroEventCode;
  impact: 'CRITICAL' | 'HIGH' | 'MEDIUM';
  title: string;
  raw_title: string;
  release_time_utc: string;
  minutes_until: number;
  status: 'PAST' | 'ACTIVE' | 'UPCOMING';
  guard_level: MacroGuardLevel;
  yellow_window_start_utc?: string | null;
  red_window_start_utc?: string | null;
  red_window_end_utc?: string | null;
  forecast: string;
  previous: string;
  source: 'live_sync' | 'builtin';
  guidance: string;
  gold_impact_note: string;
}

export interface MacroCalendarResponse {
  server_time: string;
  instrument: InstrumentCode;
  guard_level: MacroGuardLevel;
  guard_title: string;
  guard_detail: string;
  sync_source: 'forexfactory_live' | 'builtin_schedule';
  last_synced_at?: string | null;
  auto_sync_interval_hours: number;
  live_event_count: number;
  sync_error?: string | null;
  events: MacroTimelineEvent[];
}

export interface MonitorRiskAlert {
  code: MacroEventCode;
  severity: 'danger' | 'warning' | 'info';
  title: string;
  detail: string;
}

export interface MonitorMarketSummary {
  total_count: number;
  long_count: number;
  short_count: number;
  flat_count: number;
  weighted_consensus: number;
  regime_code: 'STRONG_BULL' | 'BULL_BIAS' | 'MIXED_CHOP' | 'BEAR_BIAS' | 'STRONG_BEAR';
  regime_label: string;
  s_tier_total: number;
  s_tier_long: number;
  s_tier_short: number;
  s_tier_flat: number;
  avg_bars_held: number;
  crowding_level: 'FRESH' | 'HEALTHY' | 'CROWDED' | 'IDLE';
  crowding_label: string;
  holding_count: number;
  profitable_count: number;
  archetypes: MonitorArchetypeSummary[];
  long_sl_cluster?: MonitorPriceCluster | null;
  short_sl_cluster?: MonitorPriceCluster | null;
  forming_alert_count: number;
  recent_transitions: MonitorTransitionEvent[];
  takeaways: string[];
  short_term_radar?: MonitorShortTermRadar | null;
  effective_strategy_count?: number;
  family_dedup_count?: number;
  risk_alerts?: MonitorRiskAlert[];
  macro_guard_level?: MacroGuardLevel;
  macro_guard_title?: string;
  macro_guard_detail?: string;
  upcoming_macro_events?: MonitorMacroEvent[];
  fresh_actionable_count?: number;
  do_not_chase_count?: number;
  core5_total_count?: number;
  core5_long_count?: number;
  core5_short_count?: number;
  core5_flat_count?: number;
  core5_net_exposure_pct?: number;
}

export interface MonitorBoardResponse {
  datasource_id: string;
  instrument: InstrumentCode;
  contract: string;
  server_time: string;
  latest_bar_time: string;
  bar_close_time: string;
  last_price: number;
  change_24h_pct?: number | null;
  atr_value: number;
  arena_id?: string | null;
  cached: boolean;
  tiles: MonitorTileItem[];
  summary: MonitorMarketSummary;
}

export interface MonitorAiReviewResponse {
  model: string;
  latency_ms: number;
  regime_choice?: string | null;
  regime_confidence?: number | null;
  action_prob?: number | null;
  conviction_score?: number | null;
  summary: string;
}

export interface JournalTradeItem {
  ticket: string;
  symbol: string;
  direction: 'BUY' | 'SELL';
  volume_lots: number;
  open_time_utc: string;
  close_time_utc: string;
  open_price: number;
  close_price: number;
  commission_usd: number;
  swap_usd: number;
  profit_usd: number;
  net_pnl_usd: number;
  magic: number;
  is_manual: boolean;
  strategy_id?: string | null;
  strategy_name: string;
  comment: string;
  holding_hours: number;
  session_label: string;
  macro_guard_level: MacroGuardLevel;
  macro_event_title: string;
}

export interface JournalBucketStats {
  key: string;
  label: string;
  trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  net_pnl_usd: number;
  avg_pnl_usd: number;
  profit_factor?: number | null;
  avg_holding_hours: number;
}

export interface JournalCurvePoint {
  index: number;
  close_time_utc: string;
  cumulative_pnl_usd: number;
  drawdown_usd: number;
  trade_pnl_usd: number;
  label: string;
}

export interface JournalAnalysisResponse {
  filename: string;
  broker_utc_offset_hours: number;
  total_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: number;
  net_pnl_usd: number;
  gross_profit_usd: number;
  gross_loss_usd: number;
  total_commission_usd: number;
  total_swap_usd: number;
  profit_factor?: number | null;
  expectancy_usd: number;
  max_drawdown_usd: number;
  max_consecutive_losses: number;
  avg_holding_hours: number;
  ea_vs_manual: JournalBucketStats[];
  by_strategy: JournalBucketStats[];
  by_session: JournalBucketStats[];
  by_macro_guard: JournalBucketStats[];
  equity_curve: JournalCurvePoint[];
  takeaways: string[];
  trades: JournalTradeItem[];
}
