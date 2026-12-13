const LOGIN_MARKERS = ['session expired', 'session timed out', '會話已過期', '工作階段已逾時', '登入時段已完結', '登入已失效', '請重新登入']
const HOLDING_HEADERS = ['COMMON_STOCK_CODE', '股票編號', '股票编号']
const REQUIRED_HEADER_GROUPS = [
  ['COMMON_STOCK_CODE', '股票編號', '股票编号'],
  ['COMMON_QUANTITY', '數量', '数量'],
  ['COMMON_TRADABLE_QUANTITY', '可交易數量', '可交易数量'],
  ['COMMON_MARKET_VALUE', '市值'],
  ['COMMON_UNREALISED_GAIN_LOSS_WITHOUT_SPACE', '未變現賺/蝕', '未变现赚/蚀'],
  ['COMMON_AVERAGE_PURCHASE_PRICE', '平均買入價', '平均买入价'],
]

function classifyPage({ url, text = '', headers = [] }) {
  const parsedUrl = new URL(url)
  if (parsedUrl.hostname !== 'investments4.personal-banking.hsbc.com.hk') {
    return { status: 'unknown', page: 'unknown', diagnostic: 'wrong_origin' }
  }
  const normalized = text.toLowerCase()
  const isHoldingsPath = /\/portfolio(?:\/|$)/i.test(parsedUrl.pathname)
  const hasStockHeader = headers.some(header => HOLDING_HEADERS.includes(header)) || HOLDING_HEADERS.some(h => text.includes(h))
  const hasSignedInMarker = headers.includes('COMMON_LOGOFF') || /登出/.test(text)
  if (isHoldingsPath && (LOGIN_MARKERS.some(marker => normalized.includes(marker.toLowerCase())) || /登入時段即將完結|登入時段即將結束/.test(text))) {
    return { status: 'unknown', page: 'holdings', diagnostic: 'session_warning_not_proven_expired' }
  }
  if (isHoldingsPath && hasStockHeader && hasSignedInMarker) {
    const complete = REQUIRED_HEADER_GROUPS.every(group =>
      group.some(key => headers.includes(key) || text.includes(key))
    )
    return { status: 'connected', page: 'holdings', diagnostic: complete ? '' : 'partial_holdings_table', complete }
  }
  const hasLoginPath = /\/login(?:\/|$)/i.test(parsedUrl.pathname)
  if (hasLoginPath) return { status: 'expired', page: 'login', diagnostic: 'login_or_expiry_marker' }
  return { status: 'unknown', page: isHoldingsPath ? 'holdings' : 'other', diagnostic: 'page_state_not_confirmed' }
}

function isSafeSnapshot({ page, complete, items, warnings }) {
  if (page !== 'holdings' || complete !== true || !Array.isArray(items) || items.length === 0 || !Array.isArray(warnings) || warnings.length > 0) return false
  const symbols = new Set()
  for (const item of items) {
    if (!item || typeof item.symbol !== 'string' || !/^[A-Z0-9.^=-]{1,15}$/.test(item.symbol)) return false
    if (symbols.has(item.symbol)) return false
    symbols.add(item.symbol)
    for (const field of ['shares', 'available_shares', 'avg_cost']) {
      if (!Number.isFinite(item[field])) return false
    }
    if (item.shares <= 0 || item.available_shares < 0 || item.available_shares > item.shares || item.avg_cost <= 0) return false
  }
  return true
}

function makeParserText(rows) {
  return rows.map(row => `${row.symbol}\t${row.price}\t${row.shares} (${row.available})\t${row.marketValue}\t${row.pnl}`).join('\n')
}

function computeDiff(previous, current) {
  const before = new Map(previous.map(item => [item.symbol, item]))
  const after = new Map(current.map(item => [item.symbol, item]))
  const symbols = [...new Set([...before.keys(), ...after.keys()])].sort()
  const diff = []
  for (const symbol of symbols) {
    const oldItem = before.get(symbol)
    const newItem = after.get(symbol)
    if (!oldItem) diff.push({ symbol, kind: 'added', before: null, after: newItem })
    else if (!newItem) diff.push({ symbol, kind: 'removed', before: oldItem, after: null })
    else if (['shares', 'available_shares', 'avg_cost'].some(key => Number(oldItem[key]) !== Number(newItem[key]))) {
      diff.push({ symbol, kind: 'changed', before: oldItem, after: newItem })
    }
  }
  return diff
}

