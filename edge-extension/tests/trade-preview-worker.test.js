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
