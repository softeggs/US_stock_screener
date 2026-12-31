import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

function makeNode(tag, attrs = {}, children = []) {
  const listeners = new Map()
  const node = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: attrs.id || '',
    attrs: { ...attrs },
    className: attrs.className || '',
    classList: {
      _items: (attrs.className || '').split(/\s+/).filter(Boolean),
      contains(c) { return this._items.includes(c) },
      [Symbol.iterator]() { return this._items[Symbol.iterator]() },
    },
    style: {},
    innerText: attrs.text || '',
    textContent: attrs.text || '',
    value: attrs.value || '',
    disabled: Boolean(attrs.disabled),
    isConnected: true,
    parentElement: null,
    children: [],
    get firstChild() { return this.children[0] || null },
    getAttribute(key) { return Object.hasOwn(this.attrs, key) ? this.attrs[key] : null },
    setAttribute(key, value) {
      this.attrs[key] = String(value)
      if (key === 'id') this.id = String(value)
    },
    appendChild(child) {
      if (child && typeof child === 'object') {
        child.parentElement = this
        this.children.push(child)
      }
      return child
    },
    replaceChildren(...next) {
      this.children = []
      for (const child of next) this.appendChild(child)
    },
    remove() {
      if (this.parentElement) {
        this.parentElement.children = this.parentElement.children.filter(c => c !== this)
        this.parentElement = null
      }
    },
    closest(selector) {
      const parts = selector.split(',').map(s => s.trim())
      let cur = this
      while (cur && cur.nodeType === 1) {
        for (const p of parts) {
          if (p.startsWith('#') && cur.id === p.slice(1)) return cur
          if (p === cur.tagName.toLowerCase()) return cur
          if (p === '[role="button"]' && cur.getAttribute('role') === 'button') return cur
          if (p === '[role="tab"]' && cur.getAttribute('role') === 'tab') return cur
          if (p === '[role="rowheader"]' && cur.getAttribute('role') === 'rowheader') return cur
          if (p === 'a[href]' && cur.tagName === 'A' && cur.getAttribute('href') != null) return cur
          if (p === 'input[type="button"]' && cur.tagName === 'INPUT' && cur.getAttribute('type') === 'button') return cur
          if (p === 'input[type="submit"]' && cur.tagName === 'INPUT' && cur.getAttribute('type') === 'submit') return cur
          if (p === '[contenteditable="true"]' && cur.getAttribute('contenteditable') === 'true') return cur
        }
        cur = cur.parentElement
      }
      return null
    },
    querySelector(selector) {
      if (selector === '[data-locale-key]') {
        for (const child of this.children) {
          if (child.nodeType === 1 && child.getAttribute?.('data-locale-key')) return child
          const deep = child.querySelector?.(selector)
          if (deep) return deep
        }
        return null
      }
      const m = selector.match(/^\[data-locale-key="([^"]+)"\]$/)
      if (m) {
        for (const child of this.children) {
          if (child.nodeType === 1 && child.getAttribute?.('data-locale-key') === m[1]) return child
          const deep = child.querySelector?.(selector)
          if (deep) return deep
        }
      }
      return null
    },
    getClientRects() { return attrs.hidden ? [] : [{ left: 10, top: 20, width: 100, height: 32 }] },
    getBoundingClientRect() { return attrs.hidden ? { left: 0, top: 0, width: 0, height: 0 } : { left: 10, top: 20, width: 100, height: 32 } },
    scrollIntoView() {},
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, [])
      listeners.get(type).push(fn)
    },
    dispatchEvent(evt) {
      for (const fn of listeners.get(evt.type) || []) fn(evt)
      return true
    },
    click() {
      this.dispatchEvent({ type: 'click', target: this })
    },
  }
  for (const child of children) node.appendChild(child)
  return node
}