async function syncPendingSnapshot({ pending, lastResult, fetchImpl, storage }) {
  if (!pending || !lastResult || lastResult.status !== 'connected' || !Number.isFinite(lastResult.checkedAt) || Date.now() - lastResult.checkedAt > 180_000 || !isSafeSnapshot({
    page: lastResult.page, complete: lastResult.complete, items: pending.positions, warnings: lastResult.warnings,
  })) throw new Error('当前没有完整且有效的待确认仓位快照')
  if (JSON.stringify(lastResult.positions) !== JSON.stringify(pending.positions)) {
    throw new Error('待确认快照已过期，请重新检查后再确认')
  }
  const response = await fetchImpl('http://127.0.0.1:8000/api/positions/sync', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      positions: pending.positions.map(item => ({ ...item, source: 'hsbc_sync', note: '' })),
      replace_all: false,
      auto_watch: true,
    }),
  })
  const result = await response.json()
  if (!response.ok) throw new Error(result.detail || `仓位同步失败 (${response.status})`)
  await storage.set({ baseline: pending.positions, lastSyncAt: Date.now() })
  await storage.remove('pending')
  return result
}

async function syncCurrentSnapshot({ lastResult, fetchImpl, storage, preserveNotes = false }) {
  if (!lastResult || lastResult.status !== 'connected' || !Number.isFinite(lastResult.checkedAt) || Date.now() - lastResult.checkedAt > 180_000 || !isSafeSnapshot({
    page: lastResult.page, complete: lastResult.complete, items: lastResult.positions, warnings: lastResult.warnings,
  })) throw new Error('当前没有完整且有效的持仓快照，请先点击“立即检查”')
  let notes = new Map()
  if (preserveNotes) {
    const existing = await fetchImpl('http://127.0.0.1:8000/api/positions')
    if (!existing.ok) throw new Error('无法读取本机持仓备注，已暂停同步')
    const positions = await existing.json()
    if (!Array.isArray(positions)) throw new Error('本机持仓数据异常，已暂停同步')
    notes = new Map(positions.map(item => [item.symbol, item.note || '']))
  }
  const response = await fetchImpl('http://127.0.0.1:8000/api/positions/sync', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      positions: lastResult.positions.map(item => ({ ...item, source: 'hsbc_sync', note: notes.get(item.symbol) || '' })),
      replace_all: false,
      auto_watch: true,
    }),
  })
  const result = await response.json()
  if (!response.ok) throw new Error(result.detail || `仓位同步失败 (${response.status})`)
  await storage.set({ baseline: lastResult.positions, lastSyncAt: Date.now() })
  await storage.remove('pending')
  return result
}

const ORDER_STATUS_MAP = {
  '全部執行': 'filled', '全部执行': 'filled',
  '有待處理': 'pending', '有待处理': 'pending', '有待執行': 'pending', '有待执行': 'pending',
  '有待取消': 'pending', '部份執行': 'pending', '部分執行': 'pending', '部分执行': 'pending',
  '全部取消': 'invalid', '部份取消': 'invalid', '部分取消': 'invalid', '未能執行': 'invalid', '未能执行': 'invalid',
}

function orderColumnIndexes(headers, cellCount, cellTexts = null) {
  const aliases = {
    COMMON_STOCK_CODE: ['股票編號', '股票编号'],
    ORDER_STATUS_ORDER_DATE: ['交易日期'], COMMON_ORDER_STATUS: ['交易狀況', '交易状况', '交易狀態', '交易状态'],
    ORDER_STATUS_TRANSACTION_TYPE: ['交易類別', '交易类别'], ORDER_STATUS_ORDER_TYPE: ['指示類別', '指示类别'],
    COMMON_PRICE: ['價格', '价格'], ORDER_STATUS_ORDER_QUANTITY: ['數量', '数量', '交易數量', '交易数量'],
    ORDER_STATUS_ORDER_REFERENCE_NO: ['交易編號', '交易编号'],
  }
  const names = headers.map(({ key, text }) => Object.keys(aliases).find(name =>
    name === key || aliases[name].includes(String(text || '').replace(/\s+/g, ''))))
  // 以日期列交叉核对行数据，避免额外单元格令列数相同时发生整体错位。
  const dateColumn = names.indexOf('ORDER_STATUS_ORDER_DATE')
  const dateCells = Array.isArray(cellTexts) ? cellTexts.flatMap((text, i) => /\d{4}年\d{1,2}月\d{1,2}日/.test(text) ? [i] : []) : []
  const offset = cellTexts && dateColumn >= 0
    ? (dateCells.length === 1 && [0, 1].includes(dateColumn - dateCells[0]) ? dateColumn - dateCells[0] : null)
    : headers.length === cellCount + 1 && names[0] === 'COMMON_STOCK_CODE' ? 1 :
      headers.length === cellCount ? 0 : null
  if (offset == null) return {}
  const result = {}
  for (const name of Object.keys(aliases)) {
    const positions = names.flatMap((value, i) => value === name && i >= offset && i - offset < cellCount ? [i - offset] : [])
    if (positions.length === 1) result[name] = positions[0]
  }
  return result
}

