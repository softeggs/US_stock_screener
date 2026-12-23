import type { RuleConfigProps, RuleHitProps, WatchRuleModule } from './types'
import threeElements from './three_elements'
import defenseLines from './defense_lines'
import maCross from './ma_cross'
import customCondition from './custom_condition'
import volumeSurge from './volume_surge'
import eventCalendar from './event_calendar'
import platformBreakout from './platform_breakout'
import maSqueezeBreakout from './ma_squeeze_breakout'
import rsiMidlinePullback from './rsi_midline_pullback'
import lowVolLeader from './low_vol_leader'
import bollRsiResonance from './boll_rsi_resonance'
import connorsRsi2Guarded from './connors_rsi2_guarded'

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

export function HitHeading({ hit, onSelect, onInspect }: RuleHitProps) {
  const stamp = new Date(hit.closed_ts * 1000).toLocaleString('zh-CN', { timeZone: 'America/New_York', hour12: false })
  return <div className="flex flex-wrap items-center gap-2 text-sm">
    <button type="button" className="button" onClick={() => onSelect(hit.symbol)}>{hit.symbol}</button>
    {onInspect && hit.source !== 'local' && <button type="button" className="button" onClick={() => onInspect(hit)}>图上查看</button>}
    <strong>{hit.title}</strong>
    <span className="text-slate-400">{hit.interval} · {stamp} ET · {hit.source === 'mock' ? '模拟' : hit.source === 'local' ? '本地日历' : hit.source}</span>
  </div>
}
export function GenericHit(props: RuleHitProps) {
  return <article className="rounded-lg border border-slate-500/30 p-3"><HitHeading {...props} /><pre className="mt-2 overflow-auto text-xs">{JSON.stringify(props.hit.details, null, 2)}</pre></article>
}

const fallback: WatchRuleModule = { ConfigPanel: GenericConfig, HitCard: GenericHit }
const modules: Record<string, WatchRuleModule> = {
  three_elements: threeElements,
  defense_lines: defenseLines,
  ma_cross: maCross,
  custom_condition: customCondition,
  volume_surge: volumeSurge,
  event_calendar: eventCalendar,
  platform_breakout: platformBreakout,
  ma_squeeze_breakout: maSqueezeBreakout,
  rsi_midline_pullback: rsiMidlinePullback,
  low_vol_leader: lowVolLeader,
  boll_rsi_resonance: bollRsiResonance,
  connors_rsi2_guarded: connorsRsi2Guarded,
}
export const ruleModule = (id: string) => modules[id] ?? fallback
