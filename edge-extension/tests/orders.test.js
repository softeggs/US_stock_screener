import test from 'node:test'
import assert from 'node:assert/strict'
import '../logic.js'

const { classifyOrderStatus, isSafeOrderSnapshot, syncOrderSnapshot } = globalThis.HsbcLogic
const row = {
  reference: 'P-10001', symbol: 'AAPL', order_date: '2026-12-10', raw_status: '部份執行',
  side: 'BUY', order_type: 'LIMIT', price: 195.5, ordered_quantity: 10,
  executed_quantity: 4, remaining_quantity: 6, currency: 'USD',
}

test('maps all HSBC order statuses into the three categories', () => {
  assert.equal(classifyOrderStatus('全部執行'), 'filled')
  for (const status of ['有待處理', '有待執行', '有待取消', '部份執行']) assert.equal(classifyOrderStatus(status), 'pending')
  for (const status of ['全部取消', '部份取消', '未能執行']) assert.equal(classifyOrderStatus(status), 'invalid')
  assert.throws(() => classifyOrderStatus('未知狀態'), /未知交易状态/)
})

test('validates complete order snapshots and blocks unknown or duplicate rows', () => {
  assert.equal(isSafeOrderSnapshot({ page: 'order-status', rows: [row], warnings: [] }), true)
  assert.equal(isSafeOrderSnapshot({ page: 'holdings', rows: [row], warnings: [] }), false)
  assert.equal(isSafeOrderSnapshot({ page: 'order-status', rows: [{ ...row, raw_status: '新狀態' }], warnings: [] }), false)
  assert.equal(isSafeOrderSnapshot({ page: 'order-status', rows: [row, row], warnings: [] }), false)
  assert.equal(isSafeOrderSnapshot({ page: 'order-status', rows: [row], warnings: ['incomplete'] }), false)
})

test('sends orders only after current preview confirmation and rejects stale snapshot', async () => {
  let writes = 0
  const snapshot = { rows: [row] }
  const lastResult = { page: 'order-status', rows: [row], warnings: [], checkedAt: Date.now() }
  const result = await syncOrderSnapshot({ snapshot, lastResult, fetchImpl: async (url, options) => {
    writes += 1
    assert.match(url, /api\/orders\/sync$/)
    assert.deepEqual(JSON.parse(options.body), { orders: [row] })
    return { ok: true, json: async () => ({ inserted: 1 }) }
  } })
  assert.equal(result.inserted, 1)
  assert.equal(writes, 1)
  await assert.rejects(syncOrderSnapshot({ snapshot, lastResult: { ...lastResult, checkedAt: 0 }, fetchImpl: async () => { writes += 1 } }), /过期/)
  assert.equal(writes, 1)
})

test('maps visible column headings to data cells when the stock column is a row header', () => {
  const headers = [
    { key: 'COMMON_STOCK_CODE', text: '股票編號' }, { text: '交易日期' },
    { text: '交易狀況' }, { text: '交易類別' }, { text: '指示類別' },
    { text: '價格' }, { text: '數量' }, { text: '交易編號' },
  ]
  const map = globalThis.HsbcLogic.orderColumnIndexes(headers, 7)
  assert.equal(map.ORDER_STATUS_ORDER_DATE, 0)
  assert.equal(map.COMMON_ORDER_STATUS, 1)
  assert.equal(map.ORDER_STATUS_ORDER_QUANTITY, 5)
  assert.equal(map.ORDER_STATUS_ORDER_REFERENCE_NO, 6)
})

test('does not map ambiguous duplicate column headings', () => {
  const map = globalThis.HsbcLogic.orderColumnIndexes([
    { text: '股票編號' }, { text: '數量' }, { text: '數量' },
  ], 2)
  assert.equal(map.ORDER_STATUS_ORDER_QUANTITY, undefined)
})

test('anchors a real-page row to its visible date even with an extra cell', () => {
  const headers = ['股票編號', '交易日期', '交易狀況', '交易類別', '指示類別', '價格', '交易數量', '交易編號'].map(text => ({ text }))
  const cells = ['2026年12月10日 美國東岸時間', '全部執行', '買入', '限價盤', '123.450 美元', '1', 'P-12345', '']
  const map = globalThis.HsbcLogic.orderColumnIndexes(headers, cells.length, cells)
  assert.equal(map.ORDER_STATUS_ORDER_DATE, 0)
  assert.equal(map.COMMON_ORDER_STATUS, 1)
  assert.equal(map.ORDER_STATUS_ORDER_QUANTITY, 5)
  assert.equal(map.ORDER_STATUS_ORDER_REFERENCE_NO, 6)
})

test('rejects equal-length stock headers when date evidence is ambiguous', () => {
  const headers = ['股票編號', '交易日期', '交易狀況'].map(text => ({ text }))
  assert.deepEqual(globalThis.HsbcLogic.orderColumnIndexes(headers, 3, ['unknown', 'unknown', 'unknown']), {})
})

