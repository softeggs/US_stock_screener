import { memo, useEffect, useRef, useState } from 'react'
import { Layers, Play, Radar, Sparkles } from 'lucide-react'
import { api, errorText, fmt, type Quote } from '../api'
import type { WatchRuleBatchScanResult, WatchRuleHit, WatchRuleItem } from '../rules/types'

const CORE_TECH_SYMBOLS = [
  'SNDK', 'MU', 'WDC', 'STX',
  'NVDA', 'AMD', 'AVGO', 'INTC', 'TSM',
  'MSFT', 'META', 'GOOGL', 'AMZN', 'PLTR',
] as const

type PoolMode = 'watchlist' | 'positions' | 'core' | 'custom'

export default memo(function ScannerPage({
  watchSymbols,
  positionSymbols,
  quotes,
  onSelectSymbol,
  onInspectHit,
  notify,
}: {
  watchSymbols: string[]
  positionSymbols: string[]
  quotes: Record<string, Quote>
  onSelectSymbol: (symbol: string) => void
  onInspectHit: (hit: WatchRuleHit) => void
  notify: (text: string) => void
}) {
  const [rules, setRules] = useState<WatchRuleItem[]>([])
  const [selectedRules, setSelectedRules] = useState<string[]>([])
  const [pool, setPool] = useState<PoolMode>('watchlist')
  const [customText, setCustomText] = useState('NVDA, AMD, MU, SNDK, MSFT, META')
  const [mode, setMode] = useState<'or' | 'and'>('or')
  const [minHits, setMinHits] = useState(2)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<WatchRuleBatchScanResult | null>(null)
  const scanSeq = useRef(0)

  useEffect(() => {
    const ctrl = new AbortController()
    api<WatchRuleItem[]>('/watch-rules', 'GET', undefined, ctrl.signal)
      .then(items => {
        if (ctrl.signal.aborted) return
        setRules(items)
        // 默认选中适合批量选股的波段/异动观察规则，不修改后端启停状态。
        const defaults = items
          .map(x => x.definition.id)
          .filter(id => ['three_elements', 'platform_breakout', 'ma_squeeze_breakout', 'rsi_midline_pullback', 'volume_surge', 'boll_rsi_resonance'].includes(id))
        setSelectedRules(defaults.length ? defaults : items.map(x => x.definition.id))
      })
      .catch(e => { if (!ctrl.signal.aborted) notify(errorText(e)) })
    return () => ctrl.abort()
  }, [notify])

  const targetSymbols = pool === 'watchlist'
    ? watchSymbols
    : pool === 'positions'
      ? positionSymbols
      : pool === 'core'
        ? [...CORE_TECH_SYMBOLS]
        : customText.toUpperCase().split(/[\s,，]+/).filter(Boolean)

  const toggleRule = (id: string) => {
    setSelectedRules(prev => prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id])
  }

  const runScan = async () => {
    if (!selectedRules.length) { notify('请至少选择一条扫描规则'); return }
    const uniqSyms = Array.from(new Set(targetSymbols)).slice(0, 50)
    if (!uniqSyms.length) { notify('当前标的池为空，请先添加自选或选择其他标的池'); return }
    const seq = ++scanSeq.current
    setBusy(true)
    try {
      const res = await api<WatchRuleBatchScanResult>('/watch-rules/scan-batch', 'POST', {
        rule_ids: selectedRules,
        symbols: uniqSyms,
        mode,
        min_hits: mode === 'and' ? Math.max(1, Math.min(minHits, selectedRules.length)) : 1,
      })
      if (seq !== scanSeq.current) return
      setResult(res)
      notify(`扫描完成：${res.rows.length} 只标的命中（共 ${res.total_hits} 条信号，不落库）`)
    } catch (e) {
      if (seq === scanSeq.current) notify(errorText(e))
    } finally {
      if (seq === scanSeq.current) setBusy(false)
    }
  }

  const ruleNames = new Map(rules.map(r => [r.definition.id, r.definition.name]))

  return (
    <main className="mx-auto max-w-[1600px] space-y-4 p-4">
      <section className="panel space-y-4 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Radar size={18} className="text-[#beb3ff]" />
            <h1 className="text-lg font-semibold text-slate-100">多规则批量扫描</h1>
            <span className="rounded-full border border-[#beb3ff]/30 bg-[#beb3ff]/10 px-2.5 py-0.5 text-xs text-[#dfd8ff]">
              纯本地试扫 · 不写事件 · 不下单
            </span>
          </div>
          <button type="button" className="button" disabled={busy} onClick={() => void runScan()}>
            <Play size={14} /> {busy ? '扫描中…' : `开始扫描（${Array.from(new Set(targetSymbols)).length} 只）`}
          </button>
        </div>

        <div className="grid gap-3 md:grid-cols-[240px_1fr]">
          <label className="grid gap-1 text-xs text-slate-300">
            标的池
            <select className="input" value={pool} onChange={e => setPool(e.target.value as PoolMode)}>
              <option value="watchlist">自选列表（{watchSymbols.length}）</option>
              <option value="positions">当前持仓（{positionSymbols.length}）</option>
              <option value="core">科技核心代表池（{CORE_TECH_SYMBOLS.length}）</option>
              <option value="custom">自定义代码</option>
            </select>
          </label>
          <div className="flex flex-wrap items-end gap-3">
            <div className="chart-segments" role="group" aria-label="共振逻辑">
              <button type="button" aria-pressed={mode === 'or'} onClick={() => setMode('or')}>任一命中 (OR)</button>
              <button type="button" aria-pressed={mode === 'and'} onClick={() => setMode('and')}>多规则共振 (AND)</button>
            </div>
            {mode === 'and' && (
              <label className="flex items-center gap-2 text-xs text-slate-300">
                至少命中
                <input className="input w-20 !py-1.5" type="number" min={1} max={Math.max(1, selectedRules.length)} value={minHits} onChange={e => setMinHits(Number(e.target.value))} />
                条
              </label>
            )}
          </div>
        </div>

        {pool === 'custom' && (
          <label className="grid gap-1 text-xs text-slate-300">
            自定义美股代码（逗号或空格分隔，最多 50 只）
            <input className="input font-mono text-xs" value={customText} onChange={e => setCustomText(e.target.value)} placeholder="NVDA, AMD, MU" />
          </label>
        )}

        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span className="inline-flex items-center gap-1"><Layers size={13} /> 参与扫描的规则（已选 {selectedRules.length}/{rules.length}）</span>
            <span className="flex gap-2">
              <button type="button" className="underline hover:text-slate-200" onClick={() => setSelectedRules(rules.map(r => r.definition.id))}>全选</button>
              <button type="button" className="underline hover:text-slate-200" onClick={() => setSelectedRules([])}>清空</button>
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {rules.map(r => {
              const active = selectedRules.includes(r.definition.id)
              return (
                <button
                  key={r.definition.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => toggleRule(r.definition.id)}
                  className={`rounded-full border px-3 py-1 text-xs transition-colors ${active
                    ? 'border-[#beb3ff]/70 bg-[#594796]/35 text-[#ece8ff]'
                    : 'border-white/10 bg-white/[0.03] text-slate-400 hover:text-slate-200'}`}
                >
                  {r.definition.name}
                </button>
              )
            })}
          </div>
        </div>
      </section>

      <section className="panel space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Sparkles size={15} className="text-[#beb3ff]" /> 扫描结果
          </h2>
          {result && (
            <span className="text-xs text-slate-400">
              命中 {result.rows.length} 只 / 扫描 {result.scanned_symbols.length} 只 · 异常 {Object.keys(result.errors).length} 项
            </span>
          )}
        </div>
        {!result && <p className="text-sm text-slate-400">选择标的池和规则后点击「开始扫描」。</p>}
        {result && !result.rows.length && <p className="text-sm text-slate-400">本轮无满足条件的标的。</p>}
        {result && result.rows.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[680px] text-left text-xs">
              <thead className="border-b border-white/[0.08] text-slate-400">
                <tr>
                  <th className="py-2 pr-3">标的</th>
                  <th className="py-2 pr-3">最新价</th>
                  <th className="py-2 pr-3">共振数</th>
                  <th className="py-2 pr-3">命中规则与参考详情</th>
                  <th className="py-2 text-right">联动</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05]">
                {result.rows.map(row => {
                  const q = quotes[row.symbol]
                  const firstOverlayHit = row.hits.find(h => h.source !== 'local') ?? row.hits[0]
                  return (
                    <tr key={row.symbol} className="hover:bg-white/[0.02]">
                      <td className="py-2.5 pr-3">
                        <button type="button" className="font-mono text-sm font-semibold text-slate-100 hover:text-[#beb3ff]" onClick={() => onSelectSymbol(row.symbol)}>
                          {row.symbol}
                        </button>
                      </td>
                      <td className="py-2.5 pr-3 font-mono">
                        {q ? (
                          <span>
                            ${fmt(q.price)}{' '}
                            <span className={(q.change_percent ?? 0) >= 0 ? 'rise' : 'fall'}>
                              {q.change_percent != null ? `${q.change_percent >= 0 ? '+' : ''}${q.change_percent.toFixed(2)}%` : ''}
                            </span>
                          </span>
                        ) : '—'}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span className="rounded-full border border-[#beb3ff]/40 bg-[#beb3ff]/15 px-2 py-0.5 font-mono font-semibold text-[#dfd8ff]">
                          {row.hit_count}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3">
                        <div className="flex flex-wrap gap-1.5">
                          {row.hits.map(hit => (
                            <button
                              key={`${hit.rule_id}:${hit.interval}:${hit.closed_ts}`}
                              type="button"
                              title={hit.title}
                              onClick={() => onInspectHit(hit)}
                              className="rounded-lg border border-white/15 bg-white/[0.04] px-2 py-0.5 text-[11px] text-slate-200 hover:border-[#beb3ff]/60 hover:text-[#ece8ff]"
                            >
                              {ruleNames.get(hit.rule_id) ?? hit.rule_id} · {hit.interval}
                            </button>
                          ))}
                        </div>
                      </td>
                      <td className="py-2.5 text-right">
                        {firstOverlayHit && firstOverlayHit.source !== 'local' && (
                          <button type="button" className="button !py-1 text-xs" onClick={() => onInspectHit(firstOverlayHit)}>
                            图上叠加
                          </button>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        {result && Object.keys(result.errors).length > 0 && (
          <details className="text-xs text-slate-400">
            <summary className="cursor-pointer">未能评估 {Object.keys(result.errors).length} 项（多为行情源缺失或快照时间不足）</summary>
            <ul className="mt-2 space-y-1">
              {Object.entries(result.errors).map(([k, v]) => <li key={k}>{k}：{v}</li>)}
            </ul>
          </details>
        )}
      </section>
    </main>
  )
})
