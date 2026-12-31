import { memo, useEffect, useMemo, useState } from 'react'
import { ArrowRight, Compass, ShieldAlert, ShieldCheck, TriangleAlert } from 'lucide-react'
import { api, fmt, type CrossPrediction, type DefenseLineEvaluation, type MarketRegimeSnapshot } from '../api'
import type { WatchRuleEvent, WatchRuleHit } from '../rules/types'

const REGIME_STYLE: Record<
  MarketRegimeSnapshot['regime'],
  { label: string; dot: string; badge: string; action: string }
> = {
  BULL_TREND: {
    label: '多头趋势',
    dot: 'bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.75)]',
    badge: 'border-emerald-400/40 bg-emerald-500/15 text-emerald-200',
    action: '允许顺势开多',
  },
  CHOPPY: {
    label: '震荡轮动',
    dot: 'bg-amber-400 shadow-[0_0_8px_rgba(251,191,36,0.7)]',
    badge: 'border-amber-400/40 bg-amber-500/15 text-amber-200',
    action: '控制仓位 · 精选回调',
  },
  RISK_OFF: {
    label: '风险防守',
    dot: 'bg-rose-400 shadow-[0_0_8px_rgba(251,113,133,0.75)]',
    badge: 'border-rose-400/45 bg-rose-500/20 text-rose-200',
    action: '暂停新开多头',
  },
}

const SIGNAL_LABEL: Record<CrossPrediction['signal_type'], string> = {
  PRE_GOLDEN_CROSS: '预金叉',
  PRE_DEATH_CROSS: '预死叉',
  GOLDEN_CONFIRMED: '已确认金叉',
  DEATH_CONFIRMED: '已确认死叉',
  CHOP_INVALID: '震荡无效',
  NEUTRAL: '中性',
}

/**
 * 首页强显示总览条：左侧展示大盘环境灯（复用 /quant/market-regime），
 * 右侧汇总当前个股最新规则命中、风险边界与防线/交叉状态，避免信号分散在多个子面板里。
 */
export default memo(function MarketVerdictBar({
  symbol,
  ruleEvents,
  ruleNames,
  prediction,
  defenseEval,
  onOpenStrategy,
  onOpenRules,
  onInspectHit,
}: {
  symbol: string
  ruleEvents: WatchRuleEvent[]
  ruleNames: Record<string, string>
  prediction: CrossPrediction | null
  defenseEval: DefenseLineEvaluation | null
  onOpenStrategy: () => void
  onOpenRules: () => void
  onInspectHit: (hit: WatchRuleHit) => void
}) {
  const [regime, setRegime] = useState<MarketRegimeSnapshot | null>(null)
  const [regimeError, setRegimeError] = useState(false)

  useEffect(() => {
    let alive = true
    const load = () => {
      api<MarketRegimeSnapshot>('/quant/market-regime')
        .then(data => {
          if (!alive) return
          setRegime(data)
          setRegimeError(false)
        })
        .catch(() => {
          if (!alive) return
          setRegimeError(true)
        })
    }
    load()
    // 低频轮询，避免在量化服务未就绪或网络波动时干扰主行情推送
    const timer = window.setInterval(load, 60_000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [])

  const latestSymbolEvent = useMemo(() => {
    const matched = ruleEvents
      .filter(e => e.hit.symbol === symbol)
      .sort((a, b) => new Date(b.triggered_at).getTime() - new Date(a.triggered_at).getTime())
    return matched[0] ?? null
  }, [ruleEvents, symbol])

  const style = regime ? REGIME_STYLE[regime.regime] : null
  const hit = latestSymbolEvent?.hit ?? null
  const hasRiskWarning = hit?.risk_valid === false
  const hasDefenseReason = Boolean(defenseEval?.reasons?.length)
  const crossSignal =
    prediction && prediction.signal_type !== 'NEUTRAL'
      ? prediction
      : null

  return (
    <section
      className="panel flex flex-wrap items-center gap-x-4 gap-y-2.5 px-4 py-2.5"
      aria-label="大盘状态与当前个股结论"
    >
      {/* 左侧：大盘状态灯 */}
      <div className="flex min-w-[260px] flex-wrap items-center gap-2.5">
        <Compass size={15} className="shrink-0 text-sky-300" />
        <span className="text-[11px] font-medium text-slate-400">大盘环境</span>
        {regime && style ? (
          <>
            <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${style.badge}`}>
              <i className={`h-2 w-2 rounded-full ${style.dot}`} />
              {regime.regime_label_cn || style.label}
            </span>
            <span className="inline-flex items-center gap-1 text-xs text-slate-200">
              {regime.allow_new_longs
                ? <ShieldCheck size={13} className="text-emerald-300" />
                : <ShieldAlert size={13} className="text-rose-300" />}
              {style.action}
            </span>
            <span className="font-mono text-[11px] text-slate-400">
              仓位×{fmt(regime.position_scale, 2)}
              {regime.vix_level !== null ? ` · VIX ${fmt(regime.vix_level, 1)}` : ''}
              {regime.tnx_level !== null ? ` · 10Y ${fmt(regime.tnx_level, 2)}%` : ''}
            </span>
          </>
        ) : (
          <span className="text-xs text-slate-400">
            {regimeError ? '量化环境暂不可用' : '评估中…'}
          </span>
        )}
        <button
          type="button"
          className="inline-flex items-center gap-1 text-[11px] text-sky-300 hover:text-sky-200"
          onClick={onOpenStrategy}
        >
          详情 <ArrowRight size={12} />
        </button>
      </div>

      <div className="hidden h-5 w-px bg-white/10 lg:block" aria-hidden="true" />

      {/* 右侧：当前个股规则结论 */}
      <div className="flex min-w-[260px] flex-1 flex-wrap items-center gap-2 text-xs">
        <span className="font-mono text-xs font-semibold text-slate-100">{symbol}</span>
        {hit ? (
          <>
            <span className={`rounded-md border px-2 py-0.5 text-[11px] font-medium ${
              hit.stage === 'confirmed'
                ? 'border-emerald-400/40 bg-emerald-500/15 text-emerald-200'
                : 'border-amber-400/40 bg-amber-500/15 text-amber-200'
            }`}>
              {ruleNames[hit.rule_id] ?? hit.rule_id} · {hit.interval} · {hit.stage === 'confirmed' ? '已确认' : '预提醒'}
            </span>
            {hasRiskWarning && (
              <span className="inline-flex items-center gap-1 rounded-md border border-rose-400/45 bg-rose-500/20 px-1.5 py-0.5 text-[11px] text-rose-200">
                <TriangleAlert size={11} /> 风险超界
              </span>
            )}
            <span className="min-w-[120px] flex-1 truncate text-slate-200" title={hit.title}>
              {hit.title}
            </span>
            {hit.source !== 'local' && (
              <button
                type="button"
                className="button !py-0.5 !text-[11px]"
                onClick={() => onInspectHit(hit)}
              >
                图上查看
              </button>
            )}
          </>
        ) : (
          <span className="text-slate-400">
            暂无规则命中 · 观察
            {crossSignal ? ` · 交叉：${SIGNAL_LABEL[crossSignal.signal_type]}` : ''}
            {hasDefenseReason ? ` · 防线：${defenseEval?.reasons[0]}` : ''}
          </span>
        )}
        <button
          type="button"
          className="ml-auto text-[11px] text-[#beb3ff] hover:text-[#dfd8ff]"
          onClick={onOpenRules}
        >
          规则中心
        </button>
        <span className="text-[10.5px] text-slate-500">仅本地观察，非自动下单</span>
      </div>
    </section>
  )
})
