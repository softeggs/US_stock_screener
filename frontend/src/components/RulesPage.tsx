import { useEffect, useState } from 'react'
import { api, errorText } from '../api'
import { ruleModule } from '../rules/registry'
import type { WatchRuleConfig, WatchRuleEvent, WatchRuleHit, WatchRuleItem, WatchRuleScanResult } from '../rules/types'

const scopes = [ ['watchlist','自选'], ['positions','持仓'], ['all','自选和持仓'], ['custom','自定义'] ] as const

export default function RulesPage({ events, onSelect }: { events: WatchRuleEvent[]; onSelect: (symbol: string) => void }) {
  const [items,setItems]=useState<WatchRuleItem[]>([])
  const [selected,select]=useState('')
  const [draft,setDraft]=useState<WatchRuleConfig>()
  const [symbols,setSymbols]=useState('')
  const [hits,setHits]=useState<WatchRuleHit[]>([])
  const [history,setHistory]=useState<WatchRuleEvent[]>([])
  const [busy,setBusy]=useState(false)
  const [status,setStatus]=useState('正在加载规则…')
  const [scanErrors,setScanErrors]=useState<Record<string,string>>({})
  const item=items.find(x=>x.definition.id===selected)

  function choose(row: WatchRuleItem) {
    select(row.definition.id); setDraft(row.config); setSymbols(row.config.custom_symbols.join(', ')); setHits([]); setScanErrors({}); setStatus('')
  }
  useEffect(()=>{
    const ctrl=new AbortController()
    Promise.all([api<WatchRuleItem[]>('/watch-rules','GET',undefined,ctrl.signal),api<WatchRuleEvent[]>('/watch-rules/events','GET',undefined,ctrl.signal)])
      .then(([rows,logs])=>{ if (!ctrl.signal.aborted) { setItems(rows); setHistory(logs); if (rows[0]) choose(rows[0]); else setStatus('暂无注册规则') } })
      .catch(e=>{ if (!ctrl.signal.aborted) setStatus(errorText(e)) })
    return ()=>ctrl.abort()
  },[])

  async function save(row: WatchRuleItem, config: WatchRuleConfig, selectCurrent=false) {
    setBusy(true); setStatus('')
    try {
      const updated=await api<WatchRuleItem>(`/watch-rules/${encodeURIComponent(row.definition.id)}`,'PUT',config)
      setItems(prev=>prev.map(x=>x.definition.id===updated.definition.id ? updated : x))
      if (selectCurrent) choose(updated)
      else if (selected===updated.definition.id) setDraft(prev=>prev && ({ ...prev, enabled: updated.config.enabled }))
      setStatus(`${updated.definition.name}配置已保存`)
    } catch(e) { setStatus(errorText(e)) } finally { setBusy(false) }
  }
  async function scan() {
    setBusy(true); setStatus('试扫中…'); setHits([]); setScanErrors({})
    try {
      const r=await api<WatchRuleScanResult>(`/watch-rules/${encodeURIComponent(selected)}/scan`,'POST',{})
      setHits(r.hits); setScanErrors(r.errors)
      setStatus(`试扫已结束：${r.hits.length} 条命中。使用已保存配置，不写触发历史。`)
    } catch(e) { setStatus(errorText(e)) } finally { setBusy(false) }
  }
  const Module=ruleModule(selected)
  const recent=Array.from(new Map([...events,...history].filter(e=>e.hit.rule_id===selected)
    .map(e=>[`${e.hit.symbol}:${e.hit.interval}:${e.hit.version}:${e.hit.closed_ts}:${e.hit.stage}`,e])).values()).slice(0,20)
  return <main className="mx-auto grid max-w-[1600px] gap-4 p-4 lg:grid-cols-[310px_minmax(0,1fr)]">
    <section className="space-y-3" aria-label="规则目录">
      <h1 className="text-xl font-semibold">看盘规则</h1>
      <p className="text-sm text-slate-400">各规则独立启停、配置和试扫。</p>
      {items.map(row=><article key={row.definition.id} className={`space-y-2 rounded-xl border p-3 ${selected===row.definition.id ? 'border-sky-500' : 'border-slate-500/30'}`}>
        <button type="button" className="block w-full text-left" disabled={busy} aria-pressed={selected===row.definition.id} onClick={()=>choose(row)}>
          <span className="block font-medium">{row.definition.name}</span>
          <span className="block text-xs text-slate-400">{row.definition.badge} · {row.config.enabled ? '已启用' : '已关闭'} · {row.definition.version}</span>
        </button>
        <code className="block break-all text-xs text-slate-400">rules/{row.definition.id}/</code>
        <button type="button" className="button" disabled={busy} onClick={()=>void save(row,{...row.config,enabled:!row.config.enabled})}>{row.config.enabled ? '关闭' : '启用'}</button>
      </article>)}
    </section>
    <section className="min-w-0 space-y-4">
      {status && <p role="status" className="text-sm text-slate-400">{status}</p>}
      {item && draft && <>
        <h2 className="text-lg font-semibold">{item.definition.name}</h2>
        <p className="text-sm text-slate-400">{item.definition.description}</p>
        <form className="space-y-4 rounded-xl border border-slate-500/30 p-4" onSubmit={event=>{
          event.preventDefault(); void save(item,{...draft,custom_symbols:symbols.toUpperCase().split(/[\s,，]+/).filter(Boolean)},true)
        }}>
          <fieldset disabled={busy} className="space-y-4">
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={draft.enabled} onChange={e=>setDraft({...draft,enabled:e.target.checked})} />启用实时提示</label>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="grid gap-1 text-sm">监控范围<select className="input" value={draft.scope} onChange={e=>setDraft({...draft,scope:e.target.value as WatchRuleConfig['scope']})}>{scopes.filter(([key])=>selected!=='defense_lines'||key!=='watchlist').map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
              <label className="grid gap-1 text-sm">冷却时间（分钟）<input className="input" type="number" required min={1} max={1440} value={draft.cooldown_minutes} onChange={e=>setDraft({...draft,cooldown_minutes:Number(e.target.value)})} /></label>
            </div>
            {draft.scope==='custom' && <label className="grid gap-1 text-sm">自定义代码（逗号或空格分隔）<input className="input" value={symbols} onChange={e=>setSymbols(e.target.value)} placeholder="AMD, NVDA" /></label>}
            <Module.ConfigPanel item={item} draft={draft} change={setDraft} />
            <div className="flex flex-wrap gap-2"><button className="button" type="submit">保存配置</button><button type="button" className="button" onClick={()=>void scan()}>立即试扫</button></div>
          </fieldset>
        </form>
        <div className="space-y-2"><h3 className="font-medium">试扫命中</h3>{!hits.length && <p className="text-sm text-slate-400">暂无命中结果。</p>}{hits.map(hit=><Module.HitCard key={`${hit.symbol}:${hit.closed_ts}:${hit.stage}`} hit={hit} onSelect={onSelect} />)}</div>
        {Object.keys(scanErrors).length>0 && <details><summary className="text-sm">未能评估 {Object.keys(scanErrors).length} 项</summary><ul className="text-sm text-slate-400">{Object.entries(scanErrors).map(([key,msg])=><li key={key}>{key}：{msg}</li>)}</ul></details>}
        <div className="space-y-2"><h3 className="font-medium">最近实时触发</h3>{!recent.length && <p className="text-sm text-slate-400">暂无历史。</p>}{recent.map(e=><Module.HitCard key={`${e.hit.symbol}:${e.hit.closed_ts}:${e.hit.stage}`} hit={e.hit} onSelect={onSelect} />)}</div>
      </>}
    </section>
  </main>
}
