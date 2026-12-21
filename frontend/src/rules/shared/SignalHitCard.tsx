import { fmt } from '../../api'
import { HitHeading } from '../registry'
import type { RuleHitProps } from '../types'

/** 轻量波段/异动规则通用结构化命中卡片（保持单一实现，避免多处复制）。 */
export default function SignalHitCard(props: RuleHitProps) {
  const d = props.hit.details
  const ref = typeof d.reference_price === 'number' ? fmt(d.reference_price) : null
  const stop = typeof d.stop === 'number' ? fmt(d.stop) : null
  const extraPairs = Object.entries(d).filter(
    ([k, v]) => !['overlay', 'disclaimer', 'reference_price', 'stop'].includes(k) && (typeof v === 'number' || typeof v === 'string'),
  )
  return (
    <article className="panel space-y-2 p-3">
      <HitHeading {...props} />
      <div className="flex flex-wrap gap-2 text-xs">
        {ref && <span className="rounded-lg border border-white/10 bg-white/[0.04] px-2 py-0.5 font-mono">参考价 {ref}</span>}
        {stop && <span className="rounded-lg border border-rose-400/30 bg-rose-400/10 px-2 py-0.5 font-mono text-rose-200">参考止损 {stop}</span>}
        {extraPairs.map(([k, v]) => (
          <span key={k} className="rounded-lg border border-[#beb3ff]/25 bg-[#beb3ff]/10 px-2 py-0.5 font-mono text-[#ddd6ff]">
            {k}: {String(v)}
          </span>
        ))}
      </div>
      <p className="text-xs text-slate-400">{String(d.disclaimer ?? '仅观察参考，不构成自动下单。')}</p>
    </article>
  )
}
