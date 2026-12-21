import type { ComponentType } from 'react'
import type { Interval, Source } from '../api'

export type RuleValue = string | number | boolean
export interface WatchRuleFieldSpec {
  key: string; label: string; kind: 'number' | 'select' | 'boolean'; default: RuleValue
  options: RuleValue[]; minimum: number | null; maximum: number | null; step: number | null
}
export interface WatchRuleConfig {
  enabled: boolean; notify_ras?: boolean; scope: 'watchlist' | 'positions' | 'all' | 'custom'
  custom_symbols: string[]; cooldown_minutes: number; params: Record<string, RuleValue>
}
export interface WatchRuleItem {
  definition: { id: string; version: string; name: string; description: string; badge: string; default_notify_ras?: boolean; fields: WatchRuleFieldSpec[] }
  config: WatchRuleConfig
}
export interface WatchRuleHit {
  rule_id: string; version: string; symbol: string; interval: Interval; source: Source; closed_ts: number
  title: string; stage: 'confirmed' | 'preview'; risk_valid: boolean | null; details: Record<string, unknown>
}
export interface WatchRuleEvent { hit: WatchRuleHit; triggered_at: string }
export interface WatchRuleScanResult { hits: WatchRuleHit[]; errors: Record<string, string> }
export interface WatchRuleBatchRow { symbol: string; hit_count: number; rule_ids: string[]; hits: WatchRuleHit[] }
export interface WatchRuleBatchScanResult {
  rows: WatchRuleBatchRow[]; total_hits: number; scanned_rules: string[]; scanned_symbols: string[]; errors: Record<string, string>
}
export interface RuleConfigProps { item: WatchRuleItem; draft: WatchRuleConfig; change: (next: WatchRuleConfig) => void }
export interface RuleHitProps { hit: WatchRuleHit; onSelect: (symbol: string) => void; onInspect?: (hit: WatchRuleHit) => void }
export interface WatchRuleModule { ConfigPanel: ComponentType<RuleConfigProps>; HitCard: ComponentType<RuleHitProps> }
