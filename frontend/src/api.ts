import type { WatchRuleEvent } from './rules/types'
export type { WatchRuleConfig, WatchRuleEvent, WatchRuleHit, WatchRuleItem, WatchRuleScanResult } from './rules/types'

export type HsbcConnectionState = 'connected' | 'expired' | 'unknown'
export interface HsbcStatus {
  status: HsbcConnectionState; page: 'holdings' | 'login' | 'other' | 'unknown';
  checked_at: string | null; stale: boolean; diagnostic: string;
  extension_online?: boolean;
}
export interface TradeSubmission {
  id: string
  status: 'waiting' | 'working' | 'ready' | 'failed' | 'expired' | 'submitted'
  message: string
  receipt_delayed: boolean
  draft: { symbol: string; side: 'BUY' | 'SELL'; quantity: number; price: string }
}
export type Source = 'alpaca' | 'yahoo' | 'finnhub' | 'mock' | 'local'
export type Interval = '1m' | '5m' | '15m' | '1h' | '1d'
export type TimeZoneMode = 'et' | 'cn'
export interface Settings {
  proxy_url: string; finnhub_api_key: string; alpaca_api_key: string; alpaca_api_secret: string;
  data_source: 'auto' | Source;
  refresh_interval_sec: number; color_scheme: 'us' | 'cn'; time_zone: TimeZoneMode; hsbc_commission_min: number;
  hsbc_trade25_enabled: boolean; hsbc_trade25_remaining_usd: number;
}
export interface Quote {
  symbol: string; price: number; source: Source; updated_at: string;
  change: number | null; change_percent: number | null; open: number | null; high: number | null; low: number | null;
  prev_close: number | null; volume: number | null; market_cap: number | null; pe_ratio: number | null;
  week52_high: number | null; week52_low: number | null; bid: number | null; bid_size: number | null;
  ask: number | null; ask_size: number | null; spread: number | null;
}
export interface Candle { time: number; open: number; high: number; low: number; close: number; volume: number | null }
export interface CandleSeries { symbol: string; interval: Interval; source: Source; candles: Candle[] }
export interface WatchlistItem { symbol: string }
export interface AlertDraft { symbol: string; condition: 'above' | 'below'; target_price: number; note: string; ask_feedback?: boolean }
export interface AlertItem extends AlertDraft { id: number; triggered: boolean; created_at: string }
export interface AlertEvent { alert: AlertItem; quote: Quote }
export type DefenseInterval = '1d' | '1h'
export type DefenseScope = 'positions' | 'positions_and_watchlist' | 'custom'
export type DefenseStatus =
  | 'ABOVE_BOTH'
  | 'PRE_BREAK_WHITE'
  | 'BROKEN_WHITE'
  | 'PRE_BREAK_YELLOW'
  | 'BROKEN_YELLOW'
  | 'BEARISH_STRUCTURE'
  | 'INSUFFICIENT_DATA'
