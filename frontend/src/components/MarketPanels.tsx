import { memo, useState, type FormEvent } from 'react'
import { Bell, List, Pin, Plus, RotateCcw, Search, ShoppingBag, Trash2 } from 'lucide-react'
import { fmt, signed, sourceNames, timeZones, trend, type AlertDraft, type AlertItem, type CrossPrediction, type Quote, type TimeZoneMode, type WatchlistItem } from '../api'
import { CrossPredictorCard } from './CrossPredictorCard'
import { PriceFlip } from './PriceFlip'
import { moveQuoteSpotlight } from './TerminalMotion'

export function SourceBadge({ source, short = false }: { source?: Quote['source']; short?: boolean }) {
  return <span className={`source ${source === 'mock' ? 'source-mock' : source ? 'source-live' : ''}`}>{source ? short ? { alpaca: 'ALPACA', yahoo: 'YAHOO', finnhub: 'FINN', mock: 'MOCK', local: 'LOCAL' }[source] : sourceNames[source] : '等待数据'}</span>
}

const WatchRow = memo(function WatchRow({ symbol, selected, held, quote, enterDelay, select, remove, onTrade }: {
  symbol: string; selected: boolean; held: boolean; quote?: Quote; enterDelay: number; select: (symbol: string) => void; remove: (symbol: string) => void; onTrade?: (symbol: string) => void;
}) {
  return <li className="watch-row" data-selected={selected} style={{ animationDelay: `${enterDelay}ms` }}>
    <button className="watch-select" onClick={() => select(symbol)} aria-pressed={selected}>
      <span className="min-w-0">
        <b className="block truncate text-[15px] font-semibold tracking-tight text-white" title={symbol}>{symbol}</b>
        <span className="mt-0.5 block text-[10px] font-medium tracking-wide text-zinc-400">{quote?.source ? { alpaca: 'Alpaca', yahoo: 'Yahoo', finnhub: 'Finnhub', mock: '模拟', local: '本地' }[quote.source] : '等待数据'}</span>
      </span>
      <span className="text-right font-mono text-xs">
        <b className="mb-1 block text-[13px] font-semibold text-zinc-100"><PriceFlip key={symbol} value={quote?.price} /></b>
        <span className={`change-pill ${trend(quote?.change_percent)}`}>{signed(quote?.change_percent, '%')}</span>
      </span>
    </button>
    {onTrade && (
      <button
        type="button"
        className="icon watch-trade"
        title={held ? `快速买卖 ${symbol}` : `通过汇丰自选买入 ${symbol}`}
        aria-label={held ? `买卖 ${symbol}` : `买入 ${symbol}`}
        onClick={() => onTrade(symbol)}
      >
        <ShoppingBag size={13} />
      </button>
    )}
    <button className="icon watch-remove" aria-label={`移除 ${symbol}`} onClick={() => remove(symbol)}><Trash2 size={13} /></button>
  </li>
})

export const Watchlist = memo(function Watchlist({ items, selected, quotes, select, add, remove, onTrade, heldSymbols }: {
  items: WatchlistItem[]; selected: string; quotes: Record<string, Quote>; select: (symbol: string) => void;
  add: (symbol: string) => Promise<boolean>; remove: (symbol: string) => void;
  onTrade?: (symbol: string) => void; heldSymbols?: ReadonlySet<string>;
}) {
  const [value, setValue] = useState(''), [busy, setBusy] = useState(false)
  async function submit(event: FormEvent) {
    event.preventDefault(); if (!value.trim() || busy) return
    setBusy(true)
    try { if (await add(value.trim())) setValue('') }
    finally { setBusy(false) }
  }
  return <section className="panel watchlist-sticky self-start overflow-hidden">
    <div className="panel-title"><List size={16} /> 自选股 <span className="ml-auto text-xs font-normal text-zinc-400">{items.length}</span></div>
    <form className="flex items-center gap-1.5 p-3" onSubmit={submit}>
      <div className="relative min-w-0 flex-1">
        <Search size={13} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
        <input aria-label="输入美股代码" className="w-full !rounded-full !pl-8 !pr-3 font-mono text-xs uppercase" value={value} onChange={event => setValue(event.target.value.toUpperCase())} maxLength={15} placeholder="搜索代码 如 AMZN" required />
      </div>
      <button className="button !px-2.5" aria-label="添加到自选股" disabled={busy}><Plus size={15} /></button>
    </form>
    <ul className="watch-list">
      {items.map(({ symbol }, index) => <WatchRow key={symbol} symbol={symbol} selected={selected === symbol} held={Boolean(heldSymbols?.has(symbol))} quote={quotes[symbol]} enterDelay={Math.min(index, 5) * 50} select={select} remove={remove} onTrade={onTrade} />)}
    </ul>
    {!items.length && <p className="muted p-4">添加股票代码开始看盘。</p>}
    <p className="muted border-t border-white/[0.06] px-4 py-3">行情可能延迟，以券商报价为准。</p>
  </section>
}, (a, b) => a.items === b.items && a.selected === b.selected && a.select === b.select && a.add === b.add && a.remove === b.remove && a.onTrade === b.onTrade && a.heldSymbols === b.heldSymbols &&
  (a.quotes === b.quotes || a.items.every(({ symbol }) => a.quotes[symbol] === b.quotes[symbol])))

