import { fmt } from '../../api'
import { HitHeading } from '../registry'
import type { RuleHitProps } from '../types'

export default function HitCard(props: RuleHitProps) {
  const d = props.hit.details
  const zone = d.support_zone as { lo: number; hi: number; touches: number } | undefined
  const pivots = d.pivots as Record<string, { price: number }> | undefined
  const signal = d.signal_bar as { high: number; close: number } | undefined
  const confirm = d.confirm_bar as { close: number } | null | undefined
  return <article className="space-y-2 rounded-lg border border-slate-500/30 p-3">
    <HitHeading {...props} />
    <p className="text-sm">{pivots && Object.entries(pivots).map(([name, p]) => `${name} ${fmt(p.price)}`).join(' · ')}</p>
    <p className="text-sm">{zone && `支撑 ${fmt(zone.lo)}–${fmt(zone.hi)} · ${zone.touches} 个结构点`} · 信号高点 {fmt(signal?.high)} · 确认收盘 {fmt(confirm?.close)}</p>
    <p className="text-sm">参考收盘 {fmt(Number(d.reference_price))} · 参考止损 {fmt(Number(d.stop))} · 参考目标 {fmt(Number(d.target))}</p>
    {props.hit.risk_valid === false && <p className="text-sm text-amber-400">当前参考风险超出 0.3%–6.5%，不要把该提示视为有效入场。</p>}
    <p className="text-xs text-slate-400">{String(d.disclaimer ?? '仅观察参考，不构成自动下单。')}</p>
  </article>
}
