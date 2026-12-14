import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

async function fixture({ active = true, wrongType = false, wrongSymbol = false, resetOnce = false, autoConfirm = false, wrongReview = false } = {}) {
  let listener, observerCallback, clicks = 0, finalClicks = 0
  const messages = []
  const visible = () => [1]
  class Input {
    constructor(value) { this.value = value }
    get value() { return this.current }
    set value(value) { this.current = value }
    dispatchEvent() {}
  }
  const price = new Input('10'), quantity = new Input('1'), expiry = new Input('2026年12月14日')
  const market = { innerText: '美國', getClientRects: visible, getAttribute: () => 'true' }
  const header = { getClientRects: visible, querySelector: () => ({ innerText: 'AAPL' }), getAttribute: key => key === 'aria-controls' ? 'row1' : 'true' }
  const action = { innerText: '買入', getClientRects: visible, click() {} }
  const selected = { getAttribute: () => 'true' }
  const type = { innerText: wrongType ? '市價盤' : '限價盤' }
  const preview = { innerText: '預覽指示', disabled: false, getClientRects: () => clicks ? [] : [1], click() { clicks++ } }
  const submit = { innerText: '確認', getClientRects: visible, click() { finalClicks++ } }
  const dialog = {
    get innerText() { return this.text || (clicks ? `交易\n買入\n股票編號\n${wrongReview ? 'MSFT' : 'AAPL'}\n市場\n美國\n指示類別\n限價盤\n價格 (美元)\n10.250\n訂購數量\n1 股\n有效期至\n2026年12月14日` : wrongSymbol ? '其他 (US)' : 'AAPL (US)') }, set innerText(value) { this.text = value }, getClientRects: visible,
    querySelector: selector => ({ '#quickTradeprice': price, '#quickTradequantity': quantity, '#quickTradeexpiryDate': expiry,
      '#stb_quick_trade_buy_toggle_button': selected, '#orderType': type })[selector],
    querySelectorAll: () => [preview, submit],
  }
  const document = {
    body: { innerText: 'AAPL 預覽 確認' }, documentElement: {},
    querySelector: selector => selector === '#stb-quick-trade-container' ? dialog : null,
    querySelectorAll: selector => selector === '[role="tab"]' ? [market] : [header],
    getElementById: id => id === 'row1' ? { querySelectorAll: () => [action] } : id === 'stb-quick-trade-container' ? dialog : null,
  }
  const chrome = { runtime: { onMessage: { addListener: fn => { listener = fn } }, sendMessage: async message => { messages.push(message.type); return { ok: active } } } }
  const context = { document, chrome, HTMLInputElement: Input, Event: class {}, MutationObserver: class { constructor(callback) { observerCallback = callback } observe() {} disconnect() {} }, setTimeout: (fn, delay) => { if (resetOnce && delay === 1000) { price.value = '10'; resetOnce = false } fn(); return 1 } }
  vm.runInNewContext(await readFile(new URL('../trade-preview.js', import.meta.url), 'utf8'), context)
  const run = () => new Promise(resolve => listener({ type: 'PREPARE_TRADE_PREVIEW', draft: { symbol: 'AAPL', side: 'BUY', price: '10.25', quantity: 1, expiry: null, auto_confirm: autoConfirm, requestId: 'a'.repeat(32) } }, {}, resolve))
  return { run, counts: () => ({ clicks, finalClicks }), messages, receipt: async text => { dialog.innerText = text; observerCallback(); await Promise.resolve(); await Promise.resolve() } }
}

test('信息一致时只点击预览，不点击最终确认', async () => {
  const f = await fixture()
  assert.equal((await f.run()).ok, true)
  assert.deepEqual(f.counts(), { clicks: 1, finalClicks: 0 })
})

test('过期请求、错误订单类型或股票代码不点击预览', async () => {
  for (const config of [{ active: false }, { wrongType: true }, { wrongSymbol: true }]) {
    const f = await fixture(config)
    assert.equal((await f.run()).ok, false)
    assert.deepEqual(f.counts(), { clicks: 0, finalClicks: 0 })
  }
})

test('银行异步覆盖价格后重新填写并核对', async () => {
  const f = await fixture({ resetOnce: true })
  assert.equal((await f.run()).ok, true)
  assert.deepEqual(f.counts(), { clicks: 1, finalClicks: 0 })
})

test('仅在明确授权且银行核对信息一致时自动确认一次', async () => {
  const f = await fixture({ autoConfirm: true })
  assert.equal((await f.run()).ok, true)
  assert.deepEqual(f.counts(), { clicks: 1, finalClicks: 1 })
  assert.equal(f.messages.filter(value => value === 'AUTHORIZE_TRADE_CONFIRM').length, 1)
})

test('银行核对信息不一致时不自动确认', async () => {
  const f = await fixture({ autoConfirm: true, wrongReview: true })
  assert.equal((await f.run()).ok, false)
  assert.deepEqual(f.counts(), { clicks: 1, finalClicks: 0 })
})

test('仅匹配该股票和方向的银行收单回执，预览本身不报告提交', async () => {
  const f = await fixture()
  assert.equal((await f.run()).ok, true)
  assert.equal(f.messages.includes('TRADE_RECEIPT'), false)
  await f.receipt('已收到您的指示。交易號碼： P-123456\n交易\n沽出\n股票編號\nAAPL')
  assert.equal(f.messages.includes('TRADE_RECEIPT'), false)
  await f.receipt('已收到您的指示。交易號碼： P-123456\n交易\n買入\n股票編號\nAAPL')
  assert.equal(f.messages.filter(value => value === 'TRADE_RECEIPT').length, 1)
})