test('dom-helper 支持归位、脱敏、稳定选择器识别与事件链点击', async () => {
  const span = makeNode('span', { 'data-locale-key': 'COMMON_QUICK_TRADE', text: '快速買賣' })
  const button = makeNode('button', { id: ':r12:', className: 'action-btn active hover-fx' }, [span])
  const input = makeNode('input', { id: 'quickTradeprice', type: 'text', name: 'price' })
  const container = makeNode('div', { id: 'stb-quick-trade-container' }, [button, input])
  const doc = {
    body: container,
    documentElement: container,
    querySelectorAll: selector => selector === '[data-locale-key="COMMON_QUICK_TRADE"]' ? [span] : selector === '#quickTradeprice' ? [input] : [],
  }
  const context = vm.createContext({
    document: doc,
    location: { hostname: 'investments4.personal-banking.hsbc.com.hk', pathname: '/stb/zh-hk/watchlist/view' },
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    PointerEvent: class { constructor(type, opts) { this.type = type; Object.assign(this, opts) } },
    MouseEvent: class { constructor(type, opts) { this.type = type; Object.assign(this, opts) } },
    Date,
  })
  vm.runInContext(await readFile(new URL('../dom-helper.js', import.meta.url), 'utf8'), context)
  const h = context.HsbcDomHelper

  assert.equal(h.isLikelyStableId(':r12:'), false)
  assert.equal(h.isLikelyStableId('stb-quick-trade-container'), true)
  assert.equal(h.sanitizeText('戶口 412-088155-833 编号 123456789'), '戶口 [ACCT] 编号 [NUM]')
  assert.equal(h.resolveClickable(span), button)
  assert.equal(h.resolveClickable(input), input)

  const desc = h.describeElement(span, { doc, loc: context.location })
  assert.equal(desc.tag, 'button')
  assert.equal(desc.stableId, '')
  assert.equal(desc.localeKey, 'COMMON_QUICK_TRADE')
  assert.equal(desc.recommendedSelector, '[data-locale-key="COMMON_QUICK_TRADE"]')
  assert.equal(desc.matchCount, 1)
  assert.equal(desc.containerId, 'stb-quick-trade-container')

  const inputDesc = h.describeElement(input, { doc, loc: context.location })
  assert.equal(inputDesc.recommendedSelector, '#quickTradeprice')

  const events = []
  const clickTarget = makeNode('button', { text: 'ok' })
  for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
    clickTarget.addEventListener(type, () => events.push(type))
  }
  h.triggerClick(clickTarget)
  assert.deepEqual(events, ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
})

test('dom-picker 在捕获阶段零误触拦截点击并上报脱敏 JSON，关闭时清理监听', async () => {
  const winListeners = new Map()
  const sentMessages = []
  const copied = []
  let originalClicks = 0
  const body = makeNode('body')
  const targetBtn = makeNode('button', { id: 'buy-btn', text: '買入' })
  targetBtn.addEventListener('click', () => { originalClicks++ })
  body.appendChild(targetBtn)
  const doc = {
    body,
    documentElement: body,
    createElement: tag => makeNode(tag),
    createTextNode: text => ({ nodeType: 3, textContent: text }),
    querySelectorAll: selector => selector === '#buy-btn' ? [targetBtn] : [],
  }
  const win = {
    addEventListener(type, fn, capture) {
      const key = `${type}:${Boolean(capture)}`
      if (!winListeners.has(key)) winListeners.set(key, [])
      winListeners.get(key).push(fn)
    },
    removeEventListener(type, fn, capture) {
      const key = `${type}:${Boolean(capture)}`
      if (winListeners.has(key)) {
        winListeners.set(key, winListeners.get(key).filter(item => item !== fn))
      }
    },
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
  }
  const context = vm.createContext({
    window: win,
    document: doc,
    location: { hostname: 'investments4.personal-banking.hsbc.com.hk', pathname: '/stb/zh-hk/watchlist/view' },
    navigator: { clipboard: { writeText: async text => { copied.push(text) } } },
    chrome: { runtime: { sendMessage: async msg => { sentMessages.push(msg); return { ok: true } } } },
    getComputedStyle: win.getComputedStyle,
    Date,
    console,
  })
  vm.runInContext(await readFile(new URL('../dom-helper.js', import.meta.url), 'utf8'), context)
  vm.runInContext(await readFile(new URL('../dom-picker.js', import.meta.url), 'utf8'), context)

  assert.equal(body.children.some(c => c.id === '__hsbc_dom_picker_panel__'), true)

  let prevented = false
  let stopped = false
  const evt = {
    type: 'mousedown',
    target: targetBtn,
    preventDefault() { prevented = true },
    stopImmediatePropagation() { stopped = true },
  }
  for (const fn of winListeners.get('mousedown:true') || []) fn(evt)
  assert.equal(prevented, true)
  assert.equal(stopped, true)
  assert.equal(originalClicks, 0)
  assert.equal(sentMessages.length, 1)
  assert.equal(sentMessages[0].type, 'DOM_PICKER_CAPTURED')
  assert.equal(sentMessages[0].payload.items[0].recommendedSelector, '#buy-btn')
  await Promise.resolve()
  assert.equal(copied.length, 1)

  // 关闭时移除面板和所有捕获阶段监听。
  win.__HSBC_DOM_PICKER_CLEANUP__()
  assert.equal(body.children.some(c => c.id === '__hsbc_dom_picker_panel__'), false)
  assert.equal((winListeners.get('mousedown:true') || []).length, 0)
})

