import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

test('登录后完整数据自动同步，异常订单不写入且停止后不检查', async () => {
  const handlers = {}
  const event = name => ({ addListener: fn => { handlers[name] = fn } })
  const updateListeners = new Set()
  const local = { backgroundEnabled: false }
  const session = {}
  const storage = data => ({
    get: async keys => Object.fromEntries(keys.filter(key => key in data).map(key => [key, data[key]])),
    set: async values => Object.assign(data, values),
    remove: async key => { delete data[key] },
  })
  const tabs = new Map()
  let maxTabCount = 0
  let next = 1
  let orderPrice = 10
  let stopOrder = false
  let expired = false
  let marketSelections = 0
  let refreshRequest = null
  let syncCounter = 0
  let queryModeTabs = []
  const unresolvedOrder = { reference: 'STOP1', symbol: 'AAPL', order_date: '2026-12-10', raw_status: '未能執行', side: '', order_type: 'STOP_LOSS_LIMIT', price: 100, ordered_quantity: 10, executed_quantity: 0, remaining_quantity: 0, currency: 'USD' }
  const calls = []
  const api = {
    storage: { local: storage(local), session: storage(session), onChanged: event('change') },
    runtime: { id: 'test-extension', onInstalled: event('install'), onStartup: event('startup'), onMessage: event('message') },
    alarms: { clear: async () => {}, create: async () => {}, onAlarm: event('alarm') },
    notifications: { create: () => {}, onClicked: event('notification') }, action: { openPopup: async () => {} },
    tabs: {
      onUpdated: { addListener: fn => updateListeners.add(fn), removeListener: fn => updateListeners.delete(fn) },
      create: async ({ url }) => {
        const finalUrl = expired ? 'https://www.hsbc.com.hk/login' : url
        const tab = { id: next++, url: finalUrl, status: 'complete' }
        tabs.set(tab.id, tab)
        maxTabCount = Math.max(maxTabCount, tabs.size)
        return tab
      },
      get: async id => { if (!tabs.has(id)) throw new Error('missing'); return tabs.get(id) },
      reload: async id => { if (expired) tabs.get(id).url = 'https://www.hsbc.com.hk/login'; queueMicrotask(() => { for (const fn of updateListeners) fn(id, { status: 'complete' }) }) },
      update: async (id, props) => { Object.assign(tabs.get(id), props); queueMicrotask(() => { for (const fn of updateListeners) fn(id, { status: 'complete' }) }) },
      goBack: async id => { tabs.get(id).url = 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/order-status' },
      sendMessage: async (id, message) => {
        if (message.type === 'SELECT_US_MARKET') { marketSelections++; return { ok: true } }
        if (message.type === 'CHECK_HOLDINGS') return { ok: true, status: 'connected', page: 'holdings', complete: true, rawText: 'fixture' }
        if (message.type === 'OPEN_ORDER_DETAIL') { tabs.get(id).url = 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/order-detail'; return { ok: true } }
        if (message.type === 'CHECK_ORDER_DETAIL') return { ok: true, detail: { ...unresolvedOrder, side: 'SELL', stop_price: 100, price: 99 } }
        if (stopOrder) return { ok: false, page: 'order-status', rows: [], unresolved: [{ order: unresolvedOrder, warning: '方向未识别', previewIndex: 0 }], warnings: ['方向未识别'], checkedAt: Date.now(), preview: [{}], visibleCount: 1 }
        return { ok: true, page: 'order-status', rows: [{ reference: 'A', symbol: 'AAPL', order_date: '2026-12-10', raw_status: '全部執行', side: 'BUY', order_type: 'LIMIT', price: orderPrice, ordered_quantity: 1, executed_quantity: 1, remaining_quantity: 0 }], warnings: [], checkedAt: Date.now(), preview: [], visibleCount: 1 }
      },
      remove: async id => { tabs.delete(id); queryModeTabs = queryModeTabs.filter(t => t.id !== id) }, query: async () => queryModeTabs,
    },
  }
  const context = vm.createContext({ chrome: api, URL, Date, setTimeout, clearTimeout, console,
    fetch: async (url, options) => {
      calls.push([url, options])
      if (/\/sync$/.test(url)) syncCounter++
      return { ok: true, json: async () => url.endsWith('/api/positions') ? [{ symbol: 'A', note: '保留备注' }]
        : url.endsWith('/execution-needed') ? []
        : url.endsWith('/refresh-claim') ? refreshRequest
        : url.endsWith('/sync-times') ? { positions: new Date(100000 + syncCounter * 1000).toISOString(), orders: new Date(100000 + syncCounter * 1000).toISOString() }
        : ({ items: [{ symbol: 'A', shares: 1, available_shares: 1, avg_cost: 1 }], warnings: [] }) }
    },
  })
  for (const file of ['logic.js', 'background.js', 'debug-log.js', 'keepalive.js']) vm.runInContext(await readFile(new URL(`../${file}`, import.meta.url), 'utf8'), context)
  context.importScripts = () => {}
  vm.runInContext(await readFile(new URL('../service-worker.js', import.meta.url), 'utf8'), context)
  const recoveryTabs = [{ id: 501, url: 'https://www.hsbc.com.hk/zh-hk/online/dashboard/' }]
  queryModeTabs = recoveryTabs
  api.scripting = { executeScript: async () => [{ result: { logout: true, tradingLink: true, expired: false } }] }
  await vm.runInContext('recoverOpenBankPages(true)', context)
  assert.equal(JSON.parse(calls.filter(([url]) => url.endsWith('/hsbc/status')).at(-1)[1].body).diagnostic, 'dashboard_authenticated')
  const reportsBeforeExpired = calls.filter(([url]) => url.endsWith('/hsbc/status')).length
  api.scripting.executeScript = async () => [{ result: { logout: true, tradingLink: true, expired: true } }]
  await vm.runInContext('recoverOpenBankPages(true)', context)
  assert.equal(calls.filter(([url]) => url.endsWith('/hsbc/status')).length, reportsBeforeExpired + 1)
  assert.equal(JSON.parse(calls.filter(([url]) => url.endsWith('/hsbc/status')).at(-1)[1].body).status, 'expired')
  // 模拟服务重连：即使快捷入口不在页面，也应重新验证并上报已登录主页。
  api.scripting.executeScript = async () => [{ result: { logout: true, tradingLink: false, expired: false } }]
  await vm.runInContext('recoverOpenBankPages(true)', context)
  assert.equal(JSON.parse(calls.filter(([url]) => url.endsWith('/hsbc/status')).at(-1)[1].body).diagnostic, 'dashboard_authenticated')
  assert.equal(tabs.size, 0, '状态心跳不应打开交易页面')
  api.scripting.executeScript = async () => [{ result: { logout: true, tradingLink: false, expired: true } }]
  await vm.runInContext('recoverOpenBankPages(true)', context)
  assert.equal(JSON.parse(calls.filter(([url]) => url.endsWith('/hsbc/status')).at(-1)[1].body).status, 'expired')
  queryModeTabs = []
  const send = (message, sender = { id: 'test-extension' }) => new Promise(resolve => handlers.message(message, sender, resolve))
  assert.equal((await send({ type: 'START_KEEPALIVE', hours: 13 })).ok, false)
  assert.equal((await send({ type: 'START_KEEPALIVE', hours: 12 })).ok, true)
  assert.ok(local.keepaliveUntil - Date.now() > 12 * 3600000 - 5000)
  assert.equal(local.keepaliveHours, 12)
  assert.equal((await send({ type: 'STOP_KEEPALIVE' })).ok, true)
  assert.equal(local.keepaliveUntil, 0)
  const dashboardSender = { id: 'test-extension', tab: { id: 998 }, frameId: 0, url: 'https://www.hsbc.com.hk/zh-hk/online/accounts/' }
  const logMessage = { type: 'DEBUG_LOG', event: 'keepalive_detected', data: { delayMs: 0 } }
  const home = { ...dashboardSender, url: 'https://www.hsbc.com.hk/zh-hk/online/dashboard/' }
  assert.equal((await send(logMessage, home)).ok, true)
  assert.equal(local.debugLogs.at(-1).dashboard, true)
  assert.equal((await send(logMessage, dashboardSender)).ok, true)
  assert.equal((await send(logMessage, { ...home, url: 'https://hsbc.com.hk.example.com/' })).ok, false)
  assert.equal((await send(logMessage, { ...home, frameId: 1 })).ok, false)
  await send({ type: 'DASHBOARD_CONNECTED' }, dashboardSender)
  const dashboardReport = calls.filter(([url]) => url.endsWith('/hsbc/status')).at(-1)
  assert.equal(JSON.parse(dashboardReport[1].body).diagnostic, 'dashboard_authenticated')
  assert.equal(tabs.size, 0, '未启用后台检查时只上报登录，不启动采集')
  const started = await send({ type: 'START_BACKGROUND' })
  assert.equal(started.ok, true)
  assert.equal(local.backgroundEnabled, true)
  assert.equal(marketSelections, 0, '未确认登录时不得创建采集页面')
  const bankSender = { id: 'test-extension', tab: { id: 999 }, frameId: 0, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' }
  await send({ type: 'STATUS', payload: { status: 'connected', page: 'holdings', diagnostic: '' } }, bankSender)
  assert.equal(session.bankLoggedIn, true)
  await send({ type: 'STATUS', payload: { status: 'connected', page: 'holdings', diagnostic: '' } }, bankSender)
  assert.equal(marketSelections, 2, '重复登录状态不得重复触发检查')
  assert.equal(tabs.size, 0, '每轮采集结束应关闭专用页面')
  assert.equal(maxTabCount, 1, '串行查询任何时刻至多存在一个临时查询页')
  assert.equal(marketSelections, 2)
  assert.ok(local.debugLogs.some(entry => entry.event === 'query_tab_opened'))
  assert.ok(local.debugLogs.some(entry => entry.event === 'query_tab_closed'))
  assert.ok(local.debugLogs.some(entry => entry.event === 'auto_holdings_start'))
  assert.ok(local.debugLogs.some(entry => entry.event === 'auto_holdings_ok'))
  assert.ok(local.debugLogs.some(entry => entry.event === 'auto_orders_start'))
  assert.ok(local.debugLogs.some(entry => entry.event === 'auto_orders_ok'))
  assert.ok(calls.some(([url]) => url.endsWith('/hsbc/session-logs')), '调试日志应回调至本机后端')

  // 验证空闲时自动收敛为单个主会话页。
  const userDash = { id: 801, url: 'https://www.hsbc.com.hk/zh-hk/online/dashboard/', active: false }
  const userPort = { id: 802, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio', active: false }
  tabs.set(userDash.id, userDash)
  tabs.set(userPort.id, userPort)
  queryModeTabs = [userDash, userPort]
  await vm.runInContext("enforceSingleIdleSession('test_idle')", context)
  assert.equal(tabs.has(801), false, '空闲时应关闭多余网银主页')
  assert.equal(tabs.has(802), true, '空闲时应保留主股票交易页')
  assert.ok(local.debugLogs.some(entry => entry.event === 'idle_tab_closed'))
  tabs.delete(802)
  queryModeTabs = []
  refreshRequest = { id: 'manual-check', kind: 'orders' }
  await vm.runInContext('claimRefreshRequest()', context)
  assert.equal(JSON.parse(calls.find(([url]) => url.endsWith('/refresh/manual-check/result'))[1].body).ok, true)
  refreshRequest = null
  assert.equal(local.orderPending, null)
  assert.ok(local.lastResult.positions.length)
  assert.ok(calls.some(([url, options]) => url.endsWith('/hsbc/status') && JSON.parse(options.body).status === 'connected'))
  assert.equal(calls.filter(([url]) => /\/orders\/sync$/.test(url)).length, 2)
  const holdingSync = calls.find(([url]) => /\/positions\/sync$/.test(url))
  assert.equal(JSON.parse(holdingSync[1].body).positions[0].note, '保留备注')
  const stale = await send({ type: 'SYNC_ORDERS', expected: '[]' })
  assert.equal(stale.ok, false)
  assert.equal(calls.filter(([url]) => /\/orders\/sync$/.test(url)).length, 2)
  stopOrder = true
  const inspected = await send({ type: 'START_BACKGROUND' })
  assert.equal(inspected.ok, true)
  const lastOrderSync = calls.filter(([url]) => /\/orders\/sync$/.test(url)).at(-1)
  assert.equal(JSON.parse(lastOrderSync[1].body).orders[0].reference, 'STOP1')
  assert.equal(JSON.parse(lastOrderSync[1].body).orders[0].price, 99)
  assert.equal(calls.filter(([url]) => /\/orders\/sync$/.test(url)).length, 3)
  const stopped = await send({ type: 'STOP_BACKGROUND' })
  assert.equal(stopped.ok, true)
  assert.equal(tabs.size, 0)
  session.bankLoggedIn = false
  await send({ type: 'STATUS', payload: { status: 'connected', page: 'holdings', diagnostic: '' } }, bankSender)
  assert.equal(tabs.size, 0, '手动停止后登录不得重新启用采集')
  expired = true
  const failed = await send({ type: 'START_BACKGROUND' })
  assert.equal(failed.ok, false)
  assert.equal(local.backgroundEnabled, true)
  assert.equal(session.bankLoggedIn, false)
  assert.equal(local.lastResult, null)
  assert.equal(local.orderResult, null)
  assert.ok(calls.some(([url, options]) => url.endsWith('/hsbc/status') && JSON.parse(options.body).status === 'expired'))
  assert.equal(tabs.size, 0)
  api.tabs.create = async () => { const tab = { id: next++, url: 'https://www.hsbc.com.hk/zh-hk/auth/', status: 'complete' }; tabs.set(tab.id, tab); return tab }
  const before = next
  for (let i = 0; i < 4; i++) await vm.runInContext('runWhenLoggedIn()', context)
  assert.equal(next, before, '未登录时定时检查不得反复创建银行页面')
  vm.runInContext('bootstrapRunning = new Promise(resolve => { globalThis.finishBootstrap = resolve })', context)
  refreshRequest = { id: 'during-bootstrap', kind: 'positions' }
  const checking = vm.runInContext('claimRefreshRequest()', context)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(calls.some(([url]) => url.endsWith('/refresh/during-bootstrap/result')), false)
  session.bankLoggedIn = true
  local.lastResult = { ok: true }
  syncCounter++
  context.finishBootstrap()
  await checking
  assert.equal(JSON.parse(calls.find(([url]) => url.endsWith('/refresh/during-bootstrap/result'))[1].body).ok, true)
})

test('扫码登录网银主页后默认开启 8 小时续签并保持主页面在美股投资组合', async () => {
  const handlers = {}
  const event = name => ({ addListener: fn => { handlers[name] = fn } })
  const updateListeners = new Set()
  const local = { backgroundEnabled: false, singleIdleSession: true }
  const session = {}
  const storage = data => ({
    get: async keys => Object.fromEntries(keys.filter(key => key in data).map(key => [key, data[key]])),
    set: async values => Object.assign(data, values),
    remove: async key => { delete data[key] },
  })
  const tabs = new Map()
  const dashboardTab = { id: 101, url: 'https://www.hsbc.com.hk/zh-hk/online/dashboard/', active: true, status: 'complete' }
  tabs.set(dashboardTab.id, dashboardTab)
  let next = 200
  let usSelected = 0
  const calls = []
  const api = {
    storage: { local: storage(local), session: storage(session), onChanged: event('change') },
    runtime: { id: 'test-extension', onInstalled: event('install'), onStartup: event('startup'), onMessage: event('message') },
    alarms: { clear: async () => {}, create: async () => {}, onAlarm: event('alarm') },
    notifications: { create: () => {}, onClicked: event('notification') },
    action: { openPopup: async () => {} },
    tabs: {
      onUpdated: { addListener: fn => updateListeners.add(fn), removeListener: fn => updateListeners.delete(fn) },
      create: async ({ url, active = false }) => {
        const finalUrl = url.includes('/stb/?pid=')
          ? 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio'
          : url
        const tab = { id: next++, url: finalUrl, active, status: 'complete' }
        tabs.set(tab.id, tab)
        return tab
      },
      get: async id => { if (!tabs.has(id)) throw new Error('missing'); return tabs.get(id) },
      update: async (id, props) => {
        if (props.active) {
          for (const t of tabs.values()) t.active = false
        }
        Object.assign(tabs.get(id), props)
        return tabs.get(id)
      },
      remove: async id => { tabs.delete(id) },
      query: async ({ url } = {}) => {
        const all = [...tabs.values()]
        if (!url) return all
        const patterns = Array.isArray(url) ? url : [url]
        return all.filter(tab => patterns.some(p => tab.url.startsWith(p.replace(/\*$/, ''))))
      },
      sendMessage: async (_id, message) => {
        if (message.type === 'SELECT_US_MARKET') { usSelected++; return { ok: true } }
        if (message.type === 'CHECK_HOLDINGS') return { ok: true, status: 'connected', page: 'holdings', complete: true, rawText: 'fixture' }
        return { ok: true }
      },
    },
  }
  const context = vm.createContext({
    chrome: api, URL, Date, setTimeout, clearTimeout, console,
    fetch: async (url, options) => {
      calls.push([url, options])
      return { ok: true, json: async () => ({ ok: true }) }
    },
  })
  for (const file of ['logic.js', 'background.js', 'debug-log.js', 'keepalive.js']) {
    vm.runInContext(await readFile(new URL(`../${file}`, import.meta.url), 'utf8'), context)
  }
  context.importScripts = () => {}
  vm.runInContext(await readFile(new URL('../service-worker.js', import.meta.url), 'utf8'), context)
  const send = (message, sender = { id: 'test-extension' }) => new Promise(resolve => handlers.message(message, sender, resolve))

  // 1. 首次扫码登录网银主页（模拟真实主页无可见 /stb/ 直链）：仍应自动开启 8 小时续签并进入美股投资组合作为唯一主页面。
  await send({ type: 'DASHBOARD_CONNECTED', hasTradingLink: false }, { id: 'test-extension', tab: dashboardTab, frameId: 0, url: dashboardTab.url })
  assert.equal(local.keepaliveHours, 8)
  assert.ok(local.keepaliveUntil - Date.now() > 8 * 3600000 - 5000)
  assert.equal(usSelected, 1)
  assert.equal(tabs.has(101), false, '空闲收敛后应关闭旧网银主页')
  const portfolioTab = [...tabs.values()].find(t => t.url.endsWith('/stb/zh-hk/portfolio'))
  assert.ok(portfolioTab, '应保留美股投资组合主页面')
  assert.equal(portfolioTab.active, true, '美股投资组合主页面应被激活')

  // 2. 同会话手动停止续签后，重复上报登录不得重新开启。
  await send({ type: 'STOP_KEEPALIVE' })
  assert.equal(local.keepaliveUntil, 0)
  await send({ type: 'STATUS', payload: { status: 'connected', page: 'holdings', diagnostic: '' } }, { id: 'test-extension', tab: portfolioTab, frameId: 0, url: portfolioTab.url })
  assert.equal(local.keepaliveUntil, 0, '同会话手动停止续签后不得被覆盖')

  // 3. 会话过期并重新登录后，再次自动开启 8 小时续签。
  await send({ type: 'STATUS', payload: { status: 'expired', page: 'login', diagnostic: 'session_expired' } }, { id: 'test-extension', tab: portfolioTab, frameId: 0, url: portfolioTab.url })
  assert.equal(session.sessionKeepaliveApplied, false)
  await send({ type: 'STATUS', payload: { status: 'connected', page: 'holdings', diagnostic: '' } }, { id: 'test-extension', tab: portfolioTab, frameId: 0, url: portfolioTab.url })
  assert.equal(local.keepaliveHours, 8)
  assert.ok(local.keepaliveUntil - Date.now() > 8 * 3600000 - 5000)
})
