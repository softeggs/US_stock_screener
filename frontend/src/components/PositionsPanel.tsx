import { memo, useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react'
import { Briefcase, Check, CircleAlert, ClipboardPaste, EyeOff, Lock, Pencil, Plus, RefreshCw, Terminal, Trash2, X } from 'lucide-react'
import HsbcSyncTime from './HsbcSyncTime'
import PositionCardList from './PositionCardList'
import { MarketValueCount, moveCardTilt } from './TerminalMotion'
import { refreshHsbc } from '../utils/hsbcRefresh'
import {
  api, errorText, fmt, signed, trend,
  type HsbcStatus, type Position, type PositionParseCandidate, type PositionParseResponse, type PositionSyncResponse, type PositionUpsert, type Quote,
  type TradeSubmission,
} from '../api'

const sourceBadge: Record<Position['source'], string> = {
  hsbc_sync: '汇丰同步',
  paste: '粘贴导入',
  manual: '手动录入',
}

interface ModalProps {
  defaultSymbol: string
  editing: Position | null
  close: () => void
  onSaved: (positions: Position[], message: string) => void
}

async function requireHsbcConnection() {
  const status = await api<HsbcStatus>('/hsbc/status', 'GET', undefined, AbortSignal.timeout(5000))
  if (status.extension_online === false) throw new Error('汇丰扩展未连接，请打开 Chrome 并确认扩展已启用。')
  if (status.diagnostic === 'trading_platform_initializing') throw new Error('股票交易平台正在准备，请稍后重新检查。')
  if (status.diagnostic === 'dashboard_authenticated') throw new Error('网银已登录，请在 Chrome 打开股票交易平台后重新检查。')
  if (status.status !== 'connected' || status.stale) throw new Error('汇丰未连接，请在 Chrome 手动登录或重新登录。')
}

function TradePreviewModal({ position, close, openBank }: { position: Position; close: () => void; openBank: () => void }) {
  const [side, setSide] = useState<'BUY' | 'SELL'>('BUY')
  const [price, setPrice] = useState('')
  const [quantity, setQuantity] = useState('1')
  const [expiry, setExpiry] = useState('')
  const [autoConfirm, setAutoConfirm] = useState(false)
  const [status, setStatus] = useState('')
  const [busy, setBusy] = useState(false)
  const [requestId, setRequestId] = useState<string | null>(null)
  const [awaitingReceipt, setAwaitingReceipt] = useState(false)
  const [connectionBlocked, setConnectionBlocked] = useState(false)
  const closeRef = useRef(close)
  closeRef.current = close

  useEffect(() => {
    if (!requestId) return
    const controller = new AbortController()
    let running = false
    const check = async () => {
      if (running) return
      running = true
      try {
        const current = await api<TradeSubmission>(`/hsbc/trade-preview/${requestId}`, 'GET', undefined,
          AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]))
        if (controller.signal.aborted) return
        if (current.status === 'submitted') { closeRef.current(); return }
        if (current.status === 'ready') {
          setBusy(false)
          setAwaitingReceipt(true)
          setStatus(current.receipt_delayed ? '超过两分钟未收到回执，请先在汇丰交易状况核对。' : current.message || '请到汇丰核对页面确认。')
        } else if (['failed', 'expired'].includes(current.status)) {
          setBusy(false); setAwaitingReceipt(false)
          setStatus(current.message || '提交未完成，请先在汇丰核对订单状态。')
        } else if (current.status === 'working') {
          setStatus('扩展正在打开汇丰并准备订单…')
        }
      } catch (error) {
        if (!controller.signal.aborted) { setBusy(false); setStatus('暂时无法查询提交状态，请先在汇丰核对订单。') }
      } finally { running = false }
    }
    void check()
    const timer = window.setInterval(() => void check(), 2000)
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [requestId])

  async function prepare(event: FormEvent) {
    event.preventDefault()
    if (busy || requestId) return
    if (!Number.isFinite(Number(price)) || Number(price) <= 0 || !/^\d+(\.\d{1,3})?$/.test(price)) return setStatus('请输入大于零、最多三位小数的限价')
    if (!/^\d+$/.test(quantity) || Number(quantity) < 1) return setStatus('请输入正整数股数')
    if (side === 'SELL' && Number(quantity) > position.available_shares) return setStatus('数量超过本地可交易股数，请先同步持仓')
    setBusy(true)
    setConnectionBlocked(false)
    try {
      setStatus('正在检查汇丰连接…')
      try { await requireHsbcConnection() }
      catch (error) { setConnectionBlocked(true); throw error }
      const result = await api<{ id: string }>('/hsbc/trade-preview', 'POST', { symbol: position.symbol, side, price, quantity: Number(quantity), expiry: expiry || null, auto_confirm: autoConfirm })
      setStatus('请求已创建，等待扩展打开汇丰预览…')
      setRequestId(result.id)
    } catch (error) {
      setBusy(false); setStatus(errorText(error))
      if (errorText(error).includes('汇丰未连接')) setConnectionBlocked(true)
    }
  }

  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" role="dialog" aria-modal="true" aria-label={`${position.symbol} 快速买卖`}>
    <form className="panel w-full max-w-md space-y-4 p-5" onSubmit={event => void prepare(event)}>
      <div className="flex items-center justify-between"><strong>{position.symbol} 快速买卖</strong><button type="button" className="icon" onClick={close} disabled={busy && !requestId} aria-label="关闭"><X size={16} /></button></div>
      <label className="block">方向 <select className="input w-full" value={side} onChange={event => setSide(event.target.value as 'BUY' | 'SELL')}><option value="BUY">买入</option><option value="SELL">卖出</option></select></label>
      <p className="muted">限价盘 · 本地可交易 {fmt(position.available_shares, 0)} 股</p>
      <label className="block">单价（美元）<input className="input w-full" inputMode="decimal" value={price} onChange={event => setPrice(event.target.value)} required /></label>
      <label className="block">数量（股）<input className="input w-full" inputMode="numeric" value={quantity} onChange={event => setQuantity(event.target.value)} required /></label>
      <label className="block">有效期（留空使用银行允许的最早日期）<input className="input w-full" type="date" value={expiry} onChange={event => setExpiry(event.target.value)} /></label>
      <label className="flex items-start gap-2"><input type="checkbox" checked={autoConfirm} disabled={busy || awaitingReceipt} onChange={event => setAutoConfirm(event.target.checked)} /> <span>核对一致后自动确认并提交本次订单</span></label>
      <p className="muted">{autoConfirm ? '提交后将直接向汇丰发送交易指示；仅对本次订单生效。' : '将打开汇丰预览；最终提交须在银行页面由你确认。'}</p>
      {status && <p role="status">{status}</p>}
      {connectionBlocked && <button className="button mr-2" type="button" onClick={openBank}>打开汇丰登录</button>}
      <button className="button" type="submit" disabled={busy || !!requestId}>{busy ? '准备中…' : awaitingReceipt ? '等待银行回执' : requestId ? '请查看左侧提交状态' : '准备汇丰预览'}</button>
    </form>
  </div>
}

