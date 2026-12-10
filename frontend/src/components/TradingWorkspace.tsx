import { memo, useCallback, useEffect, useState } from 'react'
import { Calculator, ClipboardCopy, ExternalLink, Landmark, ListChecks, Pause, Play, RotateCcw, Timer, Trash2 } from 'lucide-react'
import { fmt, type Plan, type PlanDraft, type Position, type Quote } from '../api'
import { chime, enableAudio } from '../utils/audio'
import PositionsPanel from './PositionsPanel'

const CYCLE = 600_000
const HSBC = 'https://www.hsbc.com.hk/zh-hk/'

export function openHsbc(notify: (text: string) => void) {
  const width = Math.floor(screen.availWidth / 2)
  const area = screen as Screen & { availLeft?: number; availTop?: number }
  const left = (area.availLeft ?? 0) + width
  const handle = window.open(HSBC, 'hsbc_hk_trade', `popup=yes,left=${left},top=${area.availTop ?? 0},width=${width},height=${screen.availHeight}`)
  if (!handle) return notify('弹窗被拦截。请允许本站弹窗，或手动打开汇丰官网。')
  // 只管理刚打开的窗口，不访问网银页面 DOM；切断跨站 opener 引用。
  handle.opener = null
  handle.focus()
}

const SessionTimer = memo(function SessionTimer() {
  const [left, setLeft] = useState(CYCLE), [deadline, setDeadline] = useState<number | null>(null), [due, setDue] = useState(false)
  useEffect(() => {
    if (deadline === null) return
    function tick() {
      if (deadline === null) return
      const remaining = deadline - Date.now()
      if (remaining > 0) { setLeft(remaining); return }
      // 以真实截止时间为准，切到网银标签页后也不会累积计时误差。
      chime('timer'); setDue(true)
      const next = CYCLE - (Math.abs(remaining) % CYCLE)
      setLeft(next); setDeadline(Date.now() + next)
    }
    const id = window.setInterval(tick, 250)
    document.addEventListener('visibilitychange', tick)
    return () => { clearInterval(id); document.removeEventListener('visibilitychange', tick) }
  }, [deadline])
  const seconds = Math.ceil(left / 1000)
  return <section className={`panel ${due ? '!border-amber-400/80' : ''}`}>
    <div className="panel-title"><Timer size={16} /> 网银会话提醒 <span className="ml-auto text-xs text-slate-400">10 分钟循环</span></div>
    <div className="space-y-3 p-4">
      <div className={`font-mono text-3xl font-semibold tracking-tight ${due ? 'text-amber-300' : 'text-slate-50'}`}>{String(Math.floor(seconds / 60)).padStart(2, '0')}:{String(seconds % 60).padStart(2, '0')}</div>
      <div className="h-1.5 overflow-hidden rounded-full bg-white/[0.08]"><div className={`h-full rounded-full transition-[width] duration-200 ${due ? 'bg-amber-400' : 'bg-[#0a84ff]'}`} style={{ width: `${left / CYCLE * 100}%` }} /></div>
      {due ? <p role="status" className="text-xs text-amber-300">请去右侧汇丰页面手动确认会话。<button className="ml-2 underline" onClick={() => setDue(false)}>知道了</button></p> : <p className="muted">仅提醒，不会自动点击或延长会话。</p>}
      <div className="flex gap-2">
        <button className="button" onClick={() => {
          void enableAudio().catch(() => undefined)
          if (deadline !== null) { setLeft(Math.max(1, deadline - Date.now())); setDeadline(null) }
          else setDeadline(Date.now() + left)
        }}>{deadline === null ? <><Play size={14} /> 开启 / 继续</> : <><Pause size={14} /> 暂停</>}</button>
        <button className="button" onClick={() => { setLeft(CYCLE); setDue(false); if (deadline !== null) setDeadline(Date.now() + CYCLE) }}><RotateCcw size={14} /> 重置</button>
      </div>
    </div>
  </section>
})

