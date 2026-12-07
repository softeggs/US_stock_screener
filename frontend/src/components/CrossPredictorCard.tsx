import { memo, useState } from 'react'
import { AlertTriangle, ChevronDown, ChevronUp, Sparkles } from 'lucide-react'
import { fmt, type CrossPrediction, type SignalType } from '../api'

const signalMeta: Record<SignalType, { label: string; cls: string }> = {
  PRE_GOLDEN_CROSS: { label: '金叉预警', cls: 'bg-[#30d158]/20 text-[#6ee787] border-[#30d158]/40' },
  GOLDEN_CONFIRMED: { label: '已确认金叉', cls: 'bg-[#30d158] text-white border-[#30d158]' },
  PRE_DEATH_CROSS: { label: '死叉预警', cls: 'bg-[#ff453a]/20 text-[#ff857d] border-[#ff453a]/40' },
  DEATH_CONFIRMED: { label: '已确认死叉', cls: 'bg-[#ff453a] text-white border-[#ff453a]' },
  CHOP_INVALID: { label: '震荡熔断', cls: 'bg-amber-400/20 text-amber-200 border-amber-400/40' },
  NEUTRAL: { label: '中性观望', cls: 'bg-white/[0.07] text-zinc-300 border-white/[0.12]' },
}

const qualityMeta = {
  HIGH: { label: '高置信度', bar: 'bg-[#30d158]', text: 'text-[#6ee787]' },
  MEDIUM: { label: '中等置信', bar: 'bg-[#0a84ff]', text: 'text-sky-300' },
  LOW_TRAP: { label: '低质 / 陷阱风险', bar: 'bg-amber-400', text: 'text-amber-300' },
} as const

const warningLabels: Record<string, string> = {
  TRAP_RISK: '假交叉陷阱',
  OVERBOUGHT_WARNING: '短线超买',
  OVERSOLD_WARNING: '短线超卖',
  COUNTER_TREND_WARNING: '逆大周期趋势',
  CHOP_MARKET: '震荡绞肉机',
}