test('content script reads correctly aligned fields from a synthetic order row', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  const labels = ['股票編號', '交易日期', '交易狀況', '交易類別', '指示類別', '價格', '交易數量', '交易編號']
  const values = ['2026年12月10日 美國東岸時間', '全部執行', '買入', '限價盤', '123.450 美元', '1', 'P-12345', '']
  const cells = values.map(innerText => ({ innerText, querySelectorAll: () => [] }))
  const rowHeader = { innerText: 'TEST', querySelector: () => ({ innerText: 'TEST' }) }
  const domRow = { querySelector: () => rowHeader, querySelectorAll: () => cells }
  const table = { querySelectorAll: selector => selector.includes('columnheader')
    ? labels.map(innerText => ({ innerText, querySelector: () => null, getAttribute: () => null })) : [domRow] }
  let listener
  const context = {
    HsbcLogic: globalThis.HsbcLogic,
    document: { querySelector: selector => selector.startsWith('#stb-order') ? table : null },
    location: { pathname: '/stb/zh-hk/order-status' },
    chrome: { runtime: { onMessage: { addListener: fn => { listener = fn } } } },
  }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  const result = await new Promise(resolve => listener({ type: 'CHECK_ORDERS' }, {}, resolve))
  assert.equal(result.ok, true)
  assert.equal(result.rows[0].symbol, 'TEST')
  assert.equal(result.rows[0].order_date, '2026-12-10')
  assert.equal(result.rows[0].raw_status, '全部執行')
  assert.equal(result.rows[0].price, 123.45)
  assert.equal(result.rows[0].ordered_quantity, 1)
  assert.equal(result.rows[0].executed_quantity, 1)
})

test('recognizes both market-price glyphs seen on HSBC pages', () => {
  assert.equal(globalThis.HsbcLogic.classifyOrderType('巿價盤'), 'MARKET')
  assert.equal(globalThis.HsbcLogic.classifyOrderType('市價盤'), 'MARKET')
  assert.equal(globalThis.HsbcLogic.classifyOrderType('限價盤'), 'LIMIT')
  assert.equal(globalThis.HsbcLogic.classifyOrderType('-'), '')
})

test('matches detail to the exact unresolved order and preserves full-batch validation', () => {
  const candidate = { ...row, reference: 'S-TEST1', raw_status: '未能執行', side: '', order_type: 'STOP_LOSS_LIMIT', price: 100, executed_quantity: 0, remaining_quantity: 0 }
  const previous = { page: 'order-status', checkedAt: Date.now(), rows: [], warnings: ['方向未识别'], unresolved: [{ order: candidate, warning: '方向未识别', previewIndex: 0 }], preview: [{}], visibleCount: 1 }
  const detail = { reference: 'S-TEST1', symbol: 'AAPL', side: 'SELL', order_type: 'STOP_LOSS_LIMIT', stop_price: 100, price: 99, ordered_quantity: 10, executed_quantity: 0, remaining_quantity: 0, raw_status: '未能執行' }
  const result = globalThis.HsbcLogic.applyOrderDetail(previous, detail)
  assert.equal(result.ok, true)
  assert.equal(result.rows[0].side, 'SELL')
  assert.equal(result.rows[0].price, 99)
  assert.equal(previous.rows.length, 0)
  assert.throws(() => globalThis.HsbcLogic.applyOrderDetail(previous, { ...detail, reference: 'S-OTHER' }), /匹配/)
  assert.throws(() => globalThis.HsbcLogic.applyOrderDetail(previous, { ...detail, ordered_quantity: 11 }), /不一致/)
  assert.throws(() => globalThis.HsbcLogic.applyOrderDetail({ ...previous, checkedAt: 0 }, detail), /过期/)
})

test('retains an unresolved stop order for detail matching', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  const labels = ['股票編號', '交易日期', '交易狀況', '交易類別', '指示類別', '價格', '交易數量', '交易編號']
  const values = ['2026年12月10日 美國東岸時間', '未能執行', '止蝕限價盤', '-', '100 美元', '10', 'S-TEST1', '']
  const cells = values.map(innerText => ({ innerText, querySelectorAll: () => [] }))
  const rowHeader = { innerText: 'AAPL', querySelector: () => ({ innerText: 'AAPL' }) }
  const domRow = { querySelector: () => rowHeader, querySelectorAll: () => cells }
  const table = { querySelectorAll: selector => selector.includes('columnheader') ? labels.map(innerText => ({ innerText, querySelector: () => null, getAttribute: () => null })) : [domRow] }
  let listener
  const context = { HsbcLogic: globalThis.HsbcLogic, document: { querySelector: selector => selector.startsWith('#stb-order') ? table : null },
    location: { pathname: '/stb/zh-hk/order-status' }, chrome: { runtime: { onMessage: { addListener: fn => { listener = fn } } } } }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  const result = await new Promise(resolve => listener({ type: 'CHECK_ORDERS' }, {}, resolve))
  assert.equal(result.ok, false)
  assert.equal(result.unresolved.length, 1)
  assert.equal(result.unresolved[0].order.order_type, 'STOP_LOSS_LIMIT')
  assert.equal(result.unresolved[0].order.reference, 'S-TEST1')
  assert.match(result.warnings[0], /方向未识别/)
})