type TradingQuote = Pick<Quote, 'source' | 'price'> & Partial<Pick<Quote, 'bid' | 'ask'>>
const CalculatorPanel = memo(function CalculatorPanel({ symbol, quote, commission, trade25Enabled, trade25RemainingUsd, copy, save }: {
  symbol: string; quote?: TradingQuote; commission: number; trade25Enabled: boolean; trade25RemainingUsd: number; copy: (value: string, label: string) => void; save: (value: PlanDraft) => Promise<void>; 
}) {
  const [side, setSide] = useState<PlanDraft['side']>('BUY'), [order, setOrder] = useState<PlanDraft['order_type']>('LIMIT')
  const [limit, setLimit] = useState(''), [budget, setBudget] = useState('1000'), [stop, setStop] = useState(''), [take, setTake] = useState(''), [note, setNote] = useState('')
  const [saving, setSaving] = useState(false)
  const [inputMode, setInputMode] = useState<'shares' | 'budget'>('shares'), [shareInput, setShareInput] = useState('')
  const price = order === 'LIMIT' ? Number(limit) : quote?.price ?? 0
  const validPrice = Number.isFinite(price) && price > 0
  // 用整数精度消除常见的浮点边界误差，同时保留报价的亚分精度。
  const units = (value: number) => Math.round(value * 1_000_000)
  const budgetValue = Number(budget)
  const shareValue = Number(shareInput)
  const shares = inputMode === 'shares'
    ? (Number.isSafeInteger(shareValue) && shareValue > 0 ? shareValue : 0)
    : validPrice && Number.isFinite(budgetValue) && budgetValue > 0
      ? Math.floor(units(price) > 0 ? units(budgetValue) / units(price) : budgetValue / price) : 0
  const notional = validPrice && shares > 0 ? shares * price : 0
  const switchMode = (mode: 'shares' | 'budget') => {
    if (mode === inputMode) return
    if (mode === 'shares' && shares > 0) setShareInput(String(shares))
    if (mode === 'budget' && notional > 0 && Number.isFinite(notional)) setBudget(String(Math.ceil(notional * 100) / 100))
    setInputMode(mode)
  }
  const withinTrade25 = trade25Enabled && validPrice && shares > 0 && notional <= trade25RemainingUsd
  const commissionText = !trade25Enabled ? `${fmt(commission)}` : shares === 0
    ? `$0.00 (剩余额度 ${fmt(trade25RemainingUsd, 0)})`
    : withinTrade25 ? '$0.00 (Trade25 免佣)' : `${fmt(commission)} (超免佣额度)`
  const stopPrice = stop ? Number(stop) : null, takePrice = take ? Number(take) : null
  const direction = side === 'BUY' ? 1 : -1
  const risk = validPrice && stopPrice !== null ? (price - stopPrice) * direction : null
  const reward = validPrice && takePrice !== null ? (takePrice - price) * direction : null
  const invalidRisk = (risk != null && (risk <= 0 || !stopPrice || !Number.isFinite(stopPrice))) || (reward != null && (reward <= 0 || !takePrice || !Number.isFinite(takePrice)))
  const valid = validPrice && shares >= 1 && shares <= 2_147_483_647 && !invalidRisk
  const draft: PlanDraft = { symbol, side, order_type: order, price, shares, stop_loss: stopPrice, take_profit: takePrice, note }
  const rawLimit = validPrice ? String(price) : ''
  const memo = `${quote?.source === 'mock' ? '【模拟行情，仅供演示】\n' : ''}${symbol} | ${side} | ${order} | ${shares} 股\n${order === 'LIMIT' ? '限价' : '参考现价'}: USD ${rawLimit}\n止损: ${stop || '未设'} | 止盈: ${take || '未设'}${note ? `\n备注: ${note}` : ''}`

  return <section className="panel">
    <div className="panel-title"><Calculator size={16} /> 快速下单计算器 <span className="ml-auto font-mono text-xs text-sky-300">{symbol}</span></div>
    <form className="space-y-3 p-4" onSubmit={async event => {
      event.preventDefault(); if (!valid || saving) return
      setSaving(true); try { await save(draft) } finally { setSaving(false) }
    }}>
      <div className="grid grid-cols-2 gap-2">
        <label className="field">方向<select value={side} onChange={event => setSide(event.target.value as typeof side)}><option value="BUY">买入 BUY</option><option value="SELL">卖出 SELL</option></select></label>
        <label className="field">委托类型<select value={order} onChange={event => setOrder(event.target.value as typeof order)}><option value="LIMIT">限价 LIMIT</option><option value="MARKET">市价 MARKET</option></select></label>
      </div>
      <label className="field">{order === 'LIMIT' ? '限价（USD）' : '市价估算使用最新报价（USD）'}<input type="number" min="0.01" step="any" required={order === 'LIMIT'} readOnly={order === 'MARKET'} value={order === 'LIMIT' ? limit : quote?.price ?? ''} onChange={event => setLimit(event.target.value)} placeholder="0.00" /></label>
      <div className="flex flex-wrap gap-1.5">
        {([['现价', quote?.price], ['卖一价', quote?.ask], ['买一价', quote?.bid]] as const).map(([label, value]) => <button type="button" className="chip" key={label} disabled={!value} onClick={() => { setLimit(String(value)); setOrder('LIMIT') }}>{label}</button>)}
      </div>
      <div className="segmented-control grid w-full grid-cols-2" role="group" aria-label="输入模式">
        <button type="button" aria-pressed={inputMode === 'shares'} onClick={() => switchMode('shares')}>按股数</button>
        <button type="button" aria-pressed={inputMode === 'budget'} onClick={() => switchMode('budget')}>按预算</button>
      </div>
      {inputMode === 'shares' ? <>
        <label className="field">股数<input required type="number" min="1" step="1" value={shareInput} onChange={event => setShareInput(event.target.value)} placeholder="输入股数" /></label>
        <div className="flex flex-wrap gap-1.5">{[10, 25, 50, 100].map(value => <button type="button" className="chip" key={value} onClick={() => setShareInput(String(value))}>{value} 股</button>)}</div>
      </> : <>
        <label className="field">投入预算 / 名义金额（USD）<input required type="number" min="0.01" step="0.01" value={budget} onChange={event => setBudget(event.target.value)} /></label>
        {validPrice && shares < 1 && <p className="muted !text-amber-300">当前预算不足 1 股。</p>}
      </>}
      <div className="grid grid-cols-2 gap-2">
        <label className="field">止损价<input type="number" min="0.01" step="any" value={stop} onChange={event => setStop(event.target.value)} placeholder="可选" /></label>
        <label className="field">止盈价<input type="number" min="0.01" step="any" value={take} onChange={event => setTake(event.target.value)} placeholder="可选" /></label>
      </div>
      {invalidRisk && <p className="muted !text-amber-300">买入应为止损 &lt; 参考价 &lt; 止盈，卖出方向相反。</p>}
      <dl className="grid grid-cols-2 gap-2.5 rounded-xl border border-white/[0.07] bg-black/25 p-3 text-xs">
        {[['估算股数', inputMode === 'shares' || validPrice ? fmt(shares, 0) : '—'], ['估算成交额', validPrice && shares > 0 ? `${fmt(notional)}` : '—'], ['最低佣金参考', commissionText], ['止损估算亏损', risk && risk > 0 && shares > 0 ? `$${fmt(risk * shares)}` : '—'], ['盈亏比（R:R）', risk && reward && !invalidRisk ? `1 : ${fmt(reward / risk)}` : '—']].map(([label, value]) => <div key={label}><dt className="text-slate-400">{label}</dt><dd className="mt-0.5 font-mono text-sm text-slate-100">{value}</dd></div>)}
      </dl>
      {withinTrade25 && <p className="muted !text-emerald-300">预计本次后剩余免佣额度 ${fmt(trade25RemainingUsd - notional)}</p>}
      <p className="muted">股数不含佣金；止损亏损不含费用及滑点，不是实际亏损上限。</p>
      {quote?.source === 'mock' && <p className="muted !text-amber-300">当前价格来自模拟行情，请勿用于真实下单。</p>}
      <label className="field">交易备注<input value={note} onChange={event => setNote(event.target.value)} placeholder="可选" maxLength={500} /></label>
      <div className="flex flex-wrap gap-1.5">
        {[['代码', symbol], ['限价', order === 'LIMIT' ? rawLimit : ''], ['股数', shares > 0 ? String(shares) : ''], ['完整下单备忘', valid ? memo : '']].map(([label, value]) => <button disabled={!value} key={label} type="button" className="chip inline-flex items-center gap-1" onClick={() => copy(value, label)}><ClipboardCopy size={12} />{label}</button>)}
      </div>
      <button disabled={!valid || saving} className="primary w-full justify-center">{saving ? '保存中…' : '保存到交易计划'}</button>
    </form>
  </section>
})

