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
  assert.equal(isSafeOrderSnapshot({ page: 'order-status', rows: [{ ...row, executed_quantity: -1 }], warnings: [] }), false)
  assert.equal(isSafeOrderSnapshot({ page: 'order-status', rows: [{ ...row, price: null }], warnings: [] }), false)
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

test('成交详情读取实际价格并把缺少的完整费用保留为未知', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  const info = { querySelector: selector => ({ closest: () => ({ querySelectorAll: () => [{}, { innerText: selector.includes('REFERENCE') ? 'P-123' : 'AAPL' }] }) }) }
  const item = { querySelector: selector => selector === 'h3 button' ? { innerText: '2026年12月14日' } : ({ closest: () => ({ nextElementSibling: { innerText: selector.includes('SHARES') ? '2 股' : '10.250 美元' } }) }), querySelectorAll: () => [] }
  const container = { querySelectorAll: () => [item] }
  let listener
  const context = { HsbcLogic: globalThis.HsbcLogic, document: { querySelector: selector => selector.includes('execution-table') ? container : info }, location: { pathname: '/stb/zh-hk/order-detail' }, chrome: { runtime: { onMessage: { addListener: fn => { listener = fn } } } } }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  const result = await new Promise(resolve => listener({ type: 'CHECK_EXECUTION_DETAIL' }, {}, resolve))
  assert.equal(result.ok, true)
  assert.equal(result.detail.executions[0].price, 10.25)
  assert.equal(result.detail.executions[0].date, '2026-12-14')
  assert.equal(result.detail.fee_total, null)
  assert.equal(result.detail.fees_complete, false)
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

test('从同一订单行的可见价格提示框读取止蚀限价卖单', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  const labels = ['股票編號', '交易日期', '交易狀況', '交易類別', '指示類別', '價格', '交易數量', '交易編號']
  const values = ['2026年12月10日', '未能執行', '止蝕限價盤', '-', '98.000 美元', '2', 'S-TEST1']
  let shown = false
  const tooltip = { innerText: '指示類別\n價格\n止蝕價\n98.000 美元\n最低沽出價\n97.900 美元', getAttribute: () => shown ? 'false' : 'true' }
  const button = { getAttribute: () => 'price-tip', click: () => { shown = !shown }, dispatchEvent: () => {} }
  const cells = values.map((innerText, i) => ({ innerText, querySelectorAll: selector => i === 4 && selector === '[role="tooltip"]' ? [tooltip] : i === 4 && selector === 'button[data-tooltipref]' ? [button] : [] }))
  tooltip.id = 'price-tip'
  const header = { innerText: 'AAPL', querySelector: () => ({ innerText: 'AAPL' }) }
  const domRow = { querySelector: () => header, querySelectorAll: () => cells }
  const table = { querySelectorAll: selector => selector.includes('columnheader') ? labels.map(innerText => ({ innerText, querySelector: () => null, getAttribute: () => null })) : [domRow] }
  let listener
  const context = { HsbcLogic: globalThis.HsbcLogic, setTimeout, MouseEvent: class { constructor(type) { this.type = type } }, getComputedStyle: () => ({ display: 'block', visibility: 'visible' }),
    document: { querySelector: selector => selector.startsWith('#stb-order') ? table : null }, location: { pathname: '/stb/zh-hk/order-status' },
    chrome: { runtime: { onMessage: { addListener: fn => { listener = fn } } } } }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  const result = await new Promise(resolve => listener({ type: 'CHECK_ORDERS' }, {}, resolve))
  assert.equal(result.ok, true)
  assert.equal(result.rows[0].side, 'SELL')
  assert.equal(result.rows[0].price, 97.9)
  assert.equal(shown, false)
  tooltip.innerText = '止蝕價\n99.000 美元\n最低沽出價\n97.900 美元'
  const mismatch = await new Promise(resolve => listener({ type: 'CHECK_ORDERS' }, {}, resolve))
  assert.equal(mismatch.ok, false)
  assert.equal(mismatch.rows.length, 0)
  assert.equal(mismatch.unresolved.length, 1)
  assert.equal(shown, false)
  tooltip.innerText = '止蝕價\n98.000 美元'
  const missing = await new Promise(resolve => listener({ type: 'CHECK_ORDERS' }, {}, resolve))
  assert.equal(missing.ok, false)
  assert.equal(missing.rows.length, 0)
  assert.equal(shown, false)
})

