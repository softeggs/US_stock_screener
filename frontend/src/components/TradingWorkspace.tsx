import { memo, useEffect, useState } from 'react'
import { ExternalLink, ListChecks, Pause, Play, RotateCcw, Timer, Trash2 } from 'lucide-react'
import { fmt, type Plan, type Position, type Quote } from '../api'
import { chime, enableAudio } from '../utils/audio'
import PositionsPanel from './PositionsPanel'

const CYCLE = 600_000
const HSBC = 'https://www.hsbc.com.hk/zh-hk/'

declare global {
  interface Window { screenerDesktop?: { openHsbc: () => Promise<void> } }
}

export function openHsbc(notify: (text: string) => void) {
  if (window.screenerDesktop) {
    // 桌面端使用 Chrome，便于使用已安装的汇丰同步助手。
    void window.screenerDesktop.openHsbc().catch(() => notify('无法使用 Chrome 打开汇丰官网，请检查 Chrome 是否已安装。'))
    return
  }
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
      {due ? <p role="status" className="text-xs text-amber-300">请去汇丰页面手动确认会话。<button className="ml-2 underline" onClick={() => setDue(false)}>知道了</button></p> : <p className="muted">仅提醒，不会自动点击或延长会话。</p>}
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

const TradePlans = memo(function TradePlans({ plans, remove, privacyMode = false }: { plans: Plan[]; remove: (id: number) => void; privacyMode?: boolean }) {
  return <section className="panel">
    <div className="panel-title"><ListChecks size={16} /> 交易计划 <span className="ml-auto text-xs text-slate-400">{privacyMode ? '已隐藏' : plans.length}</span></div>
    {privacyMode ? (
      <p className="muted p-4">防窥模式下已隐藏交易计划明细。</p>
    ) : <>
      {!plans.length && <p className="muted p-4">尚无交易计划。</p>}
      <ul className="divide-y divide-white/[0.05]">{plans.map(plan => <li className="flex items-start justify-between gap-2 p-4 text-xs transition-colors hover:bg-white/[0.02]" key={plan.id}>
        <div className="min-w-0 space-y-1"><p className="font-mono text-sm font-medium text-slate-100">{plan.symbol} · {plan.side} · {plan.order_type}</p><p>{fmt(plan.shares, 0)} 股 × ${fmt(plan.price)}</p><p className="text-slate-400">止损 {fmt(plan.stop_loss)} / 止盈 {fmt(plan.take_profit)}</p>{plan.note && <p className="break-words text-slate-400">{plan.note}</p>}</div>
        <button className="icon" aria-label={`删除 ${plan.symbol} 交易计划 ${plan.id}`} onClick={() => remove(plan.id)}><Trash2 size={14} /></button>
      </li>)}</ul>
    </>}
  </section>
})

export default memo(function TradingWorkspace({ symbol, quotes, positions, selectSymbol, onPositionsChange, onRefreshPositions, plans, notify, remove, onTrade, checkingBank = false, privacyMode = false, onTogglePrivacy }: {
  symbol: string; quotes: Record<string, Quote>; positions: Position[];
  selectSymbol: (symbol: string) => void; onPositionsChange: (next: Position[], message?: string) => void;
  onRefreshPositions: () => Promise<void>;
  plans: Plan[]; notify: (value: string) => void; remove: (id: number) => void;
  onTrade: (symbol: string) => void; checkingBank?: boolean;
  privacyMode?: boolean; onTogglePrivacy?: () => void;
}) {
  return <aside className="min-w-0">
    <PositionsPanel positions={positions} quotes={quotes} selected={symbol} select={selectSymbol} onChange={onPositionsChange} onRefresh={onRefreshPositions} notify={notify} onTrade={onTrade} checkingBank={checkingBank} privacyMode={privacyMode} onTogglePrivacy={onTogglePrivacy} />
    {!window.screenerDesktop && <a className="button justify-center" href={HSBC} target="_blank" rel="noopener noreferrer"><ExternalLink size={14} /> 在新标签打开汇丰网银</a>}
    <SessionTimer />
    <TradePlans plans={plans} remove={remove} privacyMode={privacyMode} />
  </aside>
})
