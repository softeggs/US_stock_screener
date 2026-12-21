import { HitHeading } from '../registry'
import type { RuleHitProps } from '../types'

export default function HitCard(props: RuleHitProps) {
  const matches = Array.isArray(props.hit.details.matches)
    ? (props.hit.details.matches as Array<{ event_type?: string; remind_date?: string; note?: string }>)
    : []
  return (
    <article className="panel space-y-2 p-3">
      <HitHeading {...props} />
      <ul className="space-y-1 text-xs text-slate-200">
        {matches.map((m, i) => (
          <li key={i} className="flex flex-wrap items-center gap-2">
            <span className="rounded border border-amber-400/40 bg-amber-400/10 px-1.5 py-0.5 text-amber-200">{m.event_type}</span>
            <span className="font-mono">{m.remind_date}</span>
            {m.note && <span className="text-slate-400">{m.note}</span>}
          </li>
        ))}
      </ul>
      <p className="text-xs text-slate-400">{String(props.hit.details.disclaimer ?? '手工日程提醒。')}</p>
    </article>
  )
}
