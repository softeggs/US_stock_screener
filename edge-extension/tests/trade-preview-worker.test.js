import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

test('扩展只领取一次并保留已打开的银行预览页', async () => {
  const event = { addListener() {}, removeListener() {} }
  let onMessage
  const local = { keepaliveUntil: 0 }, session = { bankLoggedIn: true }
  const storage = data => ({ get: async keys => Object.fromEntries(keys.filter(key => key in data).map(key => [key, data[key]])), set: async values => Object.assign(data, values), remove: async key => { delete data[key] } })
  const calls = [], tabs = new Map()
  const chrome = {
    storage: { local: storage(local), session: storage(session), onChanged: event },
    runtime: { id: 'extension', onInstalled: event, onStartup: event, onMessage: { addListener: callback => { onMessage = callback } } },
    alarms: { clear: async () => {}, create: async () => {}, onAlarm: event },
    notifications: { onClicked: event, create() {} }, action: { openPopup() {} },
    scripting: { executeScript: async () => {} },
    tabs: { onUpdated: event,
      create: async ({ url }) => { const tab = { id: 20, url, status: 'complete' }; tabs.set(20, tab); return tab },
      get: async id => tabs.get(id), update: async (id, data) => { calls.push(['update', id, data]) },
      remove: async id => { tabs.delete(id) },
      sendMessage: async (_id, msg) => { calls.push(['message', msg]); return { ok: true } },
    },
  }
  const item = { id: 'a'.repeat(32), draft: { symbol: 'AAPL', side: 'BUY', price: '10', quantity: 1, expiry: null } }
  const fetch = async (url, options) => {
    calls.push(['fetch', url, options])
    return { ok: true, json: async () => url.endsWith('/trade-preview-claim') ? item : {} }
  }
  const context = vm.createContext({ chrome, fetch, URL, Date, setTimeout, clearTimeout, console })
  for (const file of ['logic.js', 'background.js', 'debug-log.js', 'keepalive.js']) vm.runInContext(await readFile(new URL(`../${file}`, import.meta.url), 'utf8'), context)
  context.importScripts = () => {}
  vm.runInContext(await readFile(new URL('../service-worker.js', import.meta.url), 'utf8'), context)
  await vm.runInContext('claimTradePreview()', context)
  assert.equal(calls.filter(call => call[0] === 'message').length, 1)
  assert.equal(calls.find(call => call[0] === 'message')[1].type, 'PREPARE_TRADE_PREVIEW')
  assert.equal(tabs.has(20), true)
  assert.equal(JSON.parse(calls.find(call => call[0] === 'fetch' && call[1].endsWith('/result'))[2].body).status, 'ready')
  const message = { type: 'TRADE_RECEIPT', id: item.id, reference: 'P-123456' }
  const sendReceipt = sender => new Promise(resolve => onMessage(message, sender, resolve))
  const trusted = { id: 'extension', tab: { id: 20 }, frameId: 0, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' }
  assert.equal((await sendReceipt({ ...trusted, tab: { id: 99 } })).ok, false)
  assert.equal((await sendReceipt(trusted)).ok, true)
  assert.equal(JSON.parse(calls.filter(call => call[0] === 'fetch' && call[1].endsWith('/result')).at(-1)[2].body).status, 'submitted')
  assert.equal((await sendReceipt(trusted)).ok, false)
  let attempts = 0
  chrome.tabs.sendMessage = async () => { attempts++; return new Promise(() => {}) }
  await assert.rejects(vm.runInContext('sendTradePreviewOnce(20, {}, 1)', context), /银行页面响应超时/)
  assert.equal(attempts, 1, '超时后不能重复发送交易请求')
})

test('自动确认授权需匹配标签页、订单状态和本次授权，并先登记回执状态', async () => {
  const event = { addListener() {}, removeListener() {} }
  let listener, status = 'working', auto = true
  const id = 'a'.repeat(32), key = 'tradePreview:20'
  const session = { [key]: id }
  const storage = data => ({ get: async keys => Object.fromEntries(keys.filter(k => k in data).map(k => [k, data[k]])), set: async values => Object.assign(data, values), remove: async k => { delete data[k] } })
  const chrome = { storage: { local: storage({ keepaliveUntil: 0 }), session: storage(session), onChanged: event }, runtime: { id: 'extension', onInstalled: event, onStartup: event, onMessage: { addListener: fn => { listener = fn } } }, alarms: { clear: async () => {}, create: async () => {}, onAlarm: event }, notifications: { onClicked: event }, tabs: { onUpdated: event }, action: {} }
  const fetch = async (_url, options) => {
    if (options?.method === 'POST') { if (status !== 'working') return { ok: false, status: 409 }; status = 'ready'; return { ok: true } }
    return { ok: true, json: async () => ({ status, draft: { auto_confirm: auto } }) }
  }
  const context = vm.createContext({ chrome, fetch, URL, Date, setTimeout, clearTimeout, console })
  for (const file of ['logic.js', 'background.js', 'debug-log.js', 'keepalive.js']) vm.runInContext(await readFile(new URL(`../${file}`, import.meta.url), 'utf8'), context)
  context.importScripts = () => {}
  vm.runInContext(await readFile(new URL('../service-worker.js', import.meta.url), 'utf8'), context)
  const sender = { id: 'extension', tab: { id: 20 }, frameId: 0, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' }
  const authorize = who => new Promise(resolve => listener({ type: 'AUTHORIZE_TRADE_CONFIRM', id }, who, resolve))
  assert.equal((await authorize({ ...sender, tab: { id: 21 } })).ok, false)
  auto = false
  assert.equal((await authorize(sender)).ok, false)
  auto = true
  assert.equal((await authorize(sender)).ok, true)
  assert.equal(status, 'ready')
  assert.equal((await authorize(sender)).ok, false)
})

test('交易提交收到回执后自动关闭临时交易页，仅有唯一汇丰页时保留', async () => {
  const event = { addListener() {}, removeListener() {} }
  let onMessage
  const local = { keepaliveUntil: 0, singleIdleSession: true }
  const session = { bankLoggedIn: true }
  const storage = data => ({
    get: async keys => Object.fromEntries(keys.filter(key => key in data).map(key => [key, data[key]])),
    set: async values => Object.assign(data, values),
    remove: async key => { delete data[key] },
  })
  const tabs = new Map([
    [10, { id: 10, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio', active: false, status: 'complete' }],
  ])
  const item = { id: 'b'.repeat(32), draft: { symbol: 'SNDK', side: 'BUY', price: '85', quantity: 2, expiry: null } }
  let currentItem = item
  const chrome = {
    storage: { local: storage(local), session: storage(session), onChanged: event },
    runtime: { id: 'extension', onInstalled: event, onStartup: event, onMessage: { addListener: fn => { onMessage = fn } } },
    alarms: { clear: async () => {}, create: async () => {}, onAlarm: event },
    notifications: { onClicked: event, create() {} }, action: { openPopup() {} },
    scripting: { executeScript: async () => {} },
    tabs: {
      onUpdated: event,
      query: async () => [...tabs.values()],
      create: async ({ url }) => { const tab = { id: 20, url, active: false, status: 'complete' }; tabs.set(20, tab); return tab },
      get: async id => tabs.get(id),
      update: async (id, data) => { const tab = tabs.get(id); if (tab) Object.assign(tab, data) },
      remove: async id => { tabs.delete(id) },
      sendMessage: async () => ({ ok: true }),
    },
  }
  const fetch = async url => ({ ok: true, json: async () => url.endsWith('/trade-preview-claim') ? currentItem : {} })
  const context = vm.createContext({ chrome, fetch, URL, Date, setTimeout, clearTimeout, console })
  for (const file of ['logic.js', 'background.js', 'debug-log.js', 'keepalive.js']) vm.runInContext(await readFile(new URL(`../${file}`, import.meta.url), 'utf8'), context)
  context.importScripts = () => {}
  vm.runInContext(await readFile(new URL('../service-worker.js', import.meta.url), 'utf8'), context)

  // 1) 存在主会话页(10)时，预览期间(20)受保护，收到回执后自动关闭(20)并保留(10)
  await vm.runInContext('claimTradePreview()', context)
  assert.equal(tabs.has(20), true)
  await vm.runInContext("enforceSingleIdleSession('before_receipt')", context)
  assert.equal(tabs.has(20), true, '未完成交易前不得关闭预览页')

  const trusted = { id: 'extension', tab: { id: 20 }, frameId: 0, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' }
  const receipt = await new Promise(resolve => onMessage({ type: 'TRADE_RECEIPT', id: item.id, reference: 'P-185831' }, trusted, resolve))
  assert.equal(receipt.ok, true)
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(tabs.has(20), false, '收到回执后应关闭交易临时页')
  assert.equal(tabs.has(10), true, '原有主会话页应保留')
  assert.equal(Boolean(session.tradePreviewTabs), false)
  assert.ok(local.debugLogs.some(entry => entry.event === 'idle_tab_closed' && entry.reason === 'after_trade_receipt'))

  // 2) 若交易页本身是唯一的汇丰页，收到回执后应保留该页作为唯一主会话页
  tabs.delete(10)
  currentItem = { id: 'c'.repeat(32), draft: { symbol: 'SNDK', side: 'BUY', price: '85', quantity: 2, expiry: null } }
  await vm.runInContext('claimTradePreview()', context)
  const soleReceipt = await new Promise(resolve => onMessage({ type: 'TRADE_RECEIPT', id: currentItem.id, reference: 'P-185832' }, trusted, resolve))
  assert.equal(soleReceipt.ok, true)
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(tabs.has(20), true, '唯一汇丰页不得被关闭')
})

test('entry 为 watchlist 时直接打开汇丰自选页并接收该路径回执', async () => {
  const event = { addListener() {}, removeListener() {} }
  let onMessage
  const local = { keepaliveUntil: 0 }, session = { bankLoggedIn: true }
  const storage = data => ({
    get: async keys => Object.fromEntries(keys.filter(key => key in data).map(key => [key, data[key]])),
    set: async values => Object.assign(data, values),
    remove: async key => { delete data[key] },
  })
  const calls = [], tabs = new Map()
  const chrome = {
    storage: { local: storage(local), session: storage(session), onChanged: event },
    runtime: { id: 'extension', onInstalled: event, onStartup: event, onMessage: { addListener: fn => { onMessage = fn } } },
    alarms: { clear: async () => {}, create: async () => {}, onAlarm: event },
    notifications: { onClicked: event, create() {} }, action: { openPopup() {} },
    scripting: { executeScript: async () => {} },
    tabs: {
      onUpdated: event,
      create: async ({ url }) => { calls.push(['create', url]); const tab = { id: 30, url, status: 'complete' }; tabs.set(30, tab); return tab },
      get: async id => tabs.get(id),
      update: async (id, data) => { const tab = tabs.get(id); if (tab) Object.assign(tab, data); calls.push(['update', id, data]) },
      remove: async id => { tabs.delete(id) },
      sendMessage: async (_id, msg) => { calls.push(['message', msg]); return { ok: true } },
    },
  }
  const item = { id: 'd'.repeat(32), entry: 'watchlist', draft: { symbol: 'INTC', side: 'BUY', price: '57.79', quantity: 1, expiry: null } }
  const fetch = async url => ({ ok: true, json: async () => url.endsWith('/trade-preview-claim') ? item : {} })
  const context = vm.createContext({ chrome, fetch, URL, Date, setTimeout, clearTimeout, console })
  for (const file of ['logic.js', 'background.js', 'debug-log.js', 'keepalive.js']) vm.runInContext(await readFile(new URL(`../${file}`, import.meta.url), 'utf8'), context)
  context.importScripts = () => {}
  vm.runInContext(await readFile(new URL('../service-worker.js', import.meta.url), 'utf8'), context)
  await vm.runInContext('claimTradePreview()', context)
  assert.equal(calls.find(c => c[0] === 'create')[1], 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/watchlist/view')
  assert.equal(calls.find(c => c[0] === 'message')[1].draft.entry, 'watchlist')
  const trusted = { id: 'extension', tab: { id: 30 }, frameId: 0, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/watchlist/view' }
  const receipt = await new Promise(resolve => onMessage({ type: 'TRADE_RECEIPT', id: item.id, reference: 'P-900001' }, trusted, resolve))
  assert.equal(receipt.ok, true)
})

test('持仓页未找到买入股票时自动回退到汇丰自选页且只重试一次', async () => {
  const event = { addListener() {}, removeListener() {} }
  const local = { keepaliveUntil: 0 }, session = { bankLoggedIn: true }
  const storage = data => ({
    get: async keys => Object.fromEntries(keys.filter(key => key in data).map(key => [key, data[key]])),
    set: async values => Object.assign(data, values),
    remove: async key => { delete data[key] },
  })
  const calls = [], tabs = new Map()
  let attempt = 0
  const chrome = {
    storage: { local: storage(local), session: storage(session), onChanged: event },
    runtime: { id: 'extension', onInstalled: event, onStartup: event, onMessage: event },
    alarms: { clear: async () => {}, create: async () => {}, onAlarm: event },
    notifications: { onClicked: event, create() {} }, action: { openPopup() {} },
    scripting: { executeScript: async () => {} },
    tabs: {
      onUpdated: event,
      create: async ({ url }) => { calls.push(['create', url]); const tab = { id: 40, url, status: 'complete' }; tabs.set(40, tab); return tab },
      get: async id => tabs.get(id),
      update: async (id, data) => { const tab = tabs.get(id); if (tab) Object.assign(tab, data); calls.push(['update', id, data]) },
      remove: async id => { tabs.delete(id) },
      sendMessage: async (_id, msg) => {
        calls.push(['message', msg.draft.entry])
        attempt++
        if (attempt === 1) return { ok: false, notFoundInPortfolio: true, attemptedPreview: false, error: '银行持仓中未找到该股票' }
        return { ok: true }
      },
    },
  }
  const item = { id: 'e'.repeat(32), entry: 'portfolio', draft: { symbol: 'NVDA', side: 'BUY', price: '142.58', quantity: 1, expiry: null } }
  const fetch = async (url, options) => {
    calls.push(['fetch', url, options])
    return { ok: true, json: async () => url.endsWith('/trade-preview-claim') ? item : {} }
  }
  const context = vm.createContext({ chrome, fetch, URL, Date, setTimeout, clearTimeout, console })
  for (const file of ['logic.js', 'background.js', 'debug-log.js', 'keepalive.js']) vm.runInContext(await readFile(new URL(`../${file}`, import.meta.url), 'utf8'), context)
  context.importScripts = () => {}
  vm.runInContext(await readFile(new URL('../service-worker.js', import.meta.url), 'utf8'), context)
  await vm.runInContext('claimTradePreview()', context)
  assert.equal(calls.find(c => c[0] === 'create')[1], 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio')
  assert.ok(calls.some(c => c[0] === 'update' && c[2]?.url === 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/watchlist/view'))
  assert.deepEqual(calls.filter(c => c[0] === 'message').map(c => c[1]), ['portfolio', 'watchlist'])
  const resultPost = calls.filter(c => c[0] === 'fetch' && c[1].endsWith('/result')).at(-1)
  assert.equal(JSON.parse(resultPost[2].body).status, 'ready')
})
