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

async function watchlistFixture({ symbol = 'INTC', side = 'BUY', rowSymbolText = 'INTC\nINTEL CORPORATION', missingRow = false, initialSelectedSide = 'BUY', noAriaControls = false, withLocaleSpan = true, pathname = '/stb/zh-hk/watchlist/view' } = {}) {
  let listener, clicks = 0, quickClicks = 0, buyToggleClicks = 0, sellToggleClicks = 0
  let currentSide = initialSelectedSide
  const visible = () => [1]
  class Input {
    constructor(value) { this.value = value }
    get value() { return this.current }
    set value(value) { this.current = value }
    dispatchEvent() {}
  }
  const price = new Input('57.790'), quantity = new Input('1'), expiry = new Input('2026年12月24日')
  const market = { innerText: '美國', getClientRects: visible, getAttribute: () => 'true' }
  const localeSpan = { getAttribute: key => key === 'data-locale-key' ? 'COMMON_QUICK_TRADE' : null, innerText: '快速買賣', getClientRects: visible, closest: () => quickAction }
  const quickAction = {
    innerText: '快速買賣',
    getClientRects: visible,
    click() { quickClicks++ },
  }
  const expandedContainer = {
    querySelectorAll: selector => {
      if (selector === '[data-locale-key="COMMON_QUICK_TRADE"]') return withLocaleSpan ? [localeSpan] : []
      return [quickAction]
    },
  }
  const rowNode = { nextElementSibling: expandedContainer }
  const header = {
    innerText: rowSymbolText,
    getClientRects: visible,
    querySelector: () => null,
    getAttribute: key => key === 'aria-controls' ? (noAriaControls ? null : 'wl-row1') : 'true',
    closest: selector => selector === '[role="row"]' ? rowNode : null,
  }
  const buyToggle = {
    getAttribute: key => key === 'aria-selected' ? String(currentSide === 'BUY') : null,
    click() { buyToggleClicks++; currentSide = 'BUY' },
  }
  const sellToggle = {
    getAttribute: key => key === 'aria-selected' ? String(currentSide === 'SELL') : null,
    click() { sellToggleClicks++; currentSide = 'SELL' },
  }
  const type = { innerText: '限價盤' }
  const preview = { innerText: '預覽指示', disabled: false, getClientRects: () => clicks ? [] : [1], click() { clicks++ } }
  const dialog = {
    get innerText() { return clicks ? `交易\n${side === 'BUY' ? '買入' : '沽出'}\n股票編號\n${symbol}\n市場\n美國\n指示類別\n限價盤\n價格 (美元)\n57.790\n訂購數量\n1 股\n有效期至\n2026年12月24日` : `${symbol} (US) INTEL CORPORATION` },
    getClientRects: visible,
    querySelector: selector => ({
      '#quickTradeprice': price,
      '#quickTradequantity': quantity,
      '#quickTradeexpiryDate': expiry,
      '#stb_quick_trade_buy_toggle_button': buyToggle,
      '#stb_quick_trade_sell_toggle_button': sellToggle,
      '#orderType': type,
    })[selector],
    querySelectorAll: () => [preview],
  }
  const document = {
    body: { innerText: `${symbol} 預覽 確認` },
    documentElement: {},
    querySelector: selector => selector === '#stb-quick-trade-container' ? (quickClicks ? dialog : null) : null,
    querySelectorAll: selector => selector === '[role="tab"]' ? [market] : (missingRow ? [] : [header]),
    getElementById: id => id === 'wl-row1' ? expandedContainer : (id === 'stb-quick-trade-container' && quickClicks ? dialog : null),
  }
  const chrome = {
    runtime: {
      onMessage: { addListener: fn => { listener = fn } },
      sendMessage: async () => ({ ok: true }),
    },
  }
  const context = {
    location: { pathname },
    document,
    chrome,
    HTMLInputElement: Input,
    Event: class {},
    MutationObserver: class { observe() {} disconnect() {} },
    setTimeout: fn => { fn(); return 1 },
  }
  vm.runInNewContext(await readFile(new URL('../trade-preview.js', import.meta.url), 'utf8'), context)
  const run = (entry = 'watchlist') => new Promise(resolve => listener({
    type: 'PREPARE_TRADE_PREVIEW',
    draft: { symbol, side, price: '57.79', quantity: 1, expiry: null, auto_confirm: false, entry, requestId: 'd'.repeat(32) },
  }, {}, resolve))
  return { run, counts: () => ({ clicks, quickClicks, buyToggleClicks, sellToggleClicks }) }
}

test('自选页通过 COMMON_QUICK_TRADE 打开快速买卖并预览买入', async () => {
  const f = await watchlistFixture({ noAriaControls: true })
  const result = await f.run('watchlist')
  assert.equal(result.ok, true)
  assert.deepEqual(f.counts(), { clicks: 1, quickClicks: 1, buyToggleClicks: 0, sellToggleClicks: 0 })
})

test('自选页方向不一致时主动切换至目标方向', async () => {
  const f = await watchlistFixture({ side: 'BUY', initialSelectedSide: 'SELL' })
  const result = await f.run('watchlist')
  assert.equal(result.ok, true)
  assert.deepEqual(f.counts(), { clicks: 1, quickClicks: 1, buyToggleClicks: 1, sellToggleClicks: 0 })
})

test('自选页未找到股票时提示先加入汇丰自选，持仓页未找到时透传回退标记', async () => {
  const wl = await watchlistFixture({ missingRow: true })
  const wlRes = await wl.run('watchlist')
  assert.equal(wlRes.ok, false)
  assert.match(wlRes.error, /汇丰「自選」/)
  assert.equal(wlRes.notFoundInPortfolio, false)

  const pf = await watchlistFixture({ missingRow: true, pathname: '/stb/zh-hk/portfolio' })
  const pfRes = await pf.run('portfolio')
  assert.equal(pfRes.ok, false)
  assert.equal(pfRes.notFoundInPortfolio, true)
})
