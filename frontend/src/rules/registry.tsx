import type { RuleConfigProps, RuleHitProps, WatchRuleModule } from './types'
import threeElements from './three_elements'
import defenseLines from './defense_lines'
import maCross from './ma_cross'

export function GenericConfig({ item, draft, change }: RuleConfigProps) {
  return <div className="grid gap-3 sm:grid-cols-2">{item.definition.fields.map(field => {
    const value = draft.params[field.key] ?? field.default
    const patch = (next: typeof value) => change({ ...draft, params: { ...draft.params, [field.key]: next } })
    return <label key={field.key} className="grid gap-1 text-sm">
      <span>{field.label}</span>
      {field.kind === 'boolean' ? <input type="checkbox" className="justify-self-start" checked={value === true} onChange={event => patch(event.target.checked)} />
        : field.kind === 'select' ? <select className="input" value={String(value)} onChange={event => {
          const next = field.options.find(option => String(option) === event.target.value)
          if (next !== undefined) patch(next)
        }}>{field.options.map(option => <option key={String(option)} value={String(option)}>{String(option)}</option>)}</select>
        : <input type="number" className="input" min={field.minimum ?? undefined} max={field.maximum ?? undefined} step={field.step ?? 1} value={Number(value)} onChange={event => patch(Number(event.target.value))} />}
    </label>
  })}</div>
}

export function HitHeading({ hit, onSelect }: RuleHitProps) {
  const stamp = new Date(hit.closed_ts * 1000).toLocaleString('zh-CN', { timeZone: 'America/New_York', hour12: false })
  return <div className="flex flex-wrap items-center gap-2 text-sm"><button type="button" className="button" onClick={() => onSelect(hit.symbol)}>{hit.symbol}</button><strong>{hit.title}</strong><span className="text-slate-400">{hit.interval} · {stamp} ET · {hit.source === 'mock' ? '模拟' : hit.source}</span></div>
}
export function GenericHit(props: RuleHitProps) {
  return <article className="rounded-lg border border-slate-500/30 p-3"><HitHeading {...props} /><pre className="mt-2 overflow-auto text-xs">{JSON.stringify(props.hit.details, null, 2)}</pre></article>
}

const fallback: WatchRuleModule = { ConfigPanel: GenericConfig, HitCard: GenericHit }
const modules: Record<string, WatchRuleModule> = {
  three_elements: threeElements, defense_lines: defenseLines, ma_cross: maCross,
}
export const ruleModule = (id: string) => modules[id] ?? fallback
