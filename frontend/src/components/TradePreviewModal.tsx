import { useEffect, useRef, useState, type FormEvent } from 'react'
import { X } from 'lucide-react'
import { api, errorText, fmt, type HsbcStatus, type TradeSubmission } from '../api'

export interface TradeTarget {
  symbol: string
  availableShares: number
  hasPosition: boolean
  hintPrice?: number | null
}

export async function requireHsbcConnection() {
  const status = await api<HsbcStatus>('/hsbc/status', 'GET', undefined, AbortSignal.timeout(5000))
  if (status.extension_online === false) throw new Error('汇丰扩展未连接，请打开 Chrome 并确认扩展已启用。')
  if (status.diagnostic === 'trading_platform_initializing') throw new Error('股票交易平台正在准备，请稍后重新检查。')
  if (status.diagnostic === 'dashboard_authenticated') throw new Error('网银已登录，请在 Chrome 打开股票交易平台后重新检查。')
  if (status.status !== 'connected' || status.stale) throw new Error('汇丰未连接，请在 Chrome 手动登录或重新登录。')
}

export default function TradePreviewModal({
  target,
  close,
  openBank,
}: {
  target: TradeTarget
  close: () => void
  openBank: () => void
}) {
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
        const current = await api<TradeSubmission>(
          `/hsbc/trade-preview/${requestId}`,
          'GET',
          undefined,
          AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]),
        )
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
          setStatus(target.hasPosition ? '扩展正在打开汇丰并准备订单…' : '扩展正在打开汇丰「自選」并准备买入订单…')
        }
      } catch {
        if (!controller.signal.aborted) { setBusy(false); setStatus('暂时无法查询提交状态，请先在汇丰核对订单。') }
      } finally { running = false }
    }
    void check()
    const timer = window.setInterval(() => void check(), 2000)
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [requestId, target.hasPosition])

  async function prepare(event: FormEvent) {
    event.preventDefault()
    if (busy || requestId) return
    if (!Number.isFinite(Number(price)) || Number(price) <= 0 || !/^\d+(\.\d{1,3})?$/.test(price)) return setStatus('请输入大于零、最多三位小数的限价')
    if (!/^\d+$/.test(quantity) || Number(quantity) < 1) return setStatus('请输入正整数股数')
    if (side === 'SELL' && (!target.hasPosition || Number(quantity) > target.availableShares)) return setStatus('数量超过本地可交易股数，请先同步持仓')
    setBusy(true)
    setConnectionBlocked(false)
    try {
      setStatus('正在检查汇丰连接…')
      try { await requireHsbcConnection() }
      catch (error) { setConnectionBlocked(true); throw error }
      const result = await api<{ id: string }>('/hsbc/trade-preview', 'POST', {
        symbol: target.symbol,
        side,
        price,
        quantity: Number(quantity),
        expiry: expiry || null,
        auto_confirm: autoConfirm,
      })
      setStatus(target.hasPosition ? '请求已创建，等待扩展打开汇丰预览…' : '请求已创建，等待扩展打开汇丰「自選」预览…')
      setRequestId(result.id)
    } catch (error) {
      setBusy(false); setStatus(errorText(error))
      if (errorText(error).includes('汇丰未连接')) setConnectionBlocked(true)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" role="dialog" aria-modal="true" aria-label={`${target.symbol} 快速买卖`}>
      <form className="panel w-full max-w-md space-y-4 p-5" onSubmit={event => void prepare(event)}>
        <div className="flex items-center justify-between">
          <strong>{target.symbol} {target.hasPosition ? '快速买卖' : '快速买入'}</strong>
          <button type="button" className="icon" onClick={close} disabled={busy && !requestId} aria-label="关闭"><X size={16} /></button>
        </div>
        <label className="block">
          方向
          <select className="input w-full" value={side} onChange={event => setSide(event.target.value as 'BUY' | 'SELL')}>
            <option value="BUY">买入</option>
            <option value="SELL" disabled={!target.hasPosition}>{target.hasPosition ? '卖出' : '卖出（未持仓）'}</option>
          </select>
        </label>
        <p className="muted">
          {target.hasPosition
            ? `限价盘 · 本地可交易 ${fmt(target.availableShares, 0)} 股`
            : '限价盘 · 当前未持仓 · 将通过汇丰「自選」下单（请确保该股已在汇丰自选列表）'}
        </p>
        <label className="block">
          单价（美元）
          <input
            className="input w-full"
            inputMode="decimal"
            value={price}
            placeholder={target.hintPrice != null && Number.isFinite(target.hintPrice) ? `参考现价 ${fmt(target.hintPrice, 3)}` : ''}
            onChange={event => setPrice(event.target.value)}
            required
          />
        </label>
        <label className="block">
          数量（股）
          <input className="input w-full" inputMode="numeric" value={quantity} onChange={event => setQuantity(event.target.value)} required />
        </label>
        <label className="block">
          有效期（留空使用银行允许的最早日期）
          <input className="input w-full" type="date" value={expiry} onChange={event => setExpiry(event.target.value)} />
        </label>
        <label className="flex items-start gap-2">
          <input type="checkbox" checked={autoConfirm} disabled={busy || awaitingReceipt} onChange={event => setAutoConfirm(event.target.checked)} />
          <span>核对一致后自动确认并提交本次订单</span>
        </label>
        <p className="muted">{autoConfirm ? '提交后将直接向汇丰发送交易指示；仅对本次订单生效。' : '将打开汇丰预览；最终提交须在银行页面由你确认。'}</p>
        {status && <p role="status">{status}</p>}
        {connectionBlocked && <button className="button mr-2" type="button" onClick={openBank}>打开汇丰登录</button>}
        <button className="button" type="submit" disabled={busy || !!requestId}>
          {busy ? '准备中…' : awaitingReceipt ? '等待银行回执' : requestId ? '请查看左侧提交状态' : '准备汇丰预览'}
        </button>
      </form>
    </div>
  )
}
