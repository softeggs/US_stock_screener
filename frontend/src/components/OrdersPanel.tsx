import { useEffect, useMemo, useRef, useState, type UIEvent } from 'react'
import { EyeOff } from 'lucide-react'
import { api, fmt, type HsbcOrder, type HsbcOrderSummary, type OrderCategory } from '../api'
import HsbcSyncTime from './HsbcSyncTime'
import { refreshHsbc } from '../utils/hsbcRefresh'

const tabs: { id: OrderCategory; label: string }[] = [
  { id: 'filled', label: '已成交' }, { id: 'pending', label: '待成交' }, { id: 'invalid', label: '已失效' },
]

export default function OrdersPanel({ privacyMode = false }: { privacyMode?: boolean }) {
  const [category, setCategory] = useState<OrderCategory>('pending')
  const [orders, setOrders] = useState<HsbcOrder[]>([])
  const [summary, setSummary] = useState<HsbcOrderSummary[]>([])
  const [symbol, setSymbol] = useState('')
  const [side, setSide] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [reload, setReload] = useState(0)
  const [refreshing, setRefreshing] = useState(false)
  const [readingReference, setReadingReference] = useState<string | null>(null)
  const detailsViewport = useRef<HTMLDivElement>(null)

  useEffect(() => {
    setReadingReference(null)
    if (detailsViewport.current) detailsViewport.current.scrollTop = 0
  }, [category, symbol, side])

  async function refreshOrders() {
    setRefreshing(true); setError('')
    try { await refreshHsbc('orders'); setReload(value => value + 1) }
    catch (reason) { setError(reason instanceof Error ? reason.message : '订单检查失败') }
    finally { setRefreshing(false) }
  }

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError('')
    const query = new URLSearchParams({ category })
    if (symbol.trim()) query.set('symbol', symbol.trim().toUpperCase())
    if (side) query.set('side', side)
    Promise.all([
      api<HsbcOrder[]>(`/orders?${query}`, 'GET', undefined, controller.signal),
      api<HsbcOrderSummary[]>(`/orders/summary?${query}`, 'GET', undefined, controller.signal),
    ]).then(([list, totals]) => { setOrders(list); setSummary(totals) })
      .catch(reason => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '订单加载失败') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [category, symbol, side, reload])

  const relevantSummary = useMemo(() => summary.filter(row => (!symbol || row.symbol.includes(symbol.toUpperCase())) && (!side || row.side === side)), [summary, symbol, side])
  const count = relevantSummary.reduce((sum, row) => sum + row.order_count, 0)
  const orderedAmount = relevantSummary.every(row => row.ordered_amount != null) ? relevantSummary.reduce((sum, row) => sum + (row.ordered_amount || 0), 0) : null
  const executedAmount = relevantSummary.every(row => row.executed_amount != null) ? relevantSummary.reduce((sum, row) => sum + (row.executed_amount || 0), 0) : null
  const remaining = relevantSummary.reduce((sum, row) => sum + row.remaining_quantity, 0)
  const currentOrder = orders.find(order => order.reference === readingReference) ?? orders[0]

  function followOrderScroll({ currentTarget }: UIEvent<HTMLDivElement>) {
    const table = currentTarget.querySelector('table')
    if (!table) return
    const { scrollTop, scrollHeight, clientHeight } = currentTarget
    const rows = Array.from(table.tBodies[0].rows)
    // 跟随表头下的第一笔可见订单，滚到末尾时显示最后一笔。
    const headerBottom = table.tHead?.getBoundingClientRect().bottom ?? currentTarget.getBoundingClientRect().top
    const atEnd = scrollTop > 0 && scrollTop + clientHeight >= scrollHeight - 1
    const row = atEnd ? rows.at(-1) : rows.find(item => item.getBoundingClientRect().bottom > headerBottom + 1)
    setReadingReference(row?.dataset.orderReference ?? null)
  }

  if (privacyMode) {
    return (
      <section className="panel orders-panel">
        <div className="panel-title"><span>汇丰订单统计</span><span className="ml-auto text-xs font-normal text-slate-400">已隐藏</span></div>
        <div className="privacy-placeholder">
          <EyeOff size={18} className="text-slate-400" aria-hidden="true" />
          <p className="text-xs text-slate-400">防窥模式下已隐藏汇丰订单与成交金额。</p>
        </div>
      </section>
    )
  }

  return <section className="panel orders-panel">
    <div className="panel-title flex-wrap"><span>汇丰订单统计</span><span className="ml-auto"><HsbcSyncTime kind="orders" /></span><button className="button" disabled={refreshing} onClick={() => void refreshOrders()}>{refreshing ? '正在检查…' : '刷新订单'}</button></div>
    <div className="orders-toolbar">
      <div className="chart-segments" role="tablist" aria-label="订单分类">
        {tabs.map(tab => <button key={tab.id} role="tab" aria-selected={category === tab.id} aria-pressed={category === tab.id} onClick={() => setCategory(tab.id)}>{tab.label}</button>)}
      </div>
      <input aria-label="按股票筛选订单" placeholder="股票代码" value={symbol} onChange={event => setSymbol(event.target.value)} />
      <select aria-label="按方向筛选订单" value={side} onChange={event => setSide(event.target.value)}><option value="">全部方向</option><option value="BUY">买入</option><option value="SELL">沽出</option></select>
    </div>
    <div className="orders-stats">
      <div><span>订单数</span><strong>{count}</strong></div><div><span>委托金额</span><strong>{orderedAmount == null ? '—' : `$${fmt(orderedAmount)}`}</strong></div>
      <div><span>成交金额</span><strong>{executedAmount == null ? '—' : `$${fmt(executedAmount)}`}</strong></div><div><span>剩余股数</span><strong>{fmt(remaining, 0)}</strong></div>
    </div>
    {!!relevantSummary.length && <div className="orders-table-wrap"><table className="orders-table"><thead><tr><th>按股票 / 方向汇总</th><th>订单数</th><th>委托金额</th><th>成交金额</th><th>剩余数量</th></tr></thead><tbody>
      {relevantSummary.map(row => <tr key={`${row.symbol}-${row.side}`}><td>{row.symbol} · {row.side === 'BUY' ? '买入' : '沽出'}</td><td>{row.order_count}</td><td>{row.ordered_amount == null ? '—' : `$${fmt(row.ordered_amount)}`}</td><td>{row.executed_amount == null ? '—' : `$${fmt(row.executed_amount)}`}</td><td>{fmt(row.remaining_quantity, 0)}</td></tr>)}
    </tbody></table></div>}
    {error && <p className="muted p-4" role="alert">{error}</p>}
    {currentOrder && <div className="orders-reading">
      <div key={currentOrder.reference} className="orders-reading-content">
        <div className="orders-reading-title">
          <span>当前浏览</span><strong>{currentOrder.symbol} · {currentOrder.side === 'BUY' ? '买入' : '沽出'}</strong><span>{currentOrder.raw_status}</span>
        </div>
        <div className="orders-reading-quantity">
          <span>已成交 {fmt(currentOrder.executed_quantity, 0)} / {fmt(currentOrder.ordered_quantity, 0)} 股</span>
          {currentOrder.ordered_quantity > 0 && <progress aria-label="当前订单成交进度" max={currentOrder.ordered_quantity} value={currentOrder.executed_quantity} />}
        </div>
      </div>
    </div>}
    <div className="orders-table-wrap orders-details-scroll" ref={detailsViewport} onScroll={followOrderScroll} role="region" aria-label="订单明细，可滚动" tabIndex={0}>
      <table className="orders-table"><thead><tr><th>日期</th><th>代码 / 交易编号</th><th>方向</th><th>状态</th><th>类型</th><th>价格</th><th>委托 / 成交 / 剩余</th><th>委托金额</th></tr></thead>
        <tbody>{orders.map(order => <tr key={order.reference} data-order-reference={order.reference} data-reading={order.reference === currentOrder?.reference}>
          <td>{order.order_date}</td><td><strong>{order.symbol}</strong><small>{order.reference}</small></td>
          <td>{order.side === 'BUY' ? '买入' : '沽出'}</td><td>{order.raw_status}</td>
          <td>{order.order_type === 'LIMIT' ? '限价盘' : order.order_type === 'MARKET' ? '市价盘' : '止蚀限价盘'}</td>
          <td>{order.price == null ? '—' : `$${fmt(order.price, 3)}`}</td>
          <td>{fmt(order.ordered_quantity, 0)} / {fmt(order.executed_quantity, 0)} / {fmt(order.remaining_quantity, 0)}</td>
          <td>{order.price == null ? '—' : `$${fmt(order.price * order.ordered_quantity)}`}</td>
        </tr>)}
        {!orders.length && <tr><td colSpan={8} className="empty-orders">{loading ? '正在加载订单…' : '暂无此分类订单。请确认汇丰扩展已启用后台检查。'}</td></tr>}</tbody>
      </table>
    </div>
    <p className="muted p-4">汇总按当前本地订单库计算；自动检查覆盖汇丰订单页的当前日期范围和第一页，其他页面可手动检查同步。</p>
  </section>
}
