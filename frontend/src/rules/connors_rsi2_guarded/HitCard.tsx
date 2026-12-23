import { fmt, type ConnorsExitLegProfile } from '../../api'
import { HitHeading } from '../registry'
import type { RuleHitProps } from '../types'

const LEG_ORDER = ['prev_high', 'rsi70', 'trail5'] as const
const STATUS_LABEL: Record<string, string> = {
  watching: '观察中',
  activated: '追踪中',
  triggered: '已触发',
}

function asNum(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function legBadgeClass(status: string): string {
  if (status === 'triggered') return 'border-emerald-400/40 bg-emerald-500/15 text-emerald-200'
  if (status === 'activated') return 'border-sky-400/40 bg-sky-500/15 text-sky-200'
  return 'border-white/15 bg-white/[0.05] text-slate-300'
}

export default function HitCard(props: RuleHitProps) {
  const d = props.hit.details
  const signalType = String(d.signal_type ?? '')
  const isEntry = signalType === 'entry_long'
  const ref = asNum(d.reference_price)
  const rsi2 = asNum(d.rsi2)
  const barsHeld = asNum(d.bars_held)
  const virtualEntry = asNum(d.virtual_entry_price)
  const profiles = (d.exit_profiles && typeof d.exit_profiles === 'object'
    ? d.exit_profiles
    : null) as Record<string, ConnorsExitLegProfile> | null
  const justLegs = Array.isArray(d.just_triggered_legs) ? d.just_triggered_legs.map(String) : []

  return (
    <article className="panel space-y-2.5 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <HitHeading {...props} />
        <span className={`rounded-full border px-2 py-0.5 text-xs ${
          isEntry
            ? 'border-emerald-400/35 bg-emerald-400/15 text-emerald-200'
            : 'border-amber-400/35 bg-amber-400/15 text-amber-200'
        }`}>
          {isEntry ? '低吸观察' : '三档离场触发'}
        </span>
      </div>

      <div className="flex flex-wrap gap-2 text-xs">
        {ref !== null && (
          <span className="rounded-lg border border-white/10 bg-white/[0.04] px-2 py-0.5 font-mono">
            参考收盘 {fmt(ref)}
          </span>
        )}
        {rsi2 !== null && (
          <span className="rounded-lg border border-[#beb3ff]/25 bg-[#beb3ff]/10 px-2 py-0.5 font-mono text-[#ddd6ff]">
            RSI(2) {rsi2.toFixed(1)}
          </span>
        )}
        {virtualEntry !== null && !isEntry && (
          <span className="rounded-lg border border-sky-400/25 bg-sky-400/10 px-2 py-0.5 font-mono text-sky-200">
            虚拟入场 {fmt(virtualEntry)}
          </span>
        )}
        {barsHeld !== null && barsHeld > 0 && (
          <span className="rounded-lg border border-white/10 bg-white/[0.04] px-2 py-0.5 font-mono text-slate-300">
            已观察 {barsHeld}d
          </span>
        )}
        {d.zhixing_bull_checked === true && (
          <span className="rounded-lg border border-emerald-400/30 bg-emerald-400/10 px-2 py-0.5 text-emerald-200">
            知行多头 ✓
          </span>
        )}
        {d.qqq_bull_checked === true && (
          <span className="rounded-lg border border-emerald-400/30 bg-emerald-400/10 px-2 py-0.5 text-emerald-200">
            QQQ&gt;MA50 ✓
          </span>
        )}
      </div>

      {profiles && (
        <div className="grid gap-2 sm:grid-cols-3">
          {LEG_ORDER.map(key => {
            const leg = profiles[key]
            if (!leg) return null
            const isJust = justLegs.includes(key)
            return (
              <div
                key={key}
                className={`rounded-lg border p-2 text-xs ${
                  isJust ? 'border-amber-400/50 bg-amber-400/[0.08]' : 'border-white/[0.08] bg-white/[0.02]'
                }`}
              >
                <div className="flex items-center justify-between gap-1.5">
                  <span className="flex items-center gap-1.5 font-medium text-slate-100">
                    <span className="h-2 w-2 rounded-full" style={{ backgroundColor: leg.color }} />
                    {leg.label.split(' · ')[0]}
                  </span>
                  <span className={`rounded-full border px-1.5 py-0.5 text-[10px] ${legBadgeClass(leg.status)}`}>
                    {STATUS_LABEL[leg.status] ?? leg.status}
                  </span>
                </div>
                <div className="mt-1 font-mono text-slate-300">
                  {leg.status === 'triggered' && leg.trigger_price !== null
                    ? `触发 ${fmt(leg.trigger_price)}`
                    : leg.ref_price !== null
                      ? `参考 ${fmt(leg.ref_price)}`
                      : '参考 —'}
                </div>
                <div className="mt-0.5 flex items-center justify-between text-[11px] text-slate-400">
                  <span>{leg.scene}</span>
                  {leg.est_pnl_pct !== null && (
                    <span className={`font-mono ${leg.est_pnl_pct >= 0 ? 'rise' : 'fall'}`}>
                      {leg.est_pnl_pct > 0 ? '+' : ''}{leg.est_pnl_pct.toFixed(2)}%
                    </span>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {typeof d.disclaimer === 'string' && (
        <p className="text-[11px] leading-relaxed text-slate-400">{d.disclaimer}</p>
      )}
    </article>
  )
}
