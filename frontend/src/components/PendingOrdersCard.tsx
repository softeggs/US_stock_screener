import { useCallback, useEffect, useState } from 'react'
import { Clock3, RefreshCw } from 'lucide-react'
import { api, fmt, type HsbcOrder } from '../api'

export default function PendingOrdersCard() {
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

  return <section className="panel pending-card" aria-label="待成交订单" data-has-pending={!error && !loading && orders.length > 0}>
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
  </section>
}