export type DefenseEventType = 'PRE_BREAK_WHITE' | 'BROKEN_WHITE' | 'PRE_BREAK_YELLOW' | 'BROKEN_YELLOW'
export interface DefenseLineConfig {
  enabled: boolean
  scope: DefenseScope
  custom_symbols: string[]
  interval: DefenseInterval
  warn_threshold_pct: number
  cooldown_minutes: number
  notify_pre_white: boolean
  notify_break_white: boolean
  notify_pre_yellow: boolean
  notify_break_yellow: boolean
  attach_chart: boolean
}
export type AlertFeedbackOptionId = 'positions' | 'orders' | 'defense_chart'
export interface AlertFollowupConfig {
  enabled: boolean
  apply_to_all_price_alerts: boolean
  apply_to_defense_lines: boolean
  price_alert_options: AlertFeedbackOptionId[]
  defense_line_options: AlertFeedbackOptionId[]
  question_template: string
}
export interface NotificationSettings {
  defense_lines: DefenseLineConfig
  alert_followup: AlertFollowupConfig
}
export interface DefenseLineEvaluation {
  symbol: string
  interval: Interval
  source: Source
  status: DefenseStatus
  current_price: number
  white_line: number | null
  yellow_line: number | null
  white_break_price: number | null
  yellow_break_price: number | null
  dist_to_white_pct: number | null
  dist_to_yellow_pct: number | null
  bar_count: number
  reasons: string[]
  updated_at: string
}
export interface DefenseLineEvent {
  event_type: DefenseEventType
  evaluation: DefenseLineEvaluation
  triggered_at: string
}
export interface NotificationHistoryItem {
  id: string
  kind: string
  symbol: string
  summary: string
  state: string
  attempts: number
  message: string | null
  created: number
  next_at: number
}
export interface QuoteUpdate { quotes: Quote[]; alerts: AlertEvent[]; defense_events?: DefenseLineEvent[]; rule_events?: WatchRuleEvent[] }
export interface PlanDraft {
  symbol: string; side: 'BUY' | 'SELL'; order_type: 'LIMIT' | 'MARKET'; price: number; shares: number;
  stop_loss: number | null; take_profit: number | null; note: string;
}
export interface Plan extends PlanDraft { id: number; created_at: string }
export interface ProxyResult { ok: boolean; latency_ms: number; message: string }
export type SignalType = 'PRE_GOLDEN_CROSS' | 'PRE_DEATH_CROSS' | 'GOLDEN_CONFIRMED' | 'DEATH_CONFIRMED' | 'CHOP_INVALID' | 'NEUTRAL'
export type SignalQuality = 'HIGH' | 'MEDIUM' | 'LOW_TRAP'
export interface CrossPrediction {
  symbol: string; interval: Interval; signal_type: SignalType; quality: SignalQuality; confidence: number;
  current_price: number; ma_fast: number | null; ma_slow: number | null; trigger_price: number | null;
  distance_pct: number | null; est_bars: number | null; deduction_slow: number | null; vol_ratio: number | null;
  warnings: string[]; reasons: string[];
}
export type PositionSource = 'manual' | 'paste' | 'hsbc_sync'
export interface PositionUpsert {
  symbol: string; shares: number; available_shares?: number | null; avg_cost: number;
  source?: PositionSource; note?: string;
}
export interface Position {
  symbol: string; shares: number; available_shares: number; avg_cost: number;
  source: PositionSource; note: string; updated_at: string;
}
export interface PositionParseCandidate {
  symbol: string; shares: number; available_shares: number; avg_cost: number;
  current_price: number | null; market_value: number | null; unrealized_pnl: number | null;
}
export interface PositionParseResponse { items: PositionParseCandidate[]; warnings: string[] }
export interface PositionSyncResponse { synced: number; positions: Position[]; synced_at: string }
export type OrderCategory = 'filled' | 'pending' | 'invalid'
export interface HsbcOrder {
  reference: string; symbol: string; order_date: string; raw_status: string; category: OrderCategory;
  side: 'BUY' | 'SELL'; order_type: 'LIMIT' | 'MARKET' | 'STOP_LOSS_LIMIT'; price: number | null;
  ordered_quantity: number; executed_quantity: number; remaining_quantity: number; currency: string;
  first_seen_at: string; updated_at: string;
}
export interface HsbcOrderSummary {
  symbol: string; side: 'BUY' | 'SELL'; order_count: number; ordered_amount: number | null;
  executed_amount: number | null; remaining_quantity: number;
}

