import { memo, useMemo, useState } from 'react'
import { BellRing, RefreshCw, SlidersHorizontal } from 'lucide-react'
import { fmt, timeZones, type TimeZoneMode } from '../api'
import type { WatchRuleEvent, WatchRuleHit } from '../rules/types'

const eventTimes = {
  et: new Intl.DateTimeFormat('zh-CN', { timeZone: timeZones.et.zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
  cn: new Intl.DateTimeFormat('zh-CN', { timeZone: timeZones.cn.zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
}

function formatTriggerTime(iso: string, timeZone: TimeZoneMode): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return eventTimes[timeZone].format(d)
}

function ruleEventKey(e: WatchRuleEvent): string {
  const h = e.hit
  return `${h.rule_id}:${h.symbol}:${h.interval}:${h.version}:${h.closed_ts}:${h.stage}`
}

export default memo(function RuleAlertsPanel({
  events,
  ruleNames,
  selectedSymbol,
  timeZone,
  unreadCount,
  refreshing = false,
  onRefresh,
  onSelectSymbol,
  onInspectHit,
  onOpenRules,
  onClearUnread,
}: {
  events: WatchRuleEvent[]
  ruleNames: Record<string, string>
  selectedSymbol: string
  timeZone: TimeZoneMode
  unreadCount: number
  refreshing?: boolean
  onRefresh: () => void
  onSelectSymbol: (symbol: string) => void
  onInspectHit: (hit: WatchRuleHit) => void
  onOpenRules: () => void
  onClearUnread?: () => void
}) {
  const [scope, setScope] = useState<'all' | 'current'>('all')

  const visibleEvents = useMemo(() => {
    const dedup = new Map<string, WatchRuleEvent>()
    for (const ev of events) {
      const key = ruleEventKey(ev)
      const prev = dedup.get(key)
      if (!prev || new Date(ev.triggered_at).getTime() > new Date(prev.triggered_at).getTime()) {
        dedup.set(key, ev)
      }
    }
    const sorted = Array.from(dedup.values()).sort(
      (a, b) => new Date(b.triggered_at).getTime() - new Date(a.triggered_at).getTime(),
    )
    const filtered = scope === 'current'
      ? sorted.filter(e => e.hit.symbol === selectedSymbol)
      : sorted
    return filtered.slice(0, 20)
  }, [events, scope, selectedSymbol])

  return (
    <section className="panel overflow-hidden" aria-label="规则触发提示">
      <div className="panel-title flex-wrap gap-2">
        <BellRing size={16} className="shrink-0 text-[#beb3ff]" />
        <span>规则触发提示</span>
        <span className="pending-count">{visibleEvents.length}</span>
        {unreadCount > 0 && (
          <button
            type="button"
            className="rounded-full border border-[#beb3ff]/50 bg-[#594796]/35 px-2 py-0.5 text-[11px] font-medium text-[#ece8ff]"
            title="点击标记已读"
            onClick={onClearUnread}
          >
            新增 {unreadCount}
          </button>
        )}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <div className="chart-segments" role="group" aria-label="规则提示筛选">
            <button type="button" aria-pressed={scope === 'all'} onClick={() => setScope('all')}>全部</button>
            <button type="button" aria-pressed={scope === 'current'} onClick={() => setScope('current')}>仅 {selectedSymbol}</button>
          </div>
          <button
            type="button"
            className="icon"
            aria-label="刷新规则触发提示"
            title="刷新规则触发提示"
            disabled={refreshing}
            onClick={onRefresh}
          >
            <RefreshCw size={14} className={refreshing ? 'animate-spin' : ''} />
          </button>
          <button
            type="button"
            className="button !py-1 text-xs"
            onClick={onOpenRules}
          >
            <SlidersHorizontal size={13} /> 规则配置
          </button>
        </div>
      </div>

      {visibleEvents.length === 0 ? (
        <p className="muted px-4 py-3 text-xs">
          {scope === 'current'
            ? `${selectedSymbol} 暂无规则触发记录。`
            : '暂无规则触发记录 · 已启用的看盘规则将在收盘后自动扫描提示。'}
        </p>
      ) : (
        <ul className="max-h-64 divide-y divide-white/[0.06] overflow-y-auto">
          {visibleEvents.map(ev => {
            const { hit } = ev
            const refPrice = hit.details?.reference_price
            const hasRef = typeof refPrice === 'number' && Number.isFinite(refPrice)
            const ruleLabel = ruleNames[hit.rule_id] ?? hit.rule_id
            const canOverlay = hit.source !== 'local'
            return (
              <li
                key={ruleEventKey(ev)}
                className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-4 py-2.5 text-xs transition-colors hover:bg-white/[0.02]"
              >
                <button
                  type="button"
                  className="font-mono text-sm font-semibold text-slate-100 hover:text-[#beb3ff]"
                  onClick={() => onSelectSymbol(hit.symbol)}
                >
                  {hit.symbol}
                </button>
                <span className="rounded-md border border-[#beb3ff]/35 bg-[#594796]/25 px-1.5 py-0.5 text-[11px] font-medium text-[#e4ddff]">
                  {ruleLabel} · {hit.interval}
                </span>
                <span className={`rounded-md border px-1.5 py-0.5 text-[10.5px] ${hit.stage === 'confirmed'
                  ? 'border-emerald-400/35 bg-emerald-500/15 text-emerald-300'
                  : 'border-amber-400/35 bg-amber-500/15 text-amber-300'}`}
                >
                  {hit.stage === 'confirmed' ? '已确认' : '预提醒'}
                </span>
                {hit.risk_valid === false && (
                  <span className="rounded-md border border-rose-400/40 bg-rose-500/15 px-1.5 py-0.5 text-[10.5px] text-rose-300">
                    风险超界
                  </span>
                )}
                <span className="min-w-[140px] flex-1 truncate text-slate-200" title={hit.title}>
                  {hit.title}
                </span>
                {hasRef && (
                  <span className="font-mono text-slate-300">
                    参考 ${fmt(refPrice)}
                  </span>
                )}
                <span className="font-mono text-[11px] text-slate-400">
                  {formatTriggerTime(ev.triggered_at, timeZone)} {timeZones[timeZone].short}
                </span>
                {canOverlay && (
                  <button
                    type="button"
                    className="button !py-1 text-xs"
                    onClick={() => {
                      onInspectHit(hit)
                      onClearUnread?.()
                    }}
                  >
                    图上查看
                  </button>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
})
