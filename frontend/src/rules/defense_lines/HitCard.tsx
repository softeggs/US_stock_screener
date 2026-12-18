import { fmt } from '../../api'
import { HitHeading } from '../registry'
import type { RuleHitProps } from '../types'
export default function HitCard(props: RuleHitProps) {
  const { white_line: white, yellow_line: yellow, reasons, current_price: price } = props.hit.details
  const n = (v: unknown) => typeof v === 'number' ? fmt(v) : '—'
  return <article className="space-y-2 rounded-lg border border-slate-500/30 p-3"><HitHeading {...props} /><p className="text-sm">收盘 {n(price)} · 白线 {n(white)} · 黄线 {n(yellow)}</p><p className="text-xs text-slate-400">{Array.isArray(reasons) ? reasons.join('；') : ''}</p></article>
}
