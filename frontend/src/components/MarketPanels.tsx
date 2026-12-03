import { memo, useState, type FormEvent } from 'react'
import { Activity, Bell, List, Plus, RotateCcw, Trash2 } from 'lucide-react'
import { fmt, signed, sourceNames, trend, type AlertDraft, type AlertItem, type Quote, type WatchlistItem } from '../api'

export function SourceBadge({ source, short = false }: { source?: Quote['source']; short?: boolean }) {
  return <span className={`source ${source === 'mock' ? 'source-mock' : source ? 'source-live' : ''}`}>{source ? short ? { yahoo: 'YAHOO', finnhub: 'FINN', mock: 'MOCK' }[source] : sourceNames[source] : '等待数据'}</span>
}

const WatchRow = memo(function WatchRow({ symbol, selected, quote, select, remove }: {
  symbol: string; selected: boolean; quote?: Quote; select: (symbol: string) => void; remove: (symbol: string) => void;
}) {
  return <li className="watch-row" data-selected={selected}>
    <button className="watch-select" onClick={() => select(symbol)} aria-pressed={selected}>
      <span className="min-w-0"><b className="block truncate font-mono text-slate-100" title={symbol}>{symbol}</b><SourceBadge source={quote?.source} short /></span>
      <span className="text-right font-mono text-xs"><b className="mb-0.5 block text-slate-100">{fmt(quote?.price)}</b><span className={`change-pill ${trend(quote?.change_percent)}`}>{signed(quote?.change_percent, '%')}</span></span>
    </button>
    <button className="icon watch-remove" aria-label={`移除 ${symbol}`} onClick={() => remove(symbol)}><Trash2 size={13} /></button>
  </li>
})

export const Watchlist = memo(function Watchlist({ items, selected, quotes, select, add, remove }: {
  items: WatchlistItem[]; selected: string; quotes: Record<string, Quote>; select: (symbol: string) => void;
  add: (symbol: string) => Promise<boolean>; remove: (symbol: string) => void;
}) {
  const [value, setValue] = useState(''), [busy, setBusy] = useState(false)
  async function submit(event: FormEvent) {
    event.preventDefault(); if (!value.trim() || busy) return
    setBusy(true)
    try { if (await add(value.trim())) setValue('') }
    finally { setBusy(false) }
  }
  return <section className="panel self-start overflow-hidden">
    <div className="panel-title"><List size={16} /> 自选股 <span className="ml-auto text-xs text-slate-400">{items.length} 个标的</span></div>
    <form className="flex gap-1.5 p-3" onSubmit={submit}>
      <input aria-label="输入美股代码" className="min-w-0 flex-1 font-mono uppercase" value={value} onChange={event => setValue(event.target.value.toUpperCase())} maxLength={15} placeholder="如 AMZN" required />
      <button className="button" aria-label="添加到自选股" disabled={busy}><Plus size={15} /></button>
    </form>
    <ul className="watch-list">
      {items.map(({ symbol }) => <WatchRow key={symbol} symbol={symbol} selected={selected === symbol} quote={quotes[symbol]} select={select} remove={remove} />)}
    </ul>
    {!items.length && <p className="muted p-3">添加股票代码开始看盘。</p>}
    <p className="muted border-t border-edge p-3">USD · 行情可有延迟，以券商报价为准。</p>
  </section>
}, (a, b) => a.items === b.items && a.selected === b.selected && a.select === b.select && a.add === b.add && a.remove === b.remove &&
  (a.quotes === b.quotes || a.items.every(({ symbol }) => a.quotes[symbol] === b.quotes[symbol])))

