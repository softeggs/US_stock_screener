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

async function syncCurrentSnapshot({ lastResult, fetchImpl, storage }) {
  if (!lastResult || lastResult.status !== 'connected' || !Number.isFinite(lastResult.checkedAt) || Date.now() - lastResult.checkedAt > 180_000 || !isSafeSnapshot({
    page: lastResult.page, complete: lastResult.complete, items: lastResult.positions, warnings: lastResult.warnings,
  })) throw new Error('当前没有完整且有效的持仓快照，请先点击“立即检查”')
  const response = await fetchImpl('http://127.0.0.1:8000/api/positions/sync', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      positions: lastResult.positions.map(item => ({ ...item, source: 'hsbc_sync', note: '' })),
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

globalThis.HsbcLogic = { classifyPage, isSafeSnapshot, makeParserText, computeDiff, syncPendingSnapshot, syncCurrentSnapshot }
