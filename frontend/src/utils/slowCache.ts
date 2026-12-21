/**
 * 原生轻量白名单慢变缓存（零重型依赖）。
 * 仅允许缓存慢变元数据（设置、自选清单、规则定义、模型列表），
 * 严禁写入实时报价、K 线、持仓、告警或模拟盘实时状态，杜绝陈旧价格误导。
 */

const PREFIX = 'us_screener_slow_v1:'
const TTL_MS = 24 * 60 * 60 * 1000

const ALLOWLIST = new Set([
  'settings',
  'watchlist',
  'watch_rules_list',
  'quant_models',
] as const)

export type SlowCacheKey = 'settings' | 'watchlist' | 'watch_rules_list' | 'quant_models'

interface CacheEnvelope<T> {
  savedAt: number
  data: T
}

export function readSlowCache<T>(key: SlowCacheKey): T | null {
  if (!ALLOWLIST.has(key)) return null
  try {
    const raw = localStorage.getItem(PREFIX + key)
    if (!raw) return null
    const parsed = JSON.parse(raw) as CacheEnvelope<T>
    if (!parsed || typeof parsed.savedAt !== 'number' || Date.now() - parsed.savedAt > TTL_MS) {
      localStorage.removeItem(PREFIX + key)
      return null
    }
    return parsed.data
  } catch {
    return null
  }
}

export function writeSlowCache<T>(key: SlowCacheKey, data: T): void {
  if (!ALLOWLIST.has(key)) return
  try {
    const envelope: CacheEnvelope<T> = { savedAt: Date.now(), data }
    localStorage.setItem(PREFIX + key, JSON.stringify(envelope))
  } catch {
    // 存储配额不足或无痕模式时静默跳过。
  }
}