test('service-worker 的 START_DOM_PICKER 与 DOM_PICKER_CAPTURED 正确校验协议并持久化', async () => {
  const event = { addListener() {}, removeListener() {} }
  let onMessage
  const local = { keepaliveUntil: 0 }, session = {}
  const storage = data => ({
    get: async keys => Object.fromEntries(keys.filter(k => k in data).map(k => [k, data[k]])),
    set: async values => Object.assign(data, values),
    remove: async key => { delete data[key] },
  })
  const injected = []
  const fetchCalls = []
  let activeTab = { id: 7, url: 'chrome://extensions/' }
  const chrome = {
    storage: { local: storage(local), session: storage(session), onChanged: event },
    runtime: { id: 'extension', onInstalled: event, onStartup: event, onMessage: { addListener: fn => { onMessage = fn } } },
    alarms: { clear: async () => {}, create: async () => {}, onAlarm: event },
    notifications: { onClicked: event, create() {} }, action: { openPopup() {} },
    scripting: { executeScript: async opts => { injected.push(opts) } },
    tabs: { onUpdated: event, query: async () => [activeTab] },
  }
  const context = vm.createContext({
    chrome,
    fetch: async (url, options) => { fetchCalls.push({ url, method: options?.method || 'GET', body: options?.body }); return { ok: true, json: async () => ({}) } },
    URL, Date, setTimeout, clearTimeout, console,
  })
  for (const file of ['logic.js', 'background.js', 'debug-log.js', 'keepalive.js']) {
    vm.runInContext(await readFile(new URL(`../${file}`, import.meta.url), 'utf8'), context)
  }
  context.importScripts = () => {}
  vm.runInContext(await readFile(new URL('../service-worker.js', import.meta.url), 'utf8'), context)

  const send = (msg, sender) => new Promise(resolve => onMessage(msg, sender, resolve))
  const popupSender = { id: 'extension' }

  const badProto = await send({ type: 'START_DOM_PICKER' }, popupSender)
  assert.equal(badProto.ok, false)
  assert.match(badProto.error, /http\/https/)

  activeTab = { id: 8, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/watchlist/view' }
  const okStart = await send({ type: 'START_DOM_PICKER' }, popupSender)
  assert.equal(okStart.ok, true)
  assert.deepEqual(JSON.parse(JSON.stringify(injected[0])), { target: { tabId: 8 }, files: ['dom-helper.js', 'dom-picker.js'] })

  const saved = await send(
    { type: 'DOM_PICKER_CAPTURED', payload: { host: 'investments4.personal-banking.hsbc.com.hk', path: '/stb/zh-hk/watchlist/view', items: [{ recommendedSelector: '#buy-btn' }] } },
    { id: 'extension', tab: { id: 8 } }
  )
  assert.equal(saved.ok, true)
  assert.equal(local.domPickerResult.items.length, 1)
  const postCall = fetchCalls.find(c => c.url === 'http://127.0.0.1:8000/api/hsbc/dom-picker' && c.method === 'POST')
  assert.ok(postCall, '应同步 POST 至本机后端供 MCP 读取')
  assert.equal(JSON.parse(postCall.body).items[0].recommendedSelector, '#buy-btn')

  const cleared = await send({ type: 'CLEAR_DOM_PICKER' }, popupSender)
  assert.equal(cleared.ok, true)
  assert.equal(local.domPickerResult, undefined)
  assert.ok(fetchCalls.some(c => c.url === 'http://127.0.0.1:8000/api/hsbc/dom-picker' && c.method === 'DELETE'), '应同步 DELETE 清空后端快照')
})
