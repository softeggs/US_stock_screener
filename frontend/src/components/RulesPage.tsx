import { useEffect, useRef, useState } from 'react'
import { api, errorText } from '../api'
import { ruleModule } from '../rules/registry'
import RuleErrorBoundary from './RuleErrorBoundary'
import type { WatchRuleConfig, WatchRuleEvent, WatchRuleHit, WatchRuleItem, WatchRuleScanResult } from '../rules/types'

const scopes = [ ['watchlist','自选'], ['positions','持仓'], ['all','自选和持仓'], ['custom','自定义'] ] as const

// 已启用规则置顶，同状态内依赖 ES2019+ 稳定排序保持后端注册顺序，避免反复启停导致顺序漂移。
function sortRulesByEnabled(rows: WatchRuleItem[]): WatchRuleItem[] {
  return [...rows].sort((a, b) => Number(b.config.enabled) - Number(a.config.enabled))
}

export default function RulesPage({
  events,
  onSelect,
  onInspect,
}: {
  events: WatchRuleEvent[]
  onSelect: (symbol: string) => void
  onInspect?: (hit: WatchRuleHit) => void
}) {
  const [items, setItems] = useState<WatchRuleItem[]>([])
  const [selected, select] = useState('')
  const [draft, setDraft] = useState<WatchRuleConfig>()
  const [symbols, setSymbols] = useState('')
  const [hits, setHits] = useState<WatchRuleHit[]>([])
  const [history, setHistory] = useState<WatchRuleEvent[]>([])
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('正在加载规则…')
  const [scanErrors, setScanErrors] = useState<Record<string, string>>({})
  const [tab, setTab] = useState<'config' | 'history'>('config')
  const [filterSymbol, setFilterSymbol] = useState('')
  const [filterStage, setFilterStage] = useState<'all' | 'confirmed' | 'preview'>('all')
  const scanSeq = useRef(0)
  const item = items.find(x => x.definition.id === selected)

  function parseSymbols(raw: string): string[] {
    return raw.toUpperCase().split(/[\s,，]+/).filter(Boolean)
  }

  function choose(row: WatchRuleItem) {
    scanSeq.current += 1
    select(row.definition.id)
    setDraft(row.config)
    setSymbols(row.config.custom_symbols.join(', '))
    setHits([])
    setScanErrors({})
    setStatus('')
  }

  useEffect(() => {
    const ctrl = new AbortController()
    Promise.all([
      api<WatchRuleItem[]>('/watch-rules', 'GET', undefined, ctrl.signal),
      api<WatchRuleEvent[]>('/watch-rules/events', 'GET', undefined, ctrl.signal),
    ])
      .then(([rows, logs]) => {
        if (!ctrl.signal.aborted) {
          setItems(rows)
          setHistory(logs)
          const first = sortRulesByEnabled(rows)[0]
          if (first) choose(first)
          else setStatus('暂无注册规则')
        }
      })
      .catch(e => { if (!ctrl.signal.aborted) setStatus(errorText(e)) })
    return () => ctrl.abort()
  }, [])

  async function save(row: WatchRuleItem, config: WatchRuleConfig, selectCurrent = false) {
    setBusy(true); setStatus('')
    try {
      const updated = await api<WatchRuleItem>(`/watch-rules/${encodeURIComponent(row.definition.id)}`, 'PUT', config)
      setItems(prev => prev.map(x => x.definition.id === updated.definition.id ? updated : x))
      if (selectCurrent) choose(updated)
      else if (selected === updated.definition.id) setDraft(prev => prev && ({ ...prev, enabled: updated.config.enabled }))
      setStatus(`${updated.definition.name}配置已保存`)
    } catch (e) { setStatus(errorText(e)) } finally { setBusy(false) }
  }

  async function scan(useDraft = false) {
    const currentId = selected
    if (!currentId) return
    const seq = ++scanSeq.current
    setBusy(true)
    setStatus(useDraft ? '正在使用当前草稿试扫（不保存配置）…' : '试扫中…')
    setHits([])
    setScanErrors({})
    try {
      const payload = useDraft && draft
        ? { draft_config: { ...draft, custom_symbols: parseSymbols(symbols) } }
        : {}
      const r = await api<WatchRuleScanResult>(`/watch-rules/${encodeURIComponent(currentId)}/scan`, 'POST', payload)
      if (seq !== scanSeq.current) return
      setHits(r.hits)
      setScanErrors(r.errors)
      setStatus(`试扫已结束：${r.hits.length} 条命中。${useDraft ? '使用未保存草稿参数，' : '使用已保存配置，'}不写触发历史。`)
    } catch (e) {
      if (seq === scanSeq.current) setStatus(errorText(e))
    } finally {
      if (seq === scanSeq.current) setBusy(false)
    }
  }

  const sortedItems = sortRulesByEnabled(items)
  const Module = ruleModule(selected)
  const mergedHistory = Array.from(new Map(
    [...events, ...history]
      .filter(e => e.hit.rule_id === selected)
      .map(e => [`${e.hit.symbol}:${e.hit.interval}:${e.hit.version}:${e.hit.closed_ts}:${e.hit.stage}`, e])
  ).values())
  const filteredHistory = mergedHistory.filter(e => {
    if (filterSymbol.trim() && !e.hit.symbol.includes(filterSymbol.trim().toUpperCase())) return false
    if (filterStage !== 'all' && e.hit.stage !== filterStage) return false
    return true
  }).slice(0, 50)

  return <main className="mx-auto grid max-w-[1600px] gap-4 p-4 lg:grid-cols-[310px_minmax(0,1fr)]">
    <section className="space-y-3" aria-label="规则目录">
      <h1 className="text-xl font-semibold">看盘规则</h1>
      <p className="text-sm text-slate-400">各规则独立启停、草稿试扫与触发历史。</p>
      {sortedItems.map(row => <article key={row.definition.id} className={`panel space-y-2 p-3 ${selected === row.definition.id ? '!border-[#beb3ff]/70' : ''}`}>
        <button type="button" className="block w-full text-left" disabled={busy} aria-pressed={selected === row.definition.id} onClick={() => choose(row)}>
          <span className="block font-medium text-slate-100">{row.definition.name}</span>
          <span className="block text-xs text-slate-400">{row.definition.badge} · {row.config.enabled ? '已启用' : '已关闭'} · {row.definition.version}</span>
        </button>
        <code className="block break-all text-xs text-slate-400">rules/{row.definition.id}/</code>
        <button type="button" className="button" disabled={busy} onClick={() => void save(row, { ...row.config, enabled: !row.config.enabled })}>{row.config.enabled ? '关闭' : '启用'}</button>
      </article>)}
    </section>
    <section className="min-w-0 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="chart-segments" role="tablist" aria-label="规则视图切换">
          <button type="button" role="tab" aria-selected={tab === 'config'} aria-pressed={tab === 'config'} onClick={() => setTab('config')}>规则配置</button>
          <button type="button" role="tab" aria-selected={tab === 'history'} aria-pressed={tab === 'history'} onClick={() => setTab('history')}>触发历史 ({mergedHistory.length})</button>
        </div>
        {status && <p role="status" className="text-sm text-slate-400">{status}</p>}
      </div>
      {item && draft && tab === 'config' && <>
        <h2 className="text-lg font-semibold">{item.definition.name}</h2>
        <p className="text-sm text-slate-400">{item.definition.description}</p>
        <form className="panel space-y-4 p-4" onSubmit={event => {
          event.preventDefault()
          void save(item, { ...draft, custom_symbols: parseSymbols(symbols) }, true)
        }}>
          <fieldset disabled={busy} className="space-y-4">
            <div className="flex flex-wrap items-center gap-4">
              <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={draft.enabled} onChange={e => setDraft({ ...draft, enabled: e.target.checked })} />启用实时扫描提示</label>
              {selected !== 'defense_lines' && (
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={draft.notify_ras === true} onChange={e => setDraft({ ...draft, notify_ras: e.target.checked })} />
                  <span>同步推送 Ras 手机通知</span>
                </label>
              )}
            </div>
            {selected !== 'defense_lines' && (
              <p className="text-xs text-slate-400">仅在启用实时扫描提示、使用真实行情且已配置 Ras 通道时发送；试扫与模拟行情绝不推送。</p>
            )}
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="grid gap-1 text-sm">监控范围<select className="input" value={draft.scope} onChange={e => setDraft({ ...draft, scope: e.target.value as WatchRuleConfig['scope'] })}>{scopes.filter(([key]) => selected !== 'defense_lines' || key !== 'watchlist').map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
              <label className="grid gap-1 text-sm">冷却时间（分钟）<input className="input" type="number" required min={1} max={1440} value={draft.cooldown_minutes} onChange={e => setDraft({ ...draft, cooldown_minutes: Number(e.target.value) })} /></label>
            </div>
            {draft.scope === 'custom' && <label className="grid gap-1 text-sm">自定义代码（逗号或空格分隔）<input className="input" value={symbols} onChange={e => setSymbols(e.target.value)} placeholder="AMD, NVDA" /></label>}
            <RuleErrorBoundary resetKey={selected} label="参数面板">
              <Module.ConfigPanel item={item} draft={draft} change={setDraft} />
            </RuleErrorBoundary>
            <div className="flex flex-wrap gap-2">
              <button className="button" type="submit">保存配置</button>
              <button type="button" className="button" onClick={() => void scan(true)}>用草稿试扫（不保存）</button>
              <button type="button" className="button" onClick={() => void scan(false)}>用已保存配置试扫</button>
            </div>
          </fieldset>
        </form>
        <div className="space-y-2">
          <h3 className="font-medium">试扫命中</h3>
          {!hits.length && <p className="text-sm text-slate-400">暂无命中结果。</p>}
          {hits.map(hit => (
            <RuleErrorBoundary key={`${hit.symbol}:${hit.closed_ts}:${hit.stage}`} resetKey={`${selected}:${hit.symbol}:${hit.closed_ts}`} label="命中卡片">
              <Module.HitCard hit={hit} onSelect={onSelect} onInspect={onInspect} />
            </RuleErrorBoundary>
          ))}
        </div>
        {Object.keys(scanErrors).length > 0 && <details><summary className="text-sm">未能评估 {Object.keys(scanErrors).length} 项</summary><ul className="text-sm text-slate-400">{Object.entries(scanErrors).map(([key, msg]) => <li key={key}>{key}：{msg}</li>)}</ul></details>}
      </>}
      {item && tab === 'history' && <div className="space-y-3">
        <div className="panel flex flex-wrap items-center gap-3 p-3">
          <label className="flex items-center gap-2 text-xs text-slate-300">
            标的筛选
            <input className="input !py-1.5 text-xs" value={filterSymbol} onChange={e => setFilterSymbol(e.target.value)} placeholder="如 NVDA" />
          </label>
          <label className="flex items-center gap-2 text-xs text-slate-300">
            阶段
            <select className="input !py-1.5 text-xs" value={filterStage} onChange={e => setFilterStage(e.target.value as 'all' | 'confirmed' | 'preview')}>
              <option value="all">全部</option>
              <option value="confirmed">已确认</option>
              <option value="preview">预提醒</option>
            </select>
          </label>
        </div>
        {!filteredHistory.length && <p className="text-sm text-slate-400">暂无匹配的触发记录。</p>}
        {filteredHistory.map(e => (
          <RuleErrorBoundary key={`${e.hit.symbol}:${e.hit.closed_ts}:${e.hit.stage}`} resetKey={`${selected}:${e.hit.symbol}:${e.hit.closed_ts}`} label="历史卡片">
            <Module.HitCard hit={e.hit} onSelect={onSelect} onInspect={onInspect} />
          </RuleErrorBoundary>
        ))}
      </div>}
    </section>
  </main>
}