const TradePlans = memo(function TradePlans({ plans, remove }: { plans: Plan[]; remove: (id: number) => void }) {
  return <section className="panel">
    <div className="panel-title"><ListChecks size={16} /> 交易计划 <span className="ml-auto text-xs text-slate-400">{plans.length}</span></div>
    {!plans.length && <p className="muted p-4">尚无交易计划。</p>}
    <ul className="divide-y divide-white/[0.05]">{plans.map(plan => <li className="flex items-start justify-between gap-2 p-4 text-xs transition-colors hover:bg-white/[0.02]" key={plan.id}>
      <div className="min-w-0 space-y-1"><p className="font-mono text-sm font-medium text-slate-100">{plan.symbol} · {plan.side} · {plan.order_type}</p><p>{fmt(plan.shares, 0)} 股 × ${fmt(plan.price)}</p><p className="text-slate-400">止损 {fmt(plan.stop_loss)} / 止盈 {fmt(plan.take_profit)}</p>{plan.note && <p className="break-words text-slate-400">{plan.note}</p>}</div>
      <button className="icon" aria-label={`删除 ${plan.symbol} 交易计划 ${plan.id}`} onClick={() => remove(plan.id)}><Trash2 size={14} /></button>
    </li>)}</ul>
  </section>
})

export default memo(function TradingWorkspace({ symbol, quote, quotes, positions, selectSymbol, onPositionsChange, onRefreshPositions, commission, trade25Enabled, trade25RemainingUsd, plans, notify, save, remove }: {
  symbol: string; quote?: TradingQuote; quotes: Record<string, Quote>; positions: Position[];
  selectSymbol: (symbol: string) => void; onPositionsChange: (next: Position[], message?: string) => void;
  onRefreshPositions: () => Promise<void>;
  commission: number; trade25Enabled: boolean; trade25RemainingUsd: number; plans: Plan[];
  notify: (value: string) => void; save: (draft: PlanDraft) => Promise<void>; remove: (id: number) => void;
}) {
  const copy = useCallback(async (value: string, label: string) => {
    try { await navigator.clipboard.writeText(value); notify(`已复制：${label}`) }
    catch { notify('无法访问剪贴板，请检查浏览器权限。') }
  }, [notify])
  return <aside className="min-w-0 space-y-4">
    <section className="panel overflow-hidden">
      <div className="panel-title"><Landmark size={16} /> 汇丰香港 <span className="ml-auto rounded-full bg-rose-400/15 px-2.5 py-0.5 text-[11px] font-medium text-rose-200">工作区 B</span></div>
      <div className="space-y-2.5 p-4">
        <button className="hsbc w-full justify-center" onClick={() => openHsbc(notify)}><ExternalLink size={15} /> 右半屏打开汇丰网银</button>
        <p className="muted">仅打开汇丰官网，不读取账号、不自动下单。若浏览器不支持定位，请用 Windows 贴靠手动分屏。</p>
        <a className="text-xs text-sky-300 hover:underline" href={HSBC} target="_blank" rel="noopener noreferrer">在新标签打开官网</a>
      </div>
    </section>
    <PositionsPanel positions={positions} quotes={quotes} selected={symbol} select={selectSymbol} onChange={onPositionsChange} onRefresh={onRefreshPositions} notify={notify} />
    <SessionTimer />
    <CalculatorPanel key={symbol} symbol={symbol} quote={quote} commission={commission} trade25Enabled={trade25Enabled} trade25RemainingUsd={trade25RemainingUsd} save={save} copy={(value, label) => void copy(value, label)} />
    <TradePlans plans={plans} remove={remove} />
  </aside>
})