function PositionSyncModal({ defaultSymbol, editing, close, onSaved }: ModalProps) {
  const [tab, setTab] = useState<'paste' | 'manual' | 'script'>(editing ? 'manual' : 'paste')
  const [rawText, setRawText] = useState('')
  const [candidates, setCandidates] = useState<PositionParseCandidate[]>([])
  const [warnings, setWarnings] = useState<string[]>([])
  const [replaceAll, setReplaceAll] = useState(true)
  const [autoWatch, setAutoWatch] = useState(true)
  const [parsing, setParsing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  // 手动录入表单状态
  const [symbol, setSymbol] = useState(editing?.symbol ?? defaultSymbol)
  const [shares, setShares] = useState(editing ? String(editing.shares) : '')
  const [available, setAvailable] = useState(editing ? String(editing.available_shares) : '')
  const [avgCost, setAvgCost] = useState(editing ? String(editing.avg_cost) : '')
  const [note, setNote] = useState(editing?.note ?? '')

  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => { dialog.current?.showModal() }, [])

  async function handleParse() {
    if (!rawText.trim()) return
    setParsing(true); setError('')
    try {
      const res = await api<PositionParseResponse>('/positions/parse-hsbc', 'POST', { raw_text: rawText })
      setCandidates(res.items)
      setWarnings(res.warnings)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setParsing(false)
    }
  }

  async function handleConfirmSync() {
    if (!candidates.length || saving) return
    setSaving(true); setError('')
    try {
      const payload = {
        positions: candidates.map(item => ({
          symbol: item.symbol,
          shares: item.shares,
          available_shares: item.available_shares,
          avg_cost: item.avg_cost,
          source: 'paste' as const,
          note: '',
        })),
        replace_all: replaceAll,
        auto_watch: autoWatch,
      }
      const res = await api<PositionSyncResponse>('/positions/sync', 'POST', payload)
      onSaved(res.positions, `已同步 ${res.synced} 只持仓`)
      close()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setSaving(false)
    }
  }

  async function handleManualSubmit(event: FormEvent) {
    event.preventDefault()
    if (saving) return
    const sharesNum = Number(shares)
    const costNum = Number(avgCost)
    const availNum = available.trim() === '' ? sharesNum : Number(available)
    if (!symbol.trim() || sharesNum < 0 || Number.isNaN(sharesNum) || costNum < 0 || Number.isNaN(costNum) || (sharesNum > 0 && !(costNum > 0)) || availNum < 0 || availNum > sharesNum) {
      setError('请检查输入：股数不能为负，有持仓时均价必须大于 0，且可交易股数不能大于总股数。')
      return
    }
    setSaving(true); setError('')
    try {
      const cleanSymbol = symbol.trim().toUpperCase()
      const draft: PositionUpsert = {
        symbol: cleanSymbol,
        shares: sharesNum,
        available_shares: availNum,
        avg_cost: costNum,
        source: 'manual',
        note: note.trim(),
      }
      await api<Position>(`/positions/${encodeURIComponent(cleanSymbol)}`, 'PUT', draft)
      const list = await api<Position[]>('/positions')
      onSaved(list, `已保存 ${cleanSymbol} 持仓`)
      close()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setSaving(false)
    }
  }

  return <dialog ref={dialog} onCancel={event => { event.preventDefault(); if (!saving) close() }} className="apple-dialog w-[min(94vw,600px)]" aria-labelledby="pos-modal-title">
    <div className="panel-title">
      <Briefcase size={17} />
      <h2 id="pos-modal-title">{editing ? `编辑持仓 · ${editing.symbol}` : '持仓同步与录入'}</h2>
      <button className="icon ml-auto" onClick={close} disabled={saving} aria-label="关闭弹窗"><X size={17} /></button>
    </div>
    <div className="space-y-4 p-5">
      <div className="segmented-control grid w-full grid-cols-3" role="tablist">
        <button type="button" role="tab" aria-pressed={tab === 'paste'} onClick={() => { setTab('paste'); setError('') }}><ClipboardPaste size={13} className="mr-1 inline" />汇丰粘贴同步</button>
        <button type="button" role="tab" aria-pressed={tab === 'manual'} onClick={() => { setTab('manual'); setError('') }}><Plus size={13} className="mr-1 inline" />手动录入</button>
        <button type="button" role="tab" aria-pressed={tab === 'script'} onClick={() => { setTab('script'); setError('') }}><Terminal size={13} className="mr-1 inline" />网页一键脚本</button>
      </div>

      {tab === 'paste' && <div className="space-y-3">
        <label className="field">
          从汇丰香港网银「持仓」页面直接框选表格复制并粘贴到此处
          <textarea
            rows={6}
            className="w-full rounded-xl border border-white/10 bg-black/30 p-3 font-mono text-xs text-slate-100 outline-none focus:border-sky-400/60"
            value={rawText}
            onChange={event => setRawText(event.target.value)}
            placeholder={'支持整表复制，例如：\nSNDK\nSANDISK US\n93.250 +3.650 +4.07%\n4 (2)\n美元 373.000\n+14.760 +4.12%'}
          />
        </label>
        <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
          <label className="inline-flex items-center gap-1.5"><input type="checkbox" checked={replaceAll} onChange={e => setReplaceAll(e.target.checked)} />覆盖全部旧持仓</label>
          <label className="inline-flex items-center gap-1.5"><input type="checkbox" checked={autoWatch} onChange={e => setAutoWatch(e.target.checked)} />自动加入自选股</label>
          <button type="button" className="button ml-auto" disabled={parsing || !rawText.trim()} onClick={() => void handleParse()}>
            {parsing ? '解析中…' : '解析预览'}
          </button>
        </div>

        {warnings.length > 0 && <div className="space-y-1 rounded-xl border border-amber-400/30 bg-amber-400/10 p-3 text-xs text-amber-200">
          {warnings.map((w, i) => <p key={i}>• {w}</p>)}
        </div>}

        {candidates.length > 0 && <div className="overflow-hidden rounded-xl border border-white/10 bg-black/25">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-white/10 text-slate-400">
              <tr><th className="px-3 py-2">代码</th><th className="px-3 py-2">总股数</th><th className="px-3 py-2">可交易</th><th className="px-3 py-2">反推成本</th><th className="px-3 py-2">参考盈亏</th></tr>
            </thead>
            <tbody className="divide-y divide-white/[0.06] font-mono">
              {candidates.map(item => <tr key={item.symbol}>
                <td className="px-3 py-2 font-semibold text-sky-300">{item.symbol}</td>
                <td className="px-3 py-2">{fmt(item.shares, item.shares % 1 === 0 ? 0 : 2)}</td>
                <td className="px-3 py-2">{fmt(item.available_shares, item.available_shares % 1 === 0 ? 0 : 2)}</td>
                <td className="px-3 py-2 text-amber-300">${fmt(item.avg_cost, 3)}</td>
                <td className={`px-3 py-2 ${trend(item.unrealized_pnl)}`}>{signed(item.unrealized_pnl)}</td>
              </tr>)}
            </tbody>
          </table>
        </div>}

        {error && <p role="alert" className="text-xs text-amber-300">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="button" onClick={close} disabled={saving}>取消</button>
          <button type="button" className="primary" disabled={!candidates.length || saving} onClick={() => void handleConfirmSync()}>
            {saving ? '同步中…' : `确认同步 (${candidates.length})`}
          </button>
        </div>
      </div>}

      {tab === 'manual' && <form className="space-y-3" onSubmit={handleManualSubmit}>
        <div className="grid grid-cols-2 gap-3">
          <label className="field">股票代码<input required value={symbol} disabled={Boolean(editing)} onChange={e => setSymbol(e.target.value.toUpperCase())} placeholder="如 SNDK" /></label>
          <label className="field">持仓均价（USD）<input required type="number" min="0" step="any" value={avgCost} onChange={e => setAvgCost(e.target.value)} placeholder="如 89.56" /></label>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <label className="field">总持仓股数<input required type="number" min="0" step="any" value={shares} onChange={e => setShares(e.target.value)} placeholder="如 4" /></label>
          <label className="field">可交易股数（留空同总股数）<input type="number" min="0" step="any" value={available} onChange={e => setAvailable(e.target.value)} placeholder="挂单冻结时填写剩余可卖数" /></label>
        </div>
        <label className="field">备注<input value={note} onChange={e => setNote(e.target.value)} placeholder="可选，如：挂单 2 股 @ 94.90" maxLength={500} /></label>
        {error && <p role="alert" className="text-xs text-amber-300">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="button" onClick={close} disabled={saving}>取消</button>
          <button className="primary" disabled={saving}>{saving ? '保存中…' : '保存持仓'}</button>
        </div>
      </form>}

      {tab === 'script' && <div className="space-y-3 text-xs leading-relaxed text-slate-300">
        <p>已为你准备好汇丰香港网银一键同步油猴脚本，只在你主动点击按钮时读取当前已打开页面的持仓表格，不接触密码与登录凭据：</p>
        <div className="rounded-xl border border-white/10 bg-black/30 p-3 font-mono text-[11px] text-sky-300">
          scripts/hsbc_positions_sync.user.js
        </div>
        <ol className="list-decimal space-y-1.5 pl-4 text-slate-300">
          <li>在浏览器安装 <b>Tampermonkey（篡改猴）</b> 或 <b>Violentmonkey</b> 扩展。</li>
          <li>打开扩展管理面板 → 新建脚本 → 粘贴项目根目录 <code className="text-sky-300">scripts/hsbc_positions_sync.user.js</code> 的完整内容并保存。</li>
          <li>登录汇丰香港网银并切换到美股「持仓」页面，点击右下角悬浮按钮 <b>「同步持仓到看盘」</b> 即可单向推送至本工具，切回此页自动刷新。</li>
        </ol>
        <div className="flex justify-end">
          <button type="button" className="button" onClick={close}>知道了</button>
        </div>
      </div>}
    </div>
  </dialog>
}

interface PanelProps {
  positions: Position[]
  quotes: Record<string, Quote>
  selected: string
  select: (symbol: string) => void
  onChange: (positions: Position[], message?: string) => void
  onRefresh: () => Promise<void>
  notify: (text: string) => void
  openBank: () => void
  privacyMode?: boolean
  onTogglePrivacy?: () => void
}

function EstimateHint({ notes }: { notes: string[] }) {
  const id = useId()
  const [open, setOpen] = useState(false)
  useEffect(() => {
    if (!open) return
    const dismiss = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', dismiss)
    return () => window.removeEventListener('keydown', dismiss)
  }, [open])
  return <div className="estimate-hint" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
    <button type="button" className="estimate-hint-trigger" aria-label="查看盈亏估算说明" aria-describedby={id}
      onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} onClick={() => setOpen(true)}>
      <CircleAlert size={16} aria-hidden="true" />
    </button>
    <div id={id} className="estimate-hint-body" role="tooltip" hidden={!open}>
      <strong>盈亏估算说明</strong>
      <ul>{notes.map(note => <li key={note}>{note}</li>)}</ul>
    </div>
  </div>
}

export default memo(function PositionsPanel({ positions, quotes, selected, select, onChange, onRefresh, notify, openBank, privacyMode = false, onTogglePrivacy }: PanelProps) {
  const [tradePosition, setTradePosition] = useState<Position | null>(null)
  const [blockedTrade, setBlockedTrade] = useState<Position | null>(null)
  const [blockedMessage, setBlockedMessage] = useState('')
  const [checkingBank, setCheckingBank] = useState(false)
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<Position | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [profitLoadFailed, setProfitLoadFailed] = useState(false)
  const [realized, setRealized] = useState<{
    realized: number | null; estimated: boolean; coverage: string
    items: { symbol: string; reason: string; realized: number | null; estimated: boolean; estimated_fees: boolean; estimated_price: boolean; estimated_order: boolean }[]
  } | null>(null)
  useEffect(() => {
    let active = true
    const load = async () => {
      try {
        const result = await api<NonNullable<typeof realized>>('/orders/profit')
        if (active) { setRealized(result); setProfitLoadFailed(false) }
      } catch {
        if (active) { setRealized(null); setProfitLoadFailed(true) }
      }
    }
    void load()
    const timer = window.setInterval(() => void load(), 60000)
    return () => { active = false; window.clearInterval(timer) }
  }, [positions])
  const unavailableProfit = profitLoadFailed ? '读取失败' : realized ? '数据不完整' : '读取中…'
  const estimateNotes: string[] = []
  if (realized?.items.some(item => item.estimated_fees)) estimateNotes.push('缺少实收费用时，买入按 0 美元、卖出按每笔 0.01 美元估算。')
  if (realized?.items.some(item => item.estimated_price)) estimateNotes.push('缺少成交明细的限价单按下单日期、委托限价和已成交股数估算。')
  if (realized?.items.some(item => item.estimated_order)) estimateNotes.push('同日缺少成交时间时，按先买后卖估算。')

  const rows = useMemo(() => {
    const computed = positions.map(pos => {
      const livePrice = quotes[pos.symbol]?.price ?? pos.avg_cost
      const costBasis = pos.avg_cost * pos.shares
      const marketValue = livePrice * pos.shares
      const pnl = marketValue - costBasis
      const pnlPct = costBasis > 0 ? (pnl / costBasis) * 100 : 0
      const frozen = Math.max(0, Number((pos.shares - pos.available_shares).toFixed(6)))
      return { pos, livePrice, costBasis, marketValue, pnl, pnlPct, frozen }
    })
    const totalMv = computed.reduce((sum, item) => sum + item.marketValue, 0)
    const totalCost = computed.reduce((sum, item) => sum + item.costBasis, 0)
    const totalPnl = totalMv - totalCost
    const totalPnlPct = totalCost > 0 ? (totalPnl / totalCost) * 100 : 0
    return {
      items: new Map(computed.map(item => [
        item.pos.symbol, { ...item, weightPct: totalMv > 0 ? (item.marketValue / totalMv) * 100 : 0 },
      ])),
      totalMv,
      totalCost,
      totalPnl,
      totalPnlPct,
    }
  }, [positions, quotes])

  async function removePosition(symbol: string) {
    try {
      await api(`/positions/${encodeURIComponent(symbol)}`, 'DELETE')
      onChange(positions.filter(p => p.symbol !== symbol), `已移除 ${symbol} 持仓`)
    } catch (e) {
      notify(errorText(e))
    }
  }

  async function handleRefresh() {
    setRefreshing(true)
    try { await refreshHsbc('positions'); await onRefresh(); notify('汇丰持仓检查并同步完成') }
    catch (error) { notify(`持仓检查失败：${errorText(error)}`) }
    finally { setRefreshing(false) }
  }

  async function openTrade(position: Position) {
    setCheckingBank(true)
    try {
      await requireHsbcConnection()
      setBlockedTrade(null)
      setTradePosition(position)
    } catch (error) {
      setBlockedMessage(errorText(error))
      setBlockedTrade(position)
    } finally { setCheckingBank(false) }
  }

  if (privacyMode) {
    return (
      <section className="panel positions-panel overflow-hidden">
        <div className="panel-title">
          <Briefcase size={16} />
          <span>持仓监看</span>
          <span className="ml-auto text-xs font-normal text-slate-400">已隐藏</span>
        </div>
        <div className="privacy-placeholder">
          <EyeOff size={20} className="text-slate-400" aria-hidden="true" />
          <p className="text-sm font-medium text-slate-200">持仓信息已隐藏</p>
          <p className="text-xs text-slate-400">防窥模式下不显示持仓代码、成本、市值与盈亏</p>
          {onTogglePrivacy && (
            <button type="button" className="button mt-1" onClick={onTogglePrivacy}>
              退出防窥
            </button>
          )}
        </div>
      </section>
    )
  }

  return <>
    {tradePosition && <TradePreviewModal position={tradePosition} close={() => setTradePosition(null)} openBank={openBank} />}
    <section className="panel positions-panel overflow-hidden">
      <div className="panel-title">
        <Briefcase size={16} />
        <span>持仓监看</span>
        <span className="text-xs font-normal text-slate-400">({positions.length})</span>
        <div className="ml-auto flex items-center gap-1.5">
          <button className="icon" title={refreshing ? '正在检查汇丰持仓' : '检查并同步汇丰持仓'} onClick={() => void handleRefresh()} disabled={refreshing} aria-label="刷新持仓">
            <RefreshCw size={13} className={refreshing ? 'animate-spin' : ''} />
          </button>
          <button className="chip active inline-flex items-center gap-1" onClick={() => { setEditing(null); setModalOpen(true) }}>
            <ClipboardPaste size={12} /> 同步 / 录入
          </button>
        </div>
      </div>

      <div className="hsbc-sync-time-row"><HsbcSyncTime kind="positions" /></div>
      {blockedTrade && <div className="positions-login">
        <div className="positions-section-title">
          <p role="alert">{blockedMessage}</p>
          <button type="button" className="icon" aria-label="关闭连接提示" onClick={() => setBlockedTrade(null)}><X size={14} /></button>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="button" onClick={openBank}>打开汇丰登录</button>
          <button type="button" className="button" disabled={checkingBank} onClick={() => void openTrade(blockedTrade)}>
            {checkingBank ? '检查中…' : '重新检查连接'}
          </button>
        </div>
      </div>}

      {(positions.length > 0 || !!realized?.items.length) && <section className="positions-overview" aria-label="持仓总览">
        <div className="positions-section-title">
          <h3>持仓总览 <small>USD</small></h3>
          {estimateNotes.length > 0 && <EstimateHint notes={estimateNotes} />}
        </div>
        <dl className="portfolio-summary">
          <div className="portfolio-value"><dt>总市值</dt><dd><MarketValueCount value={rows.totalMv} /></dd></div>
          <div><dt>总成本</dt><dd>{fmt(rows.totalCost)}</dd></div>
          <div><dt>已实现{realized?.estimated ? '（估算）' : ''}</dt><dd className={trend(realized?.realized)}>{realized?.realized == null ? unavailableProfit : signed(realized.realized)}</dd></div>
          <div><dt>未实现</dt><dd className={trend(rows.totalPnl)}>{signed(rows.totalPnl)} <small>{signed(rows.totalPnlPct, '%')}</small></dd></div>
          <div><dt>总盈亏{realized?.estimated ? '（估算）' : ''}</dt><dd className={trend(realized?.realized == null ? null : realized.realized + rows.totalPnl)}>{realized?.realized == null ? unavailableProfit : signed(realized.realized + rows.totalPnl)}</dd></div>
        </dl>
      </section>}

      <section className="positions-realized" aria-label="按股票统计已实现盈亏">
        <div className="positions-section-title"><h3>按股票统计已实现盈亏 <small>USD</small></h3></div>
        {realized?.items.length ? <dl className="positions-realized-list">
          {realized.items.map(item => <div key={item.symbol}>
            <dt className="font-semibold">{item.symbol}</dt>
            <dd className={`text-right ${trend(item.realized)}`}>
              {item.realized == null ? item.reason : <>{signed(item.realized)}{item.estimated && <small>估算</small>}</>}
            </dd>
          </div>)}
        </dl> : <p className="muted mt-2">{unavailableProfit}</p>}
      </section>

      {positions.length === 0 ? (
        <div className="space-y-2 p-4">
          <p className="muted">尚未同步持仓。点击右上角「同步 / 录入」粘贴汇丰持仓表，或使用油猴脚本一键推送。</p>
        </div>
      ) : (
          <PositionCardList symbols={[...rows.items.keys()]} selected={selected} renderCard={symbol => {
              const row = rows.items.get(symbol)
              if (!row) return null
              const { pos, livePrice, marketValue, pnl, pnlPct, frozen, weightPct } = row
              const active = pos.symbol === selected
              return <li key={pos.symbol} className="position-card-slot" data-position-symbol={pos.symbol} onPointerMove={moveCardTilt}>
                <article className="position-card" data-selected={active}>
                  <header className="position-card-header">
                    <h3><button type="button" className="position-card-symbol" aria-pressed={active} onClick={() => select(pos.symbol)}>
                      {pos.symbol}{active && <Check size={13} aria-hidden="true" />}
                    </button></h3>
                    <span className="position-card-source">{sourceBadge[pos.source]}</span>
                  </header>
                  <div className="position-card-summary">
                    <div className="position-card-quantity">
                      <strong>{fmt(pos.shares, pos.shares % 1 === 0 ? 0 : 2)}</strong><span>股</span>
                      {pos.shares === 0 && <span className="position-card-frozen" title="已清仓保留记录，可手动删除">已清仓</span>}
                      {frozen > 0 && <span className="position-card-frozen" title="挂单冻结股数"><Lock size={11} aria-hidden="true" /> 冻结 {fmt(frozen, frozen % 1 === 0 ? 0 : 2)} 股</span>}
                    </div>
                    <p className={`position-card-pnl ${trend(pnl)}`}><span>未变现盈亏</span> {signed(pnl)} ({signed(pnlPct, '%')})</p>
                    <dl className="position-card-metrics">
                      <div><dt>成本</dt><dd>${fmt(pos.avg_cost)}</dd></div>
                      <div><dt>现价</dt><dd>${fmt(livePrice)}</dd></div>
                      <div><dt>市值</dt><dd>${fmt(marketValue)}</dd></div>
                      <div><dt>持仓占比</dt><dd>{fmt(weightPct, 1)}%</dd></div>
                    </dl>
                    <div className="position-card-weight" aria-hidden="true"><div style={{ width: `${Math.min(100, Math.max(0, weightPct))}%` }} /></div>
                  </div>
                  <footer className="position-card-actions">
                    <button type="button" className="button" aria-label={`买卖 ${pos.symbol}`} disabled={checkingBank} onClick={() => void openTrade(pos)}>买卖</button>
                    <button type="button" className="icon" title="编辑持仓" aria-label={`编辑 ${pos.symbol}`} onClick={() => { setEditing(pos); setModalOpen(true) }}><Pencil size={13} /></button>
                    <button type="button" className="icon" title="删除持仓" aria-label={`删除 ${pos.symbol}`} onClick={() => void removePosition(pos.symbol)}><Trash2 size={13} /></button>
                  </footer>
                </article>
              </li>
            }} />
      )}
    </section>

    {modalOpen && <PositionSyncModal
      defaultSymbol={selected}
      editing={editing}
      close={() => setModalOpen(false)}
      onSaved={(next, message) => onChange(next, message)}
    />}
  </>
})
