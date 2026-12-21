import { fmt } from '../../api'
import { HitHeading } from '../registry'
import type { RuleHitProps } from '../types'

function asNum(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

export default function HitCard(props: RuleHitProps) {
  const d = props.hit.details
  const signalType = String(d.signal_type ?? '')
  const isExit = signalType.startsWith('exit_')
  const isLong = d.direction === 'long'

  const ref = asNum(d.reference_price)
  const stop = asNum(d.stop)
  const target = asNum(d.target_line)
  const exitLine = asNum(d.exit_line)
  const trailStop = asNum(d.trail_stop)
  const entryPrice = asNum(d.entry_price)
  const extremePrice = asNum(d.extreme_price)
  const pnlPct = asNum(d.pnl_pct)
  const rsi = asNum(d.rsi)
  const prevRsi = asNum(d.prev_rsi)
  const bollLower = asNum(d.boll_lower)
  const bollUpper = asNum(d.boll_upper)
  const retainPct = asNum(d.retain_profit_pct)
  const trailPct = asNum(d.trail_pct)
  const barsHeld = asNum(d.bars_held)
  const activated = d.activated === true
  const dailyTrendChecked = d.daily_trend_checked === true
  const qqqBullChecked = d.qqq_bull_checked === true
  const dailyWhite = asNum(d.daily_white)
  const dailyYellow = asNum(d.daily_yellow)
  const qqqClose = asNum(d.qqq_close)
  const qqqMa50 = asNum(d.qqq_ma50)

  const badgeClass = isExit
    ? (pnlPct ?? 0) >= 0
      ? 'border-emerald-400/35 bg-emerald-400/15 text-emerald-200'
      : 'border-rose-400/35 bg-rose-400/15 text-rose-200'
    : isLong
      ? 'border-emerald-400/35 bg-emerald-400/15 text-emerald-200'
      : 'border-rose-400/35 bg-rose-400/15 text-rose-200'

  const badgeText = isExit
    ? String(d.exit_reason_label ?? (isLong ? '多单离场' : '空单离场'))
    : isLong
      ? '抄底共振'
      : '逃顶警示'

  return (
    <article className="panel space-y-2.5 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <HitHeading {...props} />
        <span className={`rounded-full border px-2 py-0.5 text-xs ${badgeClass}`}>
          {badgeText}
        </span>
      </div>

      {!isExit ? (
        <div className="flex flex-wrap gap-2 text-xs">
          {ref !== null && (
            <span className="rounded-lg border border-white/10 bg-white/[0.04] px-2 py-0.5 font-mono">
              参考收盘 {fmt(ref)}
            </span>
          )}
          {bollLower !== null && (
            <span className="rounded-lg border border-sky-400/25 bg-sky-400/10 px-2 py-0.5 font-mono text-sky-200">
              BOLL下轨 {fmt(bollLower)}
            </span>
          )}
          {bollUpper !== null && (
            <span className="rounded-lg border border-rose-400/25 bg-rose-400/10 px-2 py-0.5 font-mono text-rose-200">
              BOLL上轨 {fmt(bollUpper)}
            </span>
          )}
          {prevRsi !== null && rsi !== null && (
            <span className="rounded-lg border border-[#beb3ff]/25 bg-[#beb3ff]/10 px-2 py-0.5 font-mono text-[#ddd6ff]">
              RSI {prevRsi.toFixed(1)} → {rsi.toFixed(1)}
            </span>
          )}
          {stop !== null && (
            <span className="rounded-lg border border-rose-400/30 bg-rose-400/10 px-2 py-0.5 font-mono text-rose-200">
              {trailStop !== null ? `追踪止损 ${fmt(trailStop)}` : `初始止损 ${fmt(stop)}`}
            </span>
          )}
          {target !== null && (
            <span className="rounded-lg border border-emerald-400/30 bg-emerald-400/10 px-2 py-0.5 font-mono text-emerald-200">
              {d.exit_mode === 'fixed' ? `固定止盈 ${fmt(target)}` : `激活目标 ${fmt(target)}`}
            </span>
          )}
          {trailPct !== null && (
            <span className="rounded-lg border border-amber-400/25 bg-amber-400/10 px-2 py-0.5 font-mono text-amber-200">
              回吐 {trailPct}%
            </span>
          )}
          {retainPct !== null && (
            <span className="rounded-lg border border-emerald-400/25 bg-emerald-400/10 px-2 py-0.5 font-mono text-emerald-200">
              预留利润 {retainPct}%
            </span>
          )}
          {dailyTrendChecked && (
            <span className="rounded-lg border border-emerald-400/35 bg-emerald-400/15 px-2 py-0.5 font-mono text-emerald-200">
              日线知行多头 ✓{dailyWhite !== null && dailyYellow !== null ? ` (白 ${fmt(dailyWhite)} / 黄 ${fmt(dailyYellow)})` : ''}
            </span>
          )}
          {qqqBullChecked && (
            <span className="rounded-lg border border-emerald-400/35 bg-emerald-400/15 px-2 py-0.5 font-mono text-emerald-200">
              QQQ &gt; MA50 ✓{qqqClose !== null && qqqMa50 !== null ? ` (${fmt(qqqClose)} / ${fmt(qqqMa50)})` : ''}
            </span>
          )}
        </div>
      ) : (
        <div className="flex flex-wrap gap-2 text-xs">
          {entryPrice !== null && (
            <span className="rounded-lg border border-sky-400/25 bg-sky-400/10 px-2 py-0.5 font-mono text-sky-200">
              原入场 {fmt(entryPrice)}
            </span>
          )}
          {ref !== null && (
            <span className="rounded-lg border border-white/10 bg-white/[0.04] px-2 py-0.5 font-mono">
              离场参考 {fmt(ref)}
            </span>
          )}
          {pnlPct !== null && (
            <span className={`rounded-lg border px-2 py-0.5 font-mono ${pnlPct >= 0 ? 'border-emerald-400/35 bg-emerald-400/15 text-emerald-200' : 'border-rose-400/35 bg-rose-400/15 text-rose-200'}`}>
              参考波段 {pnlPct >= 0 ? '+' : ''}{pnlPct.toFixed(2)}%
            </span>
          )}
          {extremePrice !== null && (
            <span className="rounded-lg border border-[#beb3ff]/25 bg-[#beb3ff]/10 px-2 py-0.5 font-mono text-[#ddd6ff]">
              {isLong ? `期间最高 ${fmt(extremePrice)}` : `期间最低 ${fmt(extremePrice)}`}
            </span>
          )}
          {exitLine !== null && (
            <span className="rounded-lg border border-amber-400/30 bg-amber-400/10 px-2 py-0.5 font-mono text-amber-200">
              最终离场线 {fmt(exitLine)}
            </span>
          )}
          {barsHeld !== null && (
            <span className="rounded-lg border border-white/10 bg-white/[0.04] px-2 py-0.5 font-mono text-slate-300">
              持仓 {barsHeld} 柱
            </span>
          )}
          {d.exit_mode === 'trailing_3p' && (
            <span className={`rounded-lg border px-2 py-0.5 ${activated ? 'border-emerald-400/25 bg-emerald-400/10 text-emerald-200' : 'border-slate-400/25 bg-slate-400/10 text-slate-300'}`}>
              {activated ? '已激活三参数追踪' : '未达目标线'}
            </span>
          )}
        </div>
      )}

      {props.hit.risk_valid === false && (
        <p className="text-xs text-amber-400">当前止损/回吐幅度超出 0.3%–10.0% 常规参考区间，请谨慎评估。</p>
      )}
      <p className="text-xs text-slate-400">{String(d.disclaimer ?? '仅观察参考，不构成自动下单。')}</p>
    </article>
  )
}
