export type Source = 'yahoo' | 'finnhub' | 'mock'
export type Interval = '1m' | '5m' | '15m' | '1h' | '1d'
export interface Settings {
  proxy_url: string; finnhub_api_key: string; data_source: 'auto' | Source;
  refresh_interval_sec: number; color_scheme: 'us' | 'cn'; hsbc_commission_min: number;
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
export interface AlertDraft { symbol: string; condition: 'above' | 'below'; target_price: number; note: string }
export interface AlertItem extends AlertDraft { id: number; triggered: boolean; created_at: string }
export interface AlertEvent { alert: AlertItem; quote: Quote }
export interface QuoteUpdate { quotes: Quote[]; alerts: AlertEvent[] }
export interface PlanDraft {
  symbol: string; side: 'BUY' | 'SELL'; order_type: 'LIMIT' | 'MARKET'; price: number; shares: number;
  stop_loss: number | null; take_profit: number | null; note: string;
}
export interface Plan extends PlanDraft { id: number; created_at: string }
export interface ProxyResult { ok: boolean; latency_ms: number; message: string }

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
export const sourceNames: Record<Source, string> = { yahoo: 'Yahoo 实时', finnhub: 'Finnhub 实时', mock: 'Mock 模拟' }
export const fmt = (value?: number | null, digits = 2) => value == null ? '—' : value.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
export const signed = (value?: number | null, suffix = '') => value == null ? '—' : `${value > 0 ? '+' : ''}${fmt(value)}${suffix}`
export const trend = (value?: number | null) => value == null || value === 0 ? 'text-slate-400' : value > 0 ? 'rise' : 'fall'
export const errorText = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试'