function classifyOrderType(text) {
  if (/止蝕限價盤|止损限价/i.test(text)) return 'STOP_LOSS_LIMIT'
  if (/[市巿]價盤|市价盘/i.test(text)) return 'MARKET'
  if (/限價盤|限价盘/i.test(text)) return 'LIMIT'
  return ''
}

function classifyOrderStatus(status) {
  const normalized = String(status || '').replace(/\s+/g, ' ').trim()
  const category = ORDER_STATUS_MAP[normalized]
  if (!category) throw new Error(`未知交易状态，已阻止同步：${normalized || '（空）'}`)
  return category
}

function isSafeOrderSnapshot({ page, rows, warnings = [] }) {
  if (page !== 'order-status' || !Array.isArray(rows) || !rows.length || warnings.length) return false
  const refs = new Set()
  try {
    for (const row of rows) {
      classifyOrderStatus(row.raw_status)
      if (!row.reference || refs.has(row.reference) || !/^[A-Z0-9.^=-]{1,15}$/.test(row.symbol)) return false
      refs.add(row.reference)
      if (!['BUY', 'SELL'].includes(row.side) || !['LIMIT', 'MARKET', 'STOP_LOSS_LIMIT'].includes(row.order_type)) return false
      if (!/^\d{4}-\d{2}-\d{2}$/.test(row.order_date) || !(row.ordered_quantity > 0)) return false
      if (![row.executed_quantity, row.remaining_quantity].every(Number.isFinite)) return false
      if (row.executed_quantity < 0 || row.remaining_quantity < 0) return false
      if (row.order_type !== 'MARKET' && row.price == null) return false
      if (row.price != null && (!Number.isFinite(row.price) || row.price <= 0)) return false
      if (row.executed_quantity + row.remaining_quantity > row.ordered_quantity + 1e-6) return false
    }
    return true
  } catch { return false }
}

function applyOrderDetail(result, detail) {
  if (!result || !Number.isFinite(result.checkedAt) || Date.now() - result.checkedAt > 180000) throw new Error('订单列表预览已过期，请重新检查')
  const matches = (result.unresolved || []).filter(item => item.order.reference === detail.reference)
  if (matches.length !== 1) throw new Error('详情与待补全订单无法唯一匹配')
  const item = matches[0], order = item.order
  if (detail.side !== 'SELL' || detail.order_type !== 'STOP_LOSS_LIMIT' || order.order_type !== 'STOP_LOSS_LIMIT' ||
      detail.symbol !== order.symbol || detail.raw_status !== order.raw_status || detail.ordered_quantity !== order.ordered_quantity ||
      detail.executed_quantity !== order.executed_quantity || detail.remaining_quantity !== order.remaining_quantity ||
      detail.stop_price !== order.price || !Number.isFinite(detail.price) || detail.price <= 0) throw new Error('详情与列表字段不一致，无法匹配')
  const rows = [...result.rows, { ...order, side: detail.side, price: detail.price }]
  const unresolved = result.unresolved.filter(value => value !== item)
  const warnings = [...result.warnings]
  const index = warnings.indexOf(item.warning)
  if (index < 0) throw new Error('预览状态不一致，请重新检查')
  warnings.splice(index, 1)
  const preview = result.preview.map((value, i) => i === item.previewIndex ? { ...value, sideText: '沽出（详情确认）', typeText: '止蝕限價盤', issue: '', priceText: `${detail.price} USD（最低沽出价）` } : value)
  const ok = rows.length === result.visibleCount && unresolved.length === 0 && isSafeOrderSnapshot({ page: result.page, rows, warnings })
  return { ...result, rows, unresolved, warnings, preview, ok }
}

async function syncOrderSnapshot({ snapshot, lastResult, fetchImpl }) {
  if (!snapshot || !lastResult || lastResult.page !== 'order-status' || Date.now() - lastResult.checkedAt > 180_000 ||
      JSON.stringify(snapshot.rows) !== JSON.stringify(lastResult.rows) ||
      !isSafeOrderSnapshot({ page: lastResult.page, rows: snapshot.rows, warnings: lastResult.warnings })) {
    throw new Error('订单预览已过期或校验失败，请重新检查')
  }
  const response = await fetchImpl('http://127.0.0.1:8000/api/orders/sync', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ orders: snapshot.rows }),
  })
  const result = await response.json()
  if (!response.ok) throw new Error(result.detail || `订单同步失败 (${response.status})`)
  return result
}

globalThis.HsbcLogic = { classifyPage, isSafeSnapshot, makeParserText, computeDiff, syncPendingSnapshot, syncCurrentSnapshot,
  classifyOrderStatus, classifyOrderType, isSafeOrderSnapshot, syncOrderSnapshot, orderColumnIndexes, applyOrderDetail }