test('当价格提示只响应鼠标悬停时仍能读取并恢复隐藏', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  const labels = ['股票編號', '交易日期', '交易狀況', '交易類別', '指示類別', '價格', '交易數量', '交易編號']
  const values = ['2026年12月10日', '未能執行', '止蝕限價盤', '-', '98.000 美元', '2', 'S-TEST1']
  let shown = false
  const tooltip = { id: 'price-tip', innerText: '止蝕價\n98.000 美元\n最低沽出價\n97.900 美元', getAttribute: () => shown ? 'false' : 'true' }
  const button = { getAttribute: () => 'price-tip', click: () => {}, dispatchEvent: event => { if (event.type === 'mouseover') shown = true; if (event.type === 'mouseout') shown = false } }
  const cells = values.map((innerText, i) => ({ innerText, querySelectorAll: selector => i === 4 && selector === '[role="tooltip"]' ? [tooltip] : i === 4 && selector === 'button[data-tooltipref]' ? [button] : [] }))
  const header = { innerText: 'AAPL', querySelector: () => ({ innerText: 'AAPL' }) }
  const domRow = { querySelector: () => header, querySelectorAll: () => cells }
  const table = { querySelectorAll: selector => selector.includes('columnheader') ? labels.map(innerText => ({ innerText, querySelector: () => null, getAttribute: () => null })) : [domRow] }
  let listener
  const context = { HsbcLogic: globalThis.HsbcLogic, setTimeout, MouseEvent: class { constructor(type) { this.type = type } }, getComputedStyle: () => ({ display: 'block', visibility: 'visible' }),
    document: { querySelector: selector => selector.startsWith('#stb-order') ? table : null }, location: { pathname: '/stb/zh-hk/order-status' }, chrome: { runtime: { onMessage: { addListener: fn => { listener = fn } } } } }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  const result = await new Promise(resolve => listener({ type: 'CHECK_ORDERS' }, {}, resolve))
  assert.equal(result.ok, true)
  assert.equal(result.rows[0].price, 97.9)
  assert.equal(shown, false)
})

