import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, Radar, RefreshCw, SlidersHorizontal } from 'lucide-react'
import {
  api,
  fmt,
  signed,
  type ConnorsExitLegProfile,
  type ConnorsExitMonitorItem,
  type ConnorsExitMonitorResponse,
} from '../api'
import type { WatchRuleEvent, WatchRuleHit } from '../rules/types'

const LEG_ORDER = ['prev_high', 'rsi70', 'trail5'] as const
const STATUS_LABELS: Record<string, string> = {
  watching: '观察中',
  activated: '追踪中',
  triggered: '已触发',
}

function buildSignature(items: ConnorsExitMonitorItem[]): string {
  return items
    .map(item => {
      const states = LEG_ORDER.map(k => {
        const leg = item.exit_profiles[k]
        return `${k}:${leg?.status ?? '-'}:${leg?.trigger_date ?? ''}`
      }).join(',')
      return `${item.symbol}@${item.signal_date}[${states}]`
    })
    .sort()
    .join('|')
}

function toOverlayHit(item: ConnorsExitMonitorItem): WatchRuleHit {
  const just = item.just_triggered_legs.length > 0
  return {
    rule_id: 'connors_rsi2_guarded',
    version: '1.1.0',
    symbol: item.symbol,
    interval: '1d',
    source: item.source,
    closed_ts: item.closed_ts,
    title: just
      ? `Connors RSI-2 离场触发 · ${item.just_triggered_legs.join('/')}`
      : `Connors RSI-2 三档观察 · RSI2=${item.signal_rsi2.toFixed(1)}`,
    stage: item.is_signal_bar ? 'confirmed' : 'preview',
    risk_valid: null,
    details: {
      signal_type: item.is_signal_bar ? 'entry_long' : 'exit_monitor',
      reference_price: item.current_price,
      virtual_entry_price: item.virtual_entry_price,
      bars_held: item.bars_held,
      exit_profiles: item.exit_profiles,
      just_triggered_legs: item.just_triggered_legs,
      overlay: item.overlay,
      disclaimer: item.disclaimer,
    },
  }
}

function maskPrice(privacyMode: boolean, value: number | null | undefined): string {
  if (privacyMode) return '•••'
  return fmt(value)
}

function legStatusBadge(status: ConnorsExitLegProfile['status']): string {
  if (status === 'triggered') return 'border-emerald-400/40 bg-emerald-500/15 text-emerald-300'
  if (status === 'activated') return 'border-sky-400/40 bg-sky-500/15 text-sky-300'
  return 'border-white/15 bg-white/[0.04] text-slate-300'
}

