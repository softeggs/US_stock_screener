import { useCallback, useEffect, useState } from 'react'
import { Clock3, EyeOff, RefreshCw, Send, X } from 'lucide-react'
import { api, errorText, fmt, type HsbcOrder, type TradeSubmission } from '../api'

const submissionLabels: Record<TradeSubmission['status'], string> = {
  waiting: '等待扩展', working: '准备汇丰订单', ready: '等待汇丰回执',
  failed: '提交出错', expired: '提交超时', submitted: '汇丰已接收',
}

function SubmittingOrdersCard() {
  const [orders, setOrders] = useState<TradeSubmission[]>([])
  const [status, setStatus] = useState('正在读取提交状态…')
  const [deletingId, setDeletingId] = useState<string | null>(null)
  async function dismissSubmission(id: string) {
    if (deletingId) return
    setDeletingId(id)
    try {
      await api<{ ok: boolean }>(`/hsbc/trade-submissions/${encodeURIComponent(id)}`, 'DELETE')
      setOrders(prev => prev.filter(item => item.id !== id))
      setStatus('')
    } catch (reason) {
      setStatus(`删除失败：${errorText(reason)}`)
    } finally {
      setDeletingId(null)
    }
  }
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(5000)])
        const result = await api<TradeSubmission[]>('/hsbc/trade-submissions', 'GET', undefined, signal)
        if (!controller.signal.aborted) { setOrders(result); setStatus('') }
      } catch {
        if (!controller.signal.aborted) setStatus('暂时无法读取提交状态')
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(load, 2500)
      }
    }
    let timer: number | undefined
    void load()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [])
  return <section className="panel pending-card" aria-label="正在提交的订单">
    <div className="panel-title pending-card-title"><Send size={16} /> 正在提交的订单 <span className="pending-count">{orders.length}</span></div>
    {status && <p className="pending-message" role="status">{status}</p>}
    {!status && orders.length === 0 && <p className="pending-message">暂无正在提交的订单</p>}
    {orders.length > 0 && <ul className="pending-list">{orders.map(({ id, draft, status, message, receipt_delayed }) => {
      const isAlert = receipt_delayed || status === 'failed' || status === 'expired'
      return <li key={id} className="pending-order">
        <div className="pending-order-head">
          <strong>{draft.symbol}</strong>
          <span className="pending-side">{draft.side === 'BUY' ? '买入' : '沽出'}</span>
          <span className="pending-status pending-status-tag" data-alert={isAlert ? 'true' : undefined}>
            <span>{receipt_delayed ? '回执超时' : submissionLabels[status]}</span>
            <button
              type="button"
              className="pending-status-delete"
              disabled={deletingId === id}
              aria-label={`删除 ${draft.symbol} 提交记录`}
              title="移除提交出错或阻塞的订单记录"
              onClick={() => void dismissSubmission(id)}
            >
              <X size={11} aria-hidden="true" />
            </button>
          </span>
        </div>
        <div className="pending-order-values"><span>限价 <b>${fmt(Number(draft.price), 3)}</b></span><span><b>{draft.quantity} 股</b></span></div>
        <p className="pending-order-meta">{receipt_delayed ? '请先核对汇丰交易状况，避免重复下单。' : message}</p>
      </li>
    })}</ul>}
  </section>
}

export default function PendingOrdersCard({ privacyMode = false }: { privacyMode?: boolean }) {
  const [orders, setOrders] = useState<HsbcOrder[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [refreshKey, setRefreshKey] = useState(0)
  const refresh = useCallback(() => setRefreshKey(value => value + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    let busy = false
    const load = async () => {
      if (busy) return
      busy = true
      try {
        const result = await api<HsbcOrder[]>('/orders?category=pending', 'GET', undefined, controller.signal)
        if (!controller.signal.aborted) { setOrders(result); setError('') }
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '订单加载失败')
      } finally {
        if (!controller.signal.aborted) setLoading(false)
        busy = false
      }
    }
    void load()
    // 同步由扩展完成；定期读取本机数据，避免用户必须手动刷新。
    const timer = window.setInterval(() => void load(), 15000)
    window.addEventListener('focus', load)
    return () => { controller.abort(); clearInterval(timer); window.removeEventListener('focus', load) }
  }, [refreshKey])

  if (privacyMode) {
    return (
      <section className="panel pending-card" aria-label="待成交订单">
        <div className="panel-title pending-card-title"><Clock3 size={16} /> 待成交订单 <span className="ml-auto text-xs font-normal text-slate-400">已隐藏</span></div>
        <div className="privacy-placeholder !py-4">
          <EyeOff size={16} className="text-slate-400" aria-hidden="true" />
          <p className="text-xs text-slate-400">防窥模式下已隐藏挂单与提交状态。</p>
        </div>
      </section>
    )
  }

  return <><SubmittingOrdersCard /><section className="panel pending-card" aria-label="待成交订单" data-has-pending={!error && !loading && orders.length > 0}>
    <div className="panel-title pending-card-title"><Clock3 size={16} /> 待成交订单 <span className="pending-count">{orders.length}</span>
      <button type="button" className="icon ml-auto" aria-label="刷新待成交订单" onClick={refresh}><RefreshCw size={14} /></button>
    </div>
    {error ? <p className="pending-message" role="alert">订单读取失败：{error}</p> : loading ? <p className="pending-message">正在加载订单…</p> : orders.length === 0 ? <p className="pending-message">暂无待成交订单</p> :
      <ul className="pending-list">{orders.map(order => <li key={order.reference} className="pending-order">
        <div className="pending-order-head"><strong>{order.symbol}</strong><span className="pending-side">{order.side === 'BUY' ? '买入' : '沽出'}</span><span className="pending-status">{order.raw_status}</span></div>
        <div className="pending-order-values"><span>委托价 <b>{order.price == null ? '市价' : `$${fmt(order.price, 3)}`}</b></span><span>剩余 <b>{fmt(order.remaining_quantity, 0)} 股</b></span></div>
        <div className="pending-order-meta">{order.order_date} · {order.order_type === 'STOP_LOSS_LIMIT' ? '止蚀限价' : order.order_type === 'MARKET' ? '市价' : '限价'}</div>
      </li>)}</ul>}
    <p className="pending-footnote">显示已同步至本机的订单</p>
  </section></>
}
