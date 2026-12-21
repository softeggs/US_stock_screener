import { HitHeading } from '../registry'
import type { RuleHitProps } from '../types'

export default function HitCard(props: RuleHitProps) {
  const matched = Array.isArray(props.hit.details.matched) ? props.hit.details.matched : []
  return (
    <article className="panel space-y-2 p-3">
      <HitHeading {...props} />
      <div className="flex flex-wrap gap-1.5">
        {matched.map((item, i) => (
          <span key={i} className="rounded-lg border border-[#beb3ff]/30 bg-[#beb3ff]/10 px-2 py-0.5 font-mono text-xs text-[#dfd8ff]">
            {String(item)}
          </span>
        ))}
      </div>
      <p className="text-xs text-slate-400">{String(props.hit.details.disclaimer ?? '仅本地观察提示。')}</p>
    </article>
  )
}
