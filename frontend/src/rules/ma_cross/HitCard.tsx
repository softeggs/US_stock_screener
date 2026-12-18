import { fmt } from '../../api'
import { HitHeading } from '../registry'
import type { RuleHitProps } from '../types'
export default function HitCard(props: RuleHitProps) {
  const d = props.hit.details
  const names: Record<string,string> = { PRE_GOLDEN_CROSS: '金叉预判', GOLDEN_CONFIRMED: '金叉确认', PRE_DEATH_CROSS: '死叉预判', DEATH_CONFIRMED: '死叉确认' }
  return <article className="space-y-2 rounded-lg border border-slate-500/30 p-3"><HitHeading {...props} /><p className="text-sm">{names[String(d.signal_type)] ?? '交叉观察'} · 置信度 {String(d.confidence ?? '—')} · 临界价 {typeof d.trigger_price === 'number' ? fmt(d.trigger_price) : '—'}</p></article>
}