export const CrossPredictorCard = memo(function CrossPredictorCard({ prediction, embedded = false }: { prediction: CrossPrediction | null; embedded?: boolean }) {
  const [expanded, setExpanded] = useState(false)
  if (!prediction) return null
  const meta = signalMeta[prediction.signal_type]
  const qMeta = qualityMeta[prediction.quality]
  const distPct = prediction.distance_pct != null ? `${prediction.distance_pct > 0 ? '+' : ''}${(prediction.distance_pct * 100).toFixed(2)}%` : '—'

  if (embedded) {
    return (
      <div className="border-t border-white/[0.06] bg-white/[0.02] px-4 py-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="inline-flex items-center gap-1.5 font-semibold text-zinc-200">
            <Sparkles size={13} className="text-[#0a84ff]" /> 金叉 / 死叉预测
          </span>
          <span className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-semibold ${meta.cls}`}>
            {meta.label}
          </span>
          <span className={`text-[11px] font-medium ${qMeta.text}`}>{qMeta.label}</span>
          <div className="flex items-center gap-1.5">
            <div className="h-1.5 w-16 overflow-hidden rounded-full bg-white/[0.08]">
              <div className={`h-full rounded-full transition-[width] duration-300 ease-out ${qMeta.bar}`} style={{ width: `${prediction.confidence}%` }} />
            </div>
            <span className="font-mono text-[11px] font-semibold text-white">{prediction.confidence}</span>
          </div>

          {prediction.warnings.map(code => (
            <span key={code} className="inline-flex items-center gap-1 rounded-full border border-amber-400/35 bg-amber-400/15 px-2 py-0.5 text-[10px] font-medium text-amber-200">
              <AlertTriangle size={11} /> {warningLabels[code] ?? code}
            </span>
          ))}

          <button
            type="button"
            onClick={() => setExpanded(v => !v)}
            className="ml-auto inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
          >
            {expanded ? <>收起详情 <ChevronUp size={12} /></> : <>详情 ({prediction.reasons.length}) <ChevronDown size={12} /></>}
          </button>
        </div>

        <dl className="mt-2.5 grid grid-cols-2 gap-2.5 text-xs sm:grid-cols-4">
          <div>
            <dt className="text-[11px] text-zinc-400">临界交叉价</dt>
            <dd className="font-mono text-xs font-semibold text-white">
              {fmt(prediction.trigger_price)} <span className="font-normal text-zinc-400">({distPct})</span>
            </dd>
          </div>
          <div>
            <dt className="text-[11px] text-zinc-400">预计交叉步数</dt>
            <dd className="font-mono text-xs font-semibold text-white">
              {prediction.est_bars != null ? `${prediction.est_bars.toFixed(1)} 根` : '发散 / 已过'}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] text-zinc-400">慢线扣抵价</dt>
            <dd className="font-mono text-xs font-semibold text-white">{fmt(prediction.deduction_slow)}</dd>
          </div>
          <div>
            <dt className="text-[11px] text-zinc-400">当前量比</dt>
            <dd className="font-mono text-xs font-semibold text-white">
              {prediction.vol_ratio != null ? `${prediction.vol_ratio.toFixed(2)}x` : '—'}
            </dd>
          </div>
        </dl>

        {expanded && prediction.reasons.length > 0 && (
          <ul className="mt-2.5 space-y-1 border-t border-white/[0.05] pt-2 text-[11.5px] leading-relaxed text-zinc-300">
            {prediction.reasons.map((reason, idx) => (
              <li key={idx} className="flex items-start gap-2">
                <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-[#0a84ff]" />
                <span>{reason}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    )
  }

  return (
    <section className="panel overflow-hidden">
      <div className="panel-title">
        <Sparkles size={16} /> 金叉 / 死叉预测引擎
        <span className="ml-2 font-mono text-xs text-zinc-400">{prediction.symbol} · {prediction.interval}</span>
        <span className={`ml-auto inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${meta.cls}`}>
          {meta.label}
        </span>
      </div>

      <div className="space-y-4 p-4">
        <div className="flex items-center justify-between gap-4">
          <div className="min-w-0 flex-1">
            <div className="mb-1.5 flex items-center justify-between text-xs">
              <span className={`font-semibold ${qMeta.text}`}>{qMeta.label}</span>
              <span className="font-mono font-semibold text-white">{prediction.confidence} / 100</span>
            </div>
            <div className="h-2 overflow-hidden rounded-full bg-white/[0.08]">
              <div className={`h-full rounded-full transition-[width] duration-300 ease-out ${qMeta.bar}`} style={{ width: `${prediction.confidence}%` }} />
            </div>
          </div>
        </div>

        <dl className="grid grid-cols-2 gap-3 rounded-2xl border border-white/[0.07] bg-white/[0.025] p-3.5 text-xs sm:grid-cols-4">
          <div>
            <dt className="text-zinc-400">临界交叉价</dt>
            <dd className="mt-1 font-mono text-sm font-semibold text-white">
              {fmt(prediction.trigger_price)} <span className="text-[11px] font-normal text-zinc-400">({distPct})</span>
            </dd>
          </div>
          <div>
            <dt className="text-zinc-400">预计交叉步数</dt>
            <dd className="mt-1 font-mono text-sm font-semibold text-white">
              {prediction.est_bars != null ? `${prediction.est_bars.toFixed(1)} 根` : '发散 / 已过'}
            </dd>
          </div>
          <div>
            <dt className="text-zinc-400">慢线扣抵价</dt>
            <dd className="mt-1 font-mono text-sm font-semibold text-white">{fmt(prediction.deduction_slow)}</dd>
          </div>
          <div>
            <dt className="text-zinc-400">当前量比</dt>
            <dd className="mt-1 font-mono text-sm font-semibold text-white">
              {prediction.vol_ratio != null ? `${prediction.vol_ratio.toFixed(2)}x` : '—'}
            </dd>
          </div>
        </dl>

        {prediction.warnings.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {prediction.warnings.map(code => (
              <span key={code} className="inline-flex items-center gap-1 rounded-full border border-amber-400/35 bg-amber-400/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-200">
                <AlertTriangle size={12} /> {warningLabels[code] ?? code}
              </span>
            ))}
          </div>
        )}

        {prediction.reasons.length > 0 && (
          <ul className="space-y-1 text-xs leading-relaxed text-zinc-300">
            {prediction.reasons.map((reason, idx) => (
              <li key={idx} className="flex items-start gap-2">
                <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-[#0a84ff]" />
                <span>{reason}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  )
})