test('仅接受目标交易编号所在单元格的唯一银行详情链接', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  const labels = ['股票編號', '交易日期', '交易狀況', '交易類別', '指示類別', '價格', '交易數量', '交易編號']
  const values = ['2026年12月10日', '未能執行', '止蝕限價盤', '-', '100', '10', 'S-TEST1']
  const anchor = { href: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/order-detail?id=1', getClientRects: () => [1] }
  const cells = values.map((innerText, i) => ({ innerText, querySelectorAll: () => i === 6 ? [anchor] : [] }))
  const row = { querySelector: () => ({}), querySelectorAll: () => cells }
  const table = { querySelectorAll: selector => selector.includes('columnheader') ? labels.map(innerText => ({ innerText, querySelector: () => null, getAttribute: () => null })) : [row] }
  let listener
  const context = { HsbcLogic: globalThis.HsbcLogic, URL, document: { querySelector: () => table },
    location: { pathname: '/stb/zh-hk/order-status', href: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/order-status' },
    chrome: { runtime: { onMessage: { addListener: fn => { listener = fn } } } } }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  const response = await new Promise(resolve => listener({ type: 'GET_ORDER_DETAIL_LINK', reference: 'S-TEST1' }, {}, resolve))
  assert.equal(response.ok, true)
  assert.equal(response.url, anchor.href)
  anchor.href = 'https://example.com/stb/zh-hk/order-detail?id=1'
  const unsafe = await new Promise(resolve => listener({ type: 'GET_ORDER_DETAIL_LINK', reference: 'S-TEST1' }, {}, resolve))
  assert.equal(unsafe.ok, false)
})

test('根据订单编号展开对应行并只点击交易详情入口', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  const labels = ['股票編號', '交易日期', '交易狀況', '交易類別', '指示類別', '價格', '交易數量', '交易編號']
  const values = ['2026年12月10日', '未能執行', '止蝕限價盤', '-', '100', '10', 'S-TEST1']
  const cells = values.map(innerText => ({ innerText }))
  let expanded = false, clicked = 0
  const header = { getAttribute: name => name === 'aria-controls' ? 'expand-row-5' : expanded ? 'true' : 'false', click: () => { expanded = true } }
  const link = { getAttribute: name => name === 'href' ? '/stb/zh-hk/order-detail' : null, getClientRects: () => [1], querySelector: () => ({}), click: () => { clicked++ } }
  const detail = { querySelectorAll: () => expanded ? [link] : [] }
  const row = { querySelector: () => header, querySelectorAll: () => cells }
  const table = { querySelectorAll: selector => selector.includes('columnheader') ? labels.map(innerText => ({ innerText, querySelector: () => null, getAttribute: () => null })) : [row] }
  let listener
  const context = { HsbcLogic: globalThis.HsbcLogic, URL, setTimeout, document: { querySelector: () => table, getElementById: () => detail },
    location: { pathname: '/stb/zh-hk/order-status', href: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/order-status' },
    chrome: { runtime: { onMessage: { addListener: fn => { listener = fn } } } } }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  const response = await new Promise(resolve => { listener({ type: 'OPEN_ORDER_DETAIL', reference: 'S-TEST1' }, {}, resolve); setTimeout(() => resolve(null), 200) })
  assert.equal(response?.ok, true)
  await new Promise(resolve => setTimeout(resolve, 10))
  assert.equal(clicked, 1)
})

test('专用页面检查前选择美国市场并确认选中', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  let selected = false, clicks = 0, listener
  const market = { dataset: {}, getAttribute: () => selected ? 'true' : 'false', click: () => { selected = true; clicks++ } }
  const context = { HsbcLogic: globalThis.HsbcLogic, setTimeout, document: { querySelector: selector => selector === '#tab_COMMON_MARKET_US' ? market : null },
    location: { pathname: '/stb/zh-hk/order-status' }, chrome: { runtime: { onMessage: { addListener: fn => { listener = fn } } } } }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  const response = await new Promise(resolve => { listener({ type: 'SELECT_US_MARKET' }, {}, resolve); setTimeout(() => resolve(null), 300) })
  assert.equal(response?.ok, true)
  assert.equal(clicks, 1)
})

test('投资组合页加载后自动切换至美国市场，用户手动切换后不再抢焦点', async () => {
  const { readFile } = await import('node:fs/promises')
  const vm = await import('node:vm')
  let usSelected = false, usClicks = 0, observeCb = null, clickListener = null
  const market = {
    dataset: {},
    getClientRects: () => [{}],
    getAttribute: () => usSelected ? 'true' : 'false',
    click: () => { usSelected = true; usClicks++ },
  }
  const doc = {
    documentElement: {},
    body: { innerText: '' },
    querySelector: selector => selector === '#tab_COMMON_MARKET_US' ? market : null,
    querySelectorAll: () => [],
    addEventListener: (type, fn) => { if (type === 'click') clickListener = fn },
  }
  class MockObserver {
    constructor(cb) { observeCb = cb }
    observe() {}
  }
  const context = {
    HsbcLogic: globalThis.HsbcLogic,
    URL,
    MutationObserver: MockObserver,
    setTimeout: fn => { fn(); return 1 },
    document: doc,
    location: { pathname: '/stb/zh-hk/portfolio', href: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' },
    chrome: { runtime: { onMessage: { addListener: () => {} }, sendMessage: async () => ({}) } },
  }
  vm.runInNewContext(await readFile(new URL('../content.js', import.meta.url), 'utf8'), context)
  assert.equal(usClicks, 1, '首次加载应自动点击美国市场')
  // 模拟用户手动切回港股标签并触发 DOM 变更，不得再次强切美国市场。
  usSelected = false
  delete market.dataset.hsbcSelectRequested
  clickListener({ isTrusted: true, target: { closest: sel => sel === '[id^="tab_COMMON_MARKET_"]' ? {} : null } })
  observeCb()
  assert.equal(usClicks, 1, '用户手动切换市场后不得自动抢回')
})
