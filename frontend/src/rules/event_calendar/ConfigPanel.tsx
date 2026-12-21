import { Plus, Trash2 } from 'lucide-react'
import type { RuleConfigProps } from '../types'

const EVENT_TYPES = ['财报', 'FOMC', 'CPI', '除息', '自定义'] as const

interface CalendarEntry {
  symbol: string
  event_type: (typeof EVENT_TYPES)[number]
  remind_date: string
  lead_days: number
  note: string
}

function parseEvents(raw: unknown): CalendarEntry[] {
  if (typeof raw !== 'string') return []
  try {
    const data = JSON.parse(raw)
    if (Array.isArray(data)) return data
  } catch { /* 回退空列表 */ }
  return []
}

function todayStr(): string {
  return new Date().toISOString().slice(0, 10)
}

export default function ConfigPanel({ draft, change }: RuleConfigProps) {
  const events = parseEvents(draft.params.events_json)
  const write = (next: CalendarEntry[]) => change({ ...draft, params: { ...draft.params, events_json: JSON.stringify(next) } })

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium text-slate-200">关键日期日程（财报 / FOMC / CPI / 除息 / 自定义）</span>
        <button
          type="button"
          className="button !py-1 text-xs"
          onClick={() => write([...events, { symbol: 'NVDA', event_type: '财报', remind_date: todayStr(), lead_days: 3, note: '' }])}
        >
          <Plus size={13} /> 添加日程
        </button>
      </div>
      {!events.length && <p className="text-xs text-slate-400">尚未登记日程，点击右上角添加关键日期。</p>}
      {events.map((ev, idx) => (
        <div key={idx} className="grid gap-2 rounded-xl border border-white/[0.08] bg-black/25 p-2.5 sm:grid-cols-[90px_96px_138px_82px_1fr_auto]">
          <input
            className="input !py-1.5 font-mono text-xs uppercase"
            value={ev.symbol}
            placeholder="NVDA"
            onChange={e => write(events.map((row, i) => i === idx ? { ...row, symbol: e.target.value.toUpperCase() } : row))}
          />
          <select
            className="input !py-1.5 text-xs"
            value={ev.event_type}
            onChange={e => write(events.map((row, i) => i === idx ? { ...row, event_type: e.target.value as CalendarEntry['event_type'] } : row))}
          >
            {EVENT_TYPES.map(t => <option key={t} value={t}>{t}</option>)}
          </select>
          <input
            type="date"
            className="input !py-1.5 text-xs"
            value={ev.remind_date}
            onChange={e => write(events.map((row, i) => i === idx ? { ...row, remind_date: e.target.value } : row))}
          />
          <input
            type="number"
            min={0}
            max={30}
            title="提前提醒天数"
            className="input !py-1.5 text-xs"
            value={ev.lead_days}
            onChange={e => write(events.map((row, i) => i === idx ? { ...row, lead_days: Number(e.target.value) } : row))}
          />
          <input
            className="input !py-1.5 text-xs"
            value={ev.note}
            placeholder="备注（如盘后发布）"
            onChange={e => write(events.map((row, i) => i === idx ? { ...row, note: e.target.value } : row))}
          />
          <button
            type="button"
            className="icon justify-self-end"
            aria-label={`删除第 ${idx + 1} 条日程`}
            onClick={() => write(events.filter((_, i) => i !== idx))}
          >
            <Trash2 size={14} />
          </button>
        </div>
      ))}
    </div>
  )
}