const compactNumber = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 })
const compact = (value: number | null | undefined) => value == null ? '—' : compactNumber.format(value)
const quoteTime = {
  et: new Intl.DateTimeFormat('zh-CN', { timeZone: timeZones.et.zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }),
  cn: new Intl.DateTimeFormat('zh-CN', { timeZone: timeZones.cn.zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }),
}

export const Snapshot = memo(function Snapshot({ symbol, quote, loading = false, timeZone = 'et', prediction = null, onTrade, hasPosition = false }: { symbol: string; quote?: Quote; loading?: boolean; timeZone?: TimeZoneMode; prediction?: CrossPrediction | null; onTrade?: (symbol: string) => void; hasPosition?: boolean }) {
  const [pinned, setPinned] = useState(() => {
    try { return localStorage.getItem('snapshot_pinned') === '1' } catch { return false }
  })
  const togglePin = () => setPinned(prev => {
    const next = !prev
    try { localStorage.setItem('snapshot_pinned', next ? '1' : '0') } catch { /* ignore */ }
    return next
  })
  const total = (quote?.bid_size ?? 0) + (quote?.ask_size ?? 0)
  const demand = total && quote?.bid_size != null && quote.ask_size != null ? quote.bid_size / total * 100 : null
  return <section className={`panel snapshot-panel overflow-hidden ${pinned ? 'snapshot-sticky' : ''}`}>
    <div className="snapshot-meta">
      <h2 className="text-xl font-bold">{symbol}</h2>
      <span className="muted">USD · 美股</span>
      <span className="ml-auto text-xs text-slate-400">{quote ? `${quoteTime[timeZone].format(new Date(quote.updated_at))} ${timeZones[timeZone].short}` : '—'}</span>
      {onTrade && (
        <button
          type="button"
          className="chip active ml-1 inline-flex items-center gap-1"
          title={hasPosition ? `快速买卖 ${symbol}` : `通过汇丰自选买入 ${symbol}`}
          aria-label={hasPosition ? `买卖 ${symbol}` : `买入 ${symbol}`}
          onClick={() => onTrade(symbol)}
        >
          <ShoppingBag size={12} /> {hasPosition ? '买卖' : '买入'}
        </button>
      )}
      <button
        type="button"
        aria-pressed={pinned}
        title={pinned ? '取消置顶固定' : '置顶固定行情摘要'}
        aria-label={pinned ? '取消置顶固定' : '置顶固定行情摘要'}
        onClick={togglePin}
        className={`icon ml-1 ${pinned ? '!bg-[#0a84ff]/20 !text-[#0a84ff]' : ''}`}
      >
        <Pin size={14} className={pinned ? 'fill-current' : ''} />
      </button>
    </div>
    <div className="snapshot-hero snapshot-spotlight" onPointerMove={moveQuoteSpotlight}>
      <div className="min-w-0">
        {loading && !quote ? <div className="snapshot-price-loading" role="status">
          <span className="sr-only">正在加载 {symbol} 行情</span><span className="snapshot-shimmer" aria-hidden="true" />
        </div> : <div className="flex flex-wrap items-baseline gap-3">
          <p className="snapshot-price font-bold leading-none text-white"><PriceFlip key={symbol} value={quote?.price} /></p>
          <div className="flex items-center gap-2">
            <span className={`font-mono text-sm font-semibold ${trend(quote?.change)}`}>{signed(quote?.change)}</span>
            <span className={`change-pill font-mono text-xs ${trend(quote?.change)}`}>{signed(quote?.change_percent, '%')}</span>
          </div>
        </div>}
      </div>
      <div className="snapshot-book">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-semibold text-zinc-300">L1 盘口</span>
          <SourceBadge source={quote?.source} />
        </div>
        <div className="order-book">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
            <span className="rise">买一 {fmt(quote?.bid, 4)} / {fmt(quote?.bid_size, 0)}</span>
            <span className="fall">卖一 {fmt(quote?.ask, 4)} / {fmt(quote?.ask_size, 0)}</span>
            <span className="text-zinc-400">差 {fmt(quote?.spread, 4)}</span>
          </div>
          {demand == null ? (
            <p className="muted">来源未提供完整买卖量。</p>
          ) : (
            <div className="flex items-center gap-2 text-[11px] font-mono">
              <span className="rise font-medium">{Math.round(demand)}%</span>
              <div className="bg-fall/80 h-1.5 flex-1 overflow-hidden rounded-full">
                <div className="bg-rise h-full rounded-full transition-[width] duration-300 ease-out" style={{ width: `${demand}%` }} />
              </div>
              <span className="fall font-medium">{100 - Math.round(demand)}%</span>
            </div>
          )}
        </div>
      </div>
    </div>
    <dl className="quote-metrics" aria-label="报价数据">
      {[
        ['今开', fmt(quote?.open)], ['最高', fmt(quote?.high)], ['最低', fmt(quote?.low)], ['昨收', fmt(quote?.prev_close)], ['成交量', compact(quote?.volume)],
        ['市值', compact(quote?.market_cap)], ['市盈率 PE', fmt(quote?.pe_ratio)], ['52 周高', fmt(quote?.week52_high)], ['52 周低', fmt(quote?.week52_low)],
      ].map(([label, value]) => <div key={label}><dt className="text-xs text-slate-400">{label}</dt><dd className="font-mono text-xs text-slate-100">{value}</dd></div>)}
    </dl>
    <CrossPredictorCard prediction={prediction} embedded />
  </section>
})