// ---------------- 量化决策模型与模拟沙盒类型定义 ----------------
export interface QuantSector {
  id: string; label_cn: string; symbols: string[]
}
export interface QuantUniverse {
  sectors: QuantSector[]
  benchmarks: string[]
  macro_indices: string[]
  core_sync_symbols: string[]
}
export interface IndexQuoteTrend {
  symbol: string; label: string; category: 'broad' | 'sector' | 'macro'
  price: number; change_pct: number | null
  trend_status: 'BULL' | 'NEUTRAL' | 'BEAR' | 'ELEVATED' | 'UNKNOWN'
  dist_to_white_pct: number | null; dist_to_yellow_pct: number | null; source: string
}
export interface MarketRegimeSnapshot {
  regime: 'BULL_TREND' | 'CHOPPY' | 'RISK_OFF'
  regime_label_cn: string
  allow_new_longs: boolean
  position_scale: number
  vix_level: number | null; vix_change_pct: number | null
  tnx_level: number | null; tnx_change_pct: number | null
  smh_vs_qqq_5d_pct: number | null; qqq_vs_spy_5d_pct: number | null
  indices: IndexQuoteTrend[]
  reasons: string[]
  updated_at: string
}
export interface RuleSubScores {
  trend: number; pattern: number; volume: number; macro: number; total: number
}
export interface ShapContribution {
  feature: string; feature_cn: string; value: number | null; contribution: number
}
export interface DecisionExplanation {
  strategy_id: string; strategy_name: string; regime_check: string
  entry_conditions: string[]; exit_plan: Record<string, unknown>
  sub_scores: RuleSubScores; summary_cn: string; shap_top5: ShapContribution[]
}
export interface ModelManifest {
  version: string; name: string; model_type: 'rule_only' | 'lightgbm_meta' | 'deep_learning'
  description: string; execution_interval: '5m' | '15m'; symbols: string[]
  feature_names: string[]; enabled_strategies: string[]; prob_threshold: number
  external_signal_weight: number; train_window: string; git_commit: string
  train_end_date?: string; val_end_date?: string; holdout_start_date?: string; calibrated_threshold?: number | null
  weight_filename: string | null; params: Record<string, unknown>; eval_summary: Record<string, unknown>
  created_at: string
}
export interface BacktestMetrics {
  total_return_pct: number; annualized_return_pct: number; sharpe_ratio: number
  max_drawdown_pct: number; win_rate_pct: number; profit_factor: number
  trade_count: number; closed_trade_count: number; final_equity: number; commission_total: number
}
export interface EquityPoint {
  time: number; equity: number; return_pct: number; drawdown_pct: number; cash: number; position_count: number
}
export interface BenchmarkCurve {
  symbol: string; points: Array<{ time: number; equity: number; return_pct: number }>; total_return_pct: number
}
export interface BacktestOrderRecord {
  order_id: string; symbol: string; sector: string | null; side: 'BUY' | 'SELL'
  signal_time: number; fill_time: number; fill_price: number; shares: number; notional: number
  fee: number; realized_pnl: number | null; realized_pnl_pct: number | null
  win_probability: number | null; exit_reason: string | null; explanation: DecisionExplanation
}
export interface BacktestRunResult {
  run_id: string; model_version: string; model_name: string; symbols: string[]
  initial_capital: number; start_date: string; end_date: string; execution_interval: '5m' | '15m'
  pure_zero_fee: boolean; metrics: BacktestMetrics; equity_curve: EquityPoint[]
  benchmarks: BenchmarkCurve[]; orders: BacktestOrderRecord[]
  evidence?: {
    schema_version?: number; run_id?: string; model_version?: string
    weights_sha256?: string | null; params_sha256?: string; window_note?: string | null
    data_digest?: { sha256?: string; symbols?: number; rows?: number }
    causality_audit?: { status?: string; checked_points?: number; message?: string }
  } | null
  created_at: string
}
export interface BacktestRunSummary {
  run_id: string; model_version: string; model_name: string; symbols: string[]
  initial_capital: number; start_date: string; end_date: string; execution_interval: '5m' | '15m'
  pure_zero_fee: boolean; metrics: BacktestMetrics; created_at: string
}
export interface LivePositionRecord {
  symbol: string; sector: string | null; shares: number; avg_cost: number; current_price: number
  market_value: number; unrealized_pnl: number; unrealized_pnl_pct: number
  stop_loss_price: number; take_profit_price: number | null; dist_to_stop_pct: number
  strategy_id: string; opened_at: number
}
export interface LiveOrderRecord {
  order_id: string; session_id: string; symbol: string; side: 'BUY' | 'SELL'
  fill_time: number; fill_price: number; shares: number; notional: number; fee: number
  realized_pnl: number | null; exit_reason: string | null; win_probability: number | null
  explanation: DecisionExplanation
}
export interface LiveSignalRecord {
  signal_id: string; session_id: string; symbol: string; timestamp: number
  action: 'BUY_EXECUTED' | 'SELL_EXECUTED' | 'WATCH' | 'REJECTED'
  strategy_id: string; strategy_name: string; rule_score: number; win_probability: number | null
  price: number; summary_cn: string; explanation: DecisionExplanation | null
}
export interface LivePortfolioSnapshot {
  session_id: string; status: 'running' | 'paused'; model_version: string
  execution_interval: '5m' | '15m'; notify_ras: boolean; pure_zero_fee: boolean; hsbc_isolated: boolean
  initial_capital: number; cash: number; market_value: number; total_equity: number
  total_pnl: number; total_pnl_pct: number; realized_pnl: number; unrealized_pnl: number
  last_scan_at: string | null; symbols: string[]; positions: LivePositionRecord[]
  recent_orders: LiveOrderRecord[]; recent_signals: LiveSignalRecord[]
  weights_sha256?: string | null; halt_reason?: string | null; snapshot_frozen_at?: string | null
}
export interface WarehouseCoverageItem {
  symbol: string; interval: Interval; source: string; bar_count: number
  min_date: string | null; max_date: string | null; updated_at: string
}