export default memo(function ConnorsExitAlertPanel({
  selectedSymbol,
  privacyMode,
  ruleEvents,
  onSelectSymbol,
  onInspectHit,
  onOpenRules,
}: {
  selectedSymbol: string
  privacyMode: boolean
  ruleEvents: WatchRuleEvent[]
  onSelectSymbol: (symbol: string) => void
  onInspectHit: (hit: WatchRuleHit) => void
  onOpenRules: () => void
}) {
  const [data, setData] = useState<ConnorsExitMonitorResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [scope, setScope] = useState<'all' | 'current'>('all')
  // 默认折叠；有消息且签名未被用户手动收起时自动展开
  const [expanded, setExpanded] = useState(false)
  const dismissedSigRef = useRef<string>('')
  const lastEventStampRef = useRef<string>('')

  const refresh = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    try {
      const res = await api<ConnorsExitMonitorResponse>('/watch-rules/connors-exit-monitor', 'GET', undefined, signal)
      if (!signal?.aborted) {
        setData(res)
        setError('')
      }
    } catch (err) {
      if (!signal?.aborted) {
        setError(err instanceof Error ? err.message : '拉取三档离场监控失败')
      }
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  // 初始拉取 + 每 60 秒只读刷新
  useEffect(() => {
    const controller = new AbortController()
    void refresh(controller.signal)
    const timer = window.setInterval(() => { void refresh() }, 60_000)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [refresh])

  // 收到 connors_rsi2_guarded 新规则事件时立即同步刷新
  const latestConnorsEventStamp = useMemo(() => {
    const hit = ruleEvents.find(ev => ev.hit.rule_id === 'connors_rsi2_guarded')
    return hit ? `${hit.hit.symbol}:${hit.hit.closed_ts}:${hit.hit.stage}:${hit.triggered_at}` : ''
  }, [ruleEvents])

  useEffect(() => {
    if (!latestConnorsEventStamp || latestConnorsEventStamp === lastEventStampRef.current) return
    lastEventStampRef.current = latestConnorsEventStamp
    void refresh()
  }, [latestConnorsEventStamp, refresh])

  const allItems = data?.items ?? []
  const sig = useMemo(() => buildSignature(allItems), [allItems])

  // 自动展开规则：默认折叠；一旦有活跃/新消息且签名与上次手动收起不同，自动展开
  useEffect(() => {
    if (allItems.length === 0) {
      setExpanded(false)
      return
    }
    if (sig && sig !== dismissedSigRef.current) {
      setExpanded(true)
    }
  }, [allItems.length, sig])

  const toggleExpanded = useCallback(() => {
    setExpanded(prev => {
      const next = !prev
      if (!next) {
        dismissedSigRef.current = sig
      } else {
        dismissedSigRef.current = ''
      }
      return next
    })
  }, [sig])

  const visibleItems = useMemo(
    () => (scope === 'current' ? allItems.filter(item => item.symbol === selectedSymbol) : allItems),
    [allItems, scope, selectedSymbol],
  )
  const triggeredCount = useMemo(
    () => allItems.filter(item => item.just_triggered_legs.length > 0).length,
    [allItems],
  )

  return (
    <section className="panel overflow-hidden" aria-label="Connors RSI-2 三档离场提醒">
      <div className="panel-title flex-wrap gap-2">
        <button
          type="button"
          className="flex items-center gap-1.5 text-left hover:text-[#ece8ff]"
          aria-expanded={expanded}
          onClick={toggleExpanded}
          title={expanded ? '折叠提醒窗口' : '展开提醒窗口'}
        >
          {expanded ? <ChevronDown size={15} className="shrink-0 text-slate-300" /> : <ChevronRight size={15} className="shrink-0 text-slate-300" />}
          <Radar size={15} className="shrink-0 text-amber-300" />
          <span>Connors RSI-2 三档离场提醒</span>
        </button>
        <span className="pending-count">{allItems.length}</span>
        {triggeredCount > 0 && (
          <span className="rounded-full border border-amber-400/45 bg-amber-500/20 px-2 py-0.5 text-[11px] font-medium text-amber-200">
            当日触发 {triggeredCount}
          </span>
        )}
        <span className="rounded-full border border-white/10 bg-white/[0.04] px-2 py-0.5 text-[10.5px] text-slate-400">
          虚拟观察 · 不自动下单
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {expanded && (
            <div className="chart-segments" role="group" aria-label="Connors 提醒筛选">
              <button type="button" aria-pressed={scope === 'all'} onClick={() => setScope('all')}>全部</button>
              <button type="button" aria-pressed={scope === 'current'} onClick={() => setScope('current')}>仅 {selectedSymbol}</button>
            </div>
          )}
          <button
            type="button"
            className="icon"
            aria-label="刷新 Connors 三档离场提醒"
            title="刷新 Connors 三档离场提醒"
            disabled={loading}
            onClick={() => void refresh()}
          >
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          </button>
          <button type="button" className="button !py-1 text-xs" onClick={onOpenRules}>
            <SlidersHorizontal size={13} /> 规则配置
          </button>
        </div>
      </div>

      {!expanded ? null : error ? (
        <p className="px-4 py-3 text-xs text-rose-300">{error}</p>
      ) : visibleItems.length === 0 ? (
        <p className="muted px-4 py-3 text-xs">
          {scope === 'current'
            ? `${selectedSymbol} 当前无活跃 Connors RSI-2 观察单。`
            : data?.rule_enabled === false
              ? '当前无可展示观察单（规则默认关闭实时推送，开启后触发将同步推送 Ras）。'
              : '暂无活跃 Connors RSI-2 观察单 · 收盘触发买点后将自动展开并并行追踪三档离场参考。'}
        </p>
      ) : (
        <div className="divide-y divide-white/[0.06]">
          {visibleItems.map(item => {
            const pnlClass = item.unrealized_pnl_pct >= 0 ? 'rise' : 'fall'
            return (
              <div key={`${item.symbol}:${item.signal_date}`} className="space-y-2.5 px-4 py-3 text-xs">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                  <button
                    type="button"
                    className="font-mono text-sm font-semibold text-slate-100 hover:text-[#beb3ff]"
                    onClick={() => onSelectSymbol(item.symbol)}
                  >
                    {item.symbol}
                  </button>
                  <span className="rounded-md border border-[#beb3ff]/30 bg-[#594796]/20 px-1.5 py-0.5 font-mono text-[11px] text-[#e4ddff]">
                    信号 {item.signal_date.slice(5)} · RSI2={item.signal_rsi2.toFixed(1)}
                  </span>
                  <span className="font-mono text-slate-300">
                    {item.entry_status === 'pending_next_open'
                      ? `待次日开盘 · 参考 ${maskPrice(privacyMode, item.virtual_entry_price)}`
                      : `虚拟入场 ${maskPrice(privacyMode, item.virtual_entry_price)} (${item.bars_held}d)`}
                  </span>
                  <span className="font-mono text-slate-300">
                    现收 {maskPrice(privacyMode, item.current_price)}
                  </span>
                  <span className={`font-mono font-medium ${pnlClass}`}>
                    {signed(item.unrealized_pnl_pct, '%')}
                  </span>
                  <button
                    type="button"
                    className="button ml-auto !py-1 text-xs"
                    onClick={() => onInspectHit(toOverlayHit(item))}
                  >
                    图上查看
                  </button>
                </div>

                <div className="grid gap-2 sm:grid-cols-3">
                  {LEG_ORDER.map(key => {
                    const leg = item.exit_profiles[key]
                    if (!leg) return null
                    const isJust = item.just_triggered_legs.includes(key)
                    return (
                      <div
                        key={key}
                        className={`rounded-lg border p-2.5 transition-colors ${
                          isJust
                            ? 'border-amber-400/55 bg-amber-500/[0.09]'
                            : 'border-white/[0.08] bg-white/[0.02]'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="flex items-center gap-1.5 font-medium text-slate-100">
                            <span className="h-2 w-2 rounded-full" style={{ backgroundColor: leg.color }} />
                            {leg.label}
                          </span>
                          <span className={`rounded-full border px-1.5 py-0.5 text-[10px] ${legStatusBadge(leg.status)}`}>
                            {STATUS_LABELS[leg.status] ?? leg.status}
                          </span>
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-baseline justify-between gap-1 font-mono">
                          <span className="text-slate-200">
                            {leg.status === 'triggered'
                              ? `触发 ${maskPrice(privacyMode, leg.trigger_price)}`
                              : leg.ref_price !== null
                                ? `参考 ${maskPrice(privacyMode, leg.ref_price)}`
                                : '参考 —'}
                          </span>
                          {leg.status === 'triggered' && leg.est_pnl_pct !== null ? (
                            <span className={leg.est_pnl_pct >= 0 ? 'rise' : 'fall'}>
                              {signed(leg.est_pnl_pct, '%')}
                            </span>
                          ) : leg.dist_pct !== null ? (
                            <span className="text-slate-400">
                              距现 {signed(leg.dist_pct, '%')}
                            </span>
                          ) : null}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center justify-between gap-1 text-[10.5px] text-slate-400">
                          <span>{leg.scene}</span>
                          {key === 'rsi70' && leg.current_rsi2 !== null && leg.current_rsi2 !== undefined && (
                            <span className="font-mono">当前 RSI2 {leg.current_rsi2.toFixed(1)}</span>
                          )}
                          {key === 'trail5' && leg.peak_high !== null && leg.peak_high !== undefined && (
                            <span className="font-mono">峰值 {maskPrice(privacyMode, leg.peak_high)}</span>
                          )}
                          {leg.status === 'triggered' && leg.trigger_date && (
                            <span className="font-mono">{leg.trigger_date.slice(5)}</span>
                          )}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
})