export const AlertsPanel = memo(function AlertsPanel({ symbol, alerts, add, reset, remove }: {
  symbol: string; alerts: AlertItem[]; add: (value: AlertDraft) => Promise<boolean>; reset: (id: number) => void; remove: (id: number) => void;
}) {
  const [condition, setCondition] = useState<AlertDraft['condition']>('above')
  const [target, setTarget] = useState(''), [note, setNote] = useState(''), [busy, setBusy] = useState(false)
  const [askFeedback, setAskFeedback] = useState(true)
  return <section className="panel">
    <div className="panel-title"><Bell size={16} /> 价格预警 <span className="ml-auto font-mono text-xs text-sky-300">{symbol}</span></div>
    <form className="flex flex-wrap items-center gap-2 p-4" onSubmit={async event => {
      event.preventDefault(); if (busy) return
      setBusy(true)
      try { if (await add({ symbol, condition, target_price: Number(target), note, ask_feedback: askFeedback })) {
        setTarget(''); setNote(''); setAskFeedback(true)
      } }
      finally { setBusy(false) }
    }}>
      <select aria-label="预警条件" value={condition} onChange={event => setCondition(event.target.value as typeof condition)}><option value="above">达到或高于 ≥</option><option value="below">达到或低于 ≤</option></select>
      <input aria-label="目标价 USD" min="0.0001" step="any" type="number" className="w-28" placeholder="目标价 USD" required value={target} onChange={event => setTarget(event.target.value)} />
      <input aria-label="预警备注" className="min-w-[110px] flex-1" placeholder="备注（选填）" maxLength={500} value={note} onChange={event => setNote(event.target.value)} />
      <button disabled={busy} className="primary"><Plus size={14} /> 添加</button>
      <label className="flex w-full min-w-0 items-center gap-2 text-sm">
        <input type="checkbox" checked={askFeedback} onChange={event => setAskFeedback(event.target.checked)} />
        触发后附带选择反馈（按通知中心规则回传持仓 / 订单 / 知行双线图）
      </label>
    </form>
    {alerts.length === 0 && <p className="muted px-4 pb-4">此标的尚无预警。保持工作区连接以监测价格。</p>}
    <ul className="divide-y divide-white/[0.05]">{alerts.map(alert => <li className="flex items-center gap-2.5 border-t border-white/[0.06] px-4 py-2.5 text-xs transition-colors hover:bg-white/[0.02]" key={alert.id}>
      <span className="font-mono">{alert.condition === 'above' ? '≥' : '≤'} ${fmt(alert.target_price, 4)}</span>
      <span className={alert.triggered ? 'text-amber-300' : 'text-sky-300'}>{alert.triggered ? '已触发' : '监测中'}</span>
      {alert.ask_feedback && <span className="text-violet-300">可回复</span>}
      <span className="flex-1 break-all text-slate-400">{alert.note}</span>
      <button className="icon" aria-label={`重置预警 ${alert.id}`} disabled={!alert.triggered} onClick={() => reset(alert.id)}><RotateCcw size={13} /></button>
      <button className="icon" aria-label={`删除预警 ${alert.id}`} onClick={() => remove(alert.id)}><Trash2 size={13} /></button>
    </li>)}</ul>
  </section>
})