export type ReplayPoolPreset = 'core13' | 'core14' | 'all25' | 'custom'
export type ReplayOffensiveRuleId = 'boll_rsi_resonance' | 'platform_breakout'

export interface ReplayStrategyRuleSpec {
  rule_id: string; role: string; name: string; version: string; interval: string
  summary: string; params: Record<string, string | number | boolean>
}
export interface ReplayStrategySpec {
  name: string; version: string; model_included: boolean
  execution_model: string; exit_policy: string
  rules: ReplayStrategyRuleSpec[]
}
export interface ReplayPoolItem {
  id: ReplayPoolPreset; label: string; description: string; symbols: string[]
}
export interface RuleReplayMeta {
  warehouse_exists: boolean; warehouse_path: string
  min_date: string | null; max_date: string | null
  default_start_date: string; default_end_date: string
  available_symbols_count: number
  pools: ReplayPoolItem[]
  stored_rules: Array<{ rule_id: string; rule_name: string; stored: boolean; enabled: boolean; scope: string | null }>
  strategy_spec: ReplayStrategySpec
}
export interface RuleReplayRequest {
  pool: ReplayPoolPreset; symbols?: string[]; start_date?: string; end_date?: string
  fee_bps?: number; max_slots?: number; enabled_rules?: ReplayOffensiveRuleId[]
  include_defense_guard?: boolean; include_event_guard?: boolean
}
export interface ReplayTrade {
  trade_id: string; symbol: string; rule_id: ReplayOffensiveRuleId; rule_name: string
  signal_time: number; signal_date: string; entry_time: number; entry_date: string; entry_price: number
  exit_time: number; exit_date: string; exit_price: number
  exit_reason: string; exit_reason_label: string
  bars_held: number; holding_days: number
  gross_pnl_pct: number; fee_pct: number; net_pnl_pct: number
  is_win: boolean; is_open_at_end: boolean
  hard_stop: number; target_line: number; final_exit_line: number
  mfe_pct: number; mae_pct: number; gap_slippage_pct: number; activated: boolean
  daily_trend_bull: boolean | null; qqq_bull: boolean | null
  box_high: number | null; box_low: number | null; vol_ratio: number | null; change_pct: number | null
  defense_warnings: string[]; event_warnings: string[]; portfolio_accepted: boolean
  attribution_code: string; attribution_label: string; attribution_detail: string
}
export interface ReplayTimelineEvent {
  event_id: string; symbol: string; time: number; date_label: string
  event_type: 'ENTRY' | 'EXIT_WIN' | 'EXIT_LOSS' | 'DEFENSE_WARN' | 'EVENT_WARN'
  rule_id: string; rule_name: string; price: number | null
  title: string; detail: string; pnl_pct: number | null; trade_id: string | null
  severity: 'info' | 'win' | 'loss' | 'warn'
}
export interface ReplayAttributionItem {
  code: string; label: string; count: number; share_pct: number
  avg_pnl_pct: number; total_pnl_pct: number; detail: string
}
export interface ReplayRuleStats {
  rule_id: string; rule_name: string; trade_count: number; win_count: number; loss_count: number
  win_rate_pct: number; profit_factor: number | null; avg_pnl_pct: number
  total_simple_pnl_pct: number; avg_win_pct: number; avg_loss_pct: number
  avg_holding_days: number; max_win_pct: number | null; max_loss_pct: number | null
}
export interface ReplaySymbolStats {
  symbol: string; trade_count: number; win_count: number; loss_count: number
  boll_count: number; breakout_count: number; win_rate_pct: number
  profit_factor: number | null; avg_pnl_pct: number; total_simple_pnl_pct: number
  max_win_pct: number | null; max_loss_pct: number | null
  defense_warn_count: number; event_warn_count: number
}
export interface ReplayMonthlyStats {
  month: string; trade_count: number; win_count: number; loss_count: number
  win_rate_pct: number; avg_pnl_pct: number; total_simple_pnl_pct: number
}
export interface ReplayEquityPoint {
  time: number; date: string; equity: number; return_pct: number; drawdown_pct: number; active_slots: number
}
export interface ReplayBenchmarkPoint {
  time: number; date: string; return_pct: number
}
export interface ReplaySummary {
  total_trades: number; win_count: number; loss_count: number
  open_at_end_count: number; overlapped_signal_count: number
  months_covered: number; monthly_frequency: number
  win_rate_pct: number; profit_factor: number | null; payoff_ratio: number | null
  avg_pnl_pct: number; avg_win_pct: number; avg_loss_pct: number
  total_simple_pnl_pct: number; max_win_pct: number | null; max_loss_pct: number | null
  avg_holding_days: number; portfolio_accepted_trades: number; portfolio_skipped_trades: number
  portfolio_total_return_pct: number; portfolio_max_drawdown_pct: number
  benchmark_return_pct: number; benchmark_symbol: string
  rule_breakdown: ReplayRuleStats[]
  exit_reason_breakdown: Array<{ exit_reason: string; label: string; count: number; share_pct: number; avg_pnl_pct: number; min_pnl_pct: number; max_pnl_pct: number }>
  win_attribution_breakdown: ReplayAttributionItem[]
  loss_attribution_breakdown: ReplayAttributionItem[]
  monthly_breakdown: ReplayMonthlyStats[]
}
export interface RuleReplayResult {
  strategy_spec: ReplayStrategySpec; pool: ReplayPoolPreset; symbols: string[]
  start_date: string; end_date: string; fee_bps: number; max_slots: number
  enabled_rules: ReplayOffensiveRuleId[]; include_defense_guard: boolean; include_event_guard: boolean
  summary: ReplaySummary; symbol_stats: ReplaySymbolStats[]
  equity_curve: ReplayEquityPoint[]; benchmark_curve: ReplayBenchmarkPoint[]
  trades: ReplayTrade[]; events: ReplayTimelineEvent[]; warnings: string[]
}
export interface RuleReplayKlineResult {
  symbol: string; interval: '1h' | '1d'; start_date: string; end_date: string
  bars: Array<{ time: number; open: number; high: number; low: number; close: number; volume: number }>
  indicators: Record<string, Array<{ time: number; value: number }>>
}