const compactNumber = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 })
const compact = (value: number | null | undefined) => value == null ? '—' : compactNumber.format(value)
const eastTime = new Intl.DateTimeFormat('zh-CN', { timeZone: 'America/New_York', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' })

export const Snapshot = memo(function Snapshot({ symbol, quote }: { symbol: string; quote?: Quote }) {
  const total = (quote?.bid_size ?? 0) + (quote?.ask_size ?? 0)
  const demand = total && quote?.bid_size != null && quote.ask_size != null ? quote.bid_size / total * 100 : null
  return <section className="panel overflow-hidden">
    <div className="panel-title"><Activity size={16} /> 行情摘要 <span className="ml-auto text-xs text-slate-400">{quote ? `${eastTime.format(new Date(quote.updated_at))} ET` : '—'}</span></div>
    <div className="snapshot-hero">
      <div><p className="mb-1 font-mono text-sm font-bold tracking-wider text-sky-300">{symbol} <span className="font-normal text-slate-400">· USD</span></p><p className="font-mono text-3xl font-semibold leading-none tracking-tight text-slate-100">{fmt(quote?.price)}</p></div>
      <div className={`change-pill self-end font-mono text-xs ${trend(quote?.change)}`}>{signed(quote?.change)} ({signed(quote?.change_percent, '%')})</div>
      <div className="ml-auto self-start"><SourceBadge source={quote?.source} /></div>
    </div>
    <dl className="quote-metrics" aria-label="报价数据">
      {[
        ['今开', fmt(quote?.open)], ['最高', fmt(quote?.high)], ['最低', fmt(quote?.low)], ['昨收', fmt(quote?.prev_close)], ['成交量', compact(quote?.volume)],
        ['市值', compact(quote?.market_cap)], ['市盈率 PE', fmt(quote?.pe_ratio)], ['52 周高', fmt(quote?.week52_high)], ['52 周低', fmt(quote?.week52_low)],
      ].map(([label, value]) => <div key={label}><dt className="text-xs text-slate-400">{label}</dt><dd className="font-mono text-xs text-slate-100">{value}</dd></div>)}
    </dl>
    <div className="border-t border-edge bg-base/40 p-3">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-xs"><b className="text-slate-300">L1 盘口</b><span className="rise">买一 {fmt(quote?.bid, 4)} / {fmt(quote?.bid_size, 0)}</span><span className="fall">卖一 {fmt(quote?.ask, 4)} / {fmt(quote?.ask_size, 0)}</span><span className="text-slate-400">价差 {fmt(quote?.spread, 4)}</span></div>
      {demand == null ? <p className="muted">来源未提供完整买卖量，无法计算买卖力道。</p> : <div className="flex items-center gap-2 text-xs"><span className="rise">{Math.round(demand)}%</span><div className="bg-fall h-1.5 flex-1 overflow-hidden rounded"><div className="bg-rise h-full" style={{ width: `${demand}%` }} /></div><span className="fall">{100 - Math.round(demand)}%</span></div>}
    </div>
  </section>
})

export const AlertsPanel = memo(function AlertsPanel({ symbol, alerts, add, reset, remove }: {
  symbol: string; alerts: AlertItem[]; add: (value: AlertDraft) => Promise<boolean>; reset: (id: number) => void; remove: (id: number) => void;
}) {
  const [condition, setCondition] = useState<AlertDraft['condition']>('above')
  const [target, setTarget] = useState(''), [note, setNote] = useState(''), [busy, setBusy] = useState(false)
  return <section className="panel">
    <div className="panel-title"><Bell size={16} /> 价格预警 <span className="ml-auto font-mono text-xs text-sky-300">{symbol}</span></div>
    <form className="flex flex-wrap items-center gap-2 p-3" onSubmit={async event => {
      event.preventDefault(); if (busy) return
      setBusy(true)
      try { if (await add({ symbol, condition, target_price: Number(target), note })) { setTarget(''); setNote('') } }
      finally { setBusy(false) }
    }}>
      <select aria-label="预警条件" value={condition} onChange={event => setCondition(event.target.value as typeof condition)}><option value="above">达到或高于 ≥</option><option value="below">达到或低于 ≤</option></select>
      <input aria-label="目标价 USD" min="0.0001" step="any" type="number" className="w-28" placeholder="目标价 USD" required value={target} onChange={event => setTarget(event.target.value)} />
      <input aria-label="预警备注" className="min-w-[110px] flex-1" placeholder="备注（选填）" maxLength={500} value={note} onChange={event => setNote(event.target.value)} />
      <button disabled={busy} className="primary"><Plus size={14} /> 添加</button>
    </form>
    {alerts.length === 0 && <p className="muted px-3 pb-3">此标的尚无预警。保持工作区连接以监测价格。</p>}
    <ul className="divide-y divide-edge">{alerts.map(alert => <li className="flex items-center gap-2 border-t border-edge px-3 py-2 text-xs" key={alert.id}>
      <span className="font-mono">{alert.condition === 'above' ? '≥' : '≤'} ${fmt(alert.target_price, 4)}</span>
      <span className={alert.triggered ? 'text-amber-300' : 'text-sky-300'}>{alert.triggered ? '已触发' : '监测中'}</span>
      <span className="flex-1 break-all text-slate-400">{alert.note}</span>
      <button className="icon" aria-label={`重置预警 ${alert.id}`} disabled={!alert.triggered} onClick={() => reset(alert.id)}><RotateCcw size={13} /></button>
      <button className="icon" aria-label={`删除预警 ${alert.id}`} onClick={() => remove(alert.id)}><Trash2 size={13} /></button>
    </li>)}</ul>
  </section>
})
