import { Plus, Trash2 } from 'lucide-react'
import { GenericConfig } from '../registry'
import type { RuleConfigProps } from '../types'

const FIELDS = [
  'close', 'open', 'high', 'low', 'volume', 'change_pct',
  'ma5', 'ma10', 'ma20', 'ma60',
  'rsi14', 'boll_upper', 'boll_lower',
  'macd_dif', 'macd_dea', 'macd_hist',
  'vol_ratio_5d', 'atr_pct',
] as const
const OPS = ['>', '>=', '<', '<=', '==', '!='] as const

interface Cond { field: string; op: string; right: string | number }

function parseConds(raw: unknown): Cond[] {
  if (typeof raw !== 'string') return [{ field: 'rsi14', op: '<', right: 35 }]
  try {
    const data = JSON.parse(raw)
    if (Array.isArray(data) && data.length) return data
  } catch { /* 回退默认值 */ }
  return [{ field: 'rsi14', op: '<', right: 35 }]
}

export default function ConfigPanel(props: RuleConfigProps) {
  const { draft, change } = props
  const conds = parseConds(draft.params.conditions_json)
  const write = (next: Cond[]) => change({ ...draft, params: { ...draft.params, conditions_json: JSON.stringify(next) } })

  return (
    <div className="space-y-4">
      <GenericConfig {...props} />
      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-sm font-medium text-slate-200">白名单条件列表（1～6 条，右值可填数字或 `field:ma20`）</span>
          <button
            type="button"
            className="button !py-1 text-xs"
            disabled={conds.length >= 6}
            onClick={() => write([...conds, { field: 'close', op: '>', right: 'field:ma20' }])}
          >
            <Plus size={13} /> 添加条件
          </button>
        </div>
        {conds.map((c, idx) => (
          <div key={idx} className="grid gap-2 rounded-xl border border-white/[0.08] bg-black/25 p-2.5 sm:grid-cols-[1fr_90px_1fr_auto]">
            <select
              className="input !py-1.5 text-xs"
              value={c.field}
              onChange={e => write(conds.map((row, i) => i === idx ? { ...row, field: e.target.value } : row))}
            >
              {FIELDS.map(f => <option key={f} value={f}>{f}</option>)}
            </select>
            <select
              className="input !py-1.5 text-xs"
              value={c.op}
              onChange={e => write(conds.map((row, i) => i === idx ? { ...row, op: e.target.value } : row))}
            >
              {OPS.map(op => <option key={op} value={op}>{op}</option>)}
            </select>
            <input
              className="input !py-1.5 font-mono text-xs"
              value={String(c.right)}
              placeholder="如 35 或 field:ma20"
              onChange={e => write(conds.map((row, i) => i === idx ? { ...row, right: e.target.value } : row))}
            />
            <button
              type="button"
              className="icon justify-self-end"
              aria-label={`删除第 ${idx + 1} 条条件`}
              disabled={conds.length <= 1}
              onClick={() => write(conds.filter((_, i) => i !== idx))}
            >
              <Trash2 size={14} />
            </button>
          </div>
        ))}
      </div>
    </div>
  )
}