export interface ConnorsExitLegProfile {
  label: string
  scene: string
  color: string
  status: 'watching' | 'activated' | 'triggered'
  ref_price: number | null
  dist_pct: number | null
  trigger_date: string | null
  trigger_time: number | null
  trigger_price: number | null
  est_pnl_pct: number | null
  current_rsi2?: number | null
  target_rsi2?: number
  activated?: boolean
  peak_high?: number | null
  trail_drawdown_pct?: number
}

export interface ConnorsExitMonitorItem {
  symbol: string
  interval: '1d'
  source: Source
  signal_date: string
  signal_time: number
  signal_rsi2: number
  as_of_date: string
  closed_ts: number
  entry_status: 'pending_next_open' | 'tracking'
  virtual_entry_date: string | null
  virtual_entry_price: number
  current_price: number
  current_rsi2: number | null
  sma_trend_period: number
  sma_trend: number
  sma5: number | null
  prev_high: number
  bars_held: number
  unrealized_pnl_pct: number
  is_signal_bar: boolean
  is_active: boolean
  just_triggered_legs: string[]
  exit_profiles: Record<string, ConnorsExitLegProfile>
  overlay: Record<string, unknown>
  disclaimer: string
}

export interface ConnorsExitMonitorResponse {
  rule_enabled: boolean
  notify_ras: boolean
  exit_ras_notify: boolean
  items: ConnorsExitMonitorItem[]
}

export async function api<T>(path: string, method = 'GET', body?: object, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method, signal, headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    throw new Error(typeof error?.detail === 'string' ? error.detail : error?.detail?.[0]?.msg ?? `请求失败 (${response.status})`)
  }
  return response.status === 204 ? undefined as T : response.json()
}
export const sourceNames: Record<Source, string> = { alpaca: 'Alpaca 实时', yahoo: 'Yahoo 实时', finnhub: 'Finnhub 实时', mock: 'Mock 模拟', local: '本地规则' }
export const timeZones: Record<TimeZoneMode, { zone: string; label: string; short: string }> = {
  et: { zone: 'America/New_York', label: '北美时间', short: 'ET' },
  cn: { zone: 'Asia/Shanghai', label: '北京时间', short: 'BJT' },
}
export const fmt = (value?: number | null, digits = 2) => value == null ? '—' : value.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
export const signed = (value?: number | null, suffix = '') => value == null ? '—' : `${value > 0 ? '+' : ''}${fmt(value)}${suffix}`
export const trend = (value?: number | null) => value == null || value === 0 ? 'text-slate-400' : value > 0 ? 'rise' : 'fall'
export const errorText = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试'
