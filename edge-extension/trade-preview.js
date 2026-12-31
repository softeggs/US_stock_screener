(() => {
  let attemptedPreview = false
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
  const helper = () => globalThis.HsbcDomHelper
  const visible = element => {
    const domHelper = helper()
    return domHelper?.isVisible ? domHelper.isVisible(element) : Boolean(element && element.getClientRects?.().length > 0)
  }
  const clickEl = element => {
    const domHelper = helper()
    if (domHelper?.triggerClick) domHelper.triggerClick(element)
    else element?.click?.()
  }
  async function until(read, message, attempts = 50) {
    for (let i = 0; i < attempts; i++) {
      const value = read()
      if (value) return value
      await wait(200)
    }
    throw new Error(message)
  }
  function setInput(input, value) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set
    if (!setter) throw new Error('无法填写银行表单')
    setter.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
    input.dispatchEvent(new Event('change', { bubbles: true }))
    input.dispatchEvent(new Event('blur', { bubbles: true }))
  }
  function dateValue(input) {
    const match = input.value.match(/^(\d{4})年(\d{1,2})月(\d{1,2})日$/)
    return match ? `${match[1]}-${match[2].padStart(2, '0')}-${match[3].padStart(2, '0')}` : ''
  }
  function watchReceipt(draft) {
    let reported = false
    let scheduled = false
    const inspect = async () => {
      scheduled = false
      if (reported) return
      const dialog = document.querySelector('#stb-quick-trade-container')
      if (!visible(dialog)) return
      const text = dialog.innerText || ''
      const reference = text.match(/交易(?:號碼|编号|編號)\s*[:：]\s*([A-Z]-[A-Z0-9]+)/i)?.[1]
      const symbolLine = text.match(/股票(?:編號|编号)\s+([^\s]+)/)?.[1]
      const side = text.match(/交易\s+(買入|买入|沽出|卖出)/)?.[1]
      if (!/已收到您的指示/.test(text) || !reference || symbolLine !== draft.symbol ||
          !(draft.side === 'BUY' ? /^(買入|买入)$/.test(side || '') : /^(沽出|卖出)$/.test(side || ''))) return
      reported = true
      try {
        const result = await chrome.runtime.sendMessage({ type: 'TRADE_RECEIPT', id: draft.requestId, reference })
        if (!result?.ok) throw new Error('回执上报失败')
        observer.disconnect()
      } catch {
        reported = false
        setTimeout(inspect, 2000)
      }
    }
    const observer = new MutationObserver(() => {
      if (!scheduled && !reported) { scheduled = true; setTimeout(inspect, 200) }
    })
    observer.observe(document.documentElement, { subtree: true, childList: true, characterData: true })
    void inspect()
  }
  async function prepare(draft) {
    if (!draft || !/^[A-Z0-9.^=-]{1,15}$/.test(draft.symbol) || !['BUY', 'SELL'].includes(draft.side) ||
        !/^\d+(\.\d{1,3})?$/.test(String(draft.price)) || Number(draft.price) <= 0 ||
        !Number.isSafeInteger(draft.quantity) || draft.quantity < 1 || (draft.expiry && !/^\d{4}-\d{2}-\d{2}$/.test(draft.expiry))) throw new Error('预览参数无效')
    const isWatchlist = draft.entry === 'watchlist' || (typeof location !== 'undefined' && /\/watchlist(?:\/|$)/i.test(location.pathname || ''))
    const market = await until(() => [...document.querySelectorAll('[role="tab"]')].find(e => visible(e) && /^(美國|美国)$/.test(e.innerText.trim())), '未找到美国市场')
    if (market.getAttribute('aria-selected') !== 'true') clickEl(market)
    const matchSymbolRow = e => {
      if (!visible(e)) return false
      const pText = e.querySelector?.('p')?.innerText?.trim()
      if (pText === draft.symbol) return true
      const firstToken = (e.innerText || '').trim().split(/\s+/)[0]?.toUpperCase()
      return firstToken === draft.symbol
    }
    let header
    try {
      header = await until(() => [...document.querySelectorAll('[role="rowheader"]')].find(matchSymbolRow),
        isWatchlist ? '银行自选列表中未找到该股票，请先在汇丰「自選」中添加该美股' : '银行持仓中未找到该股票')
    } catch (error) {
      if (!isWatchlist && error instanceof Error) error.notFoundInPortfolio = true
      throw error
    }
    if (header.getAttribute('aria-expanded') !== 'true') clickEl(header)
    const expandedId = header.getAttribute('aria-controls')
    const getExpandedContainer = () => {
      if (expandedId) return document.getElementById(expandedId)
      if (!isWatchlist) return null
      const row = header.closest?.('[role="row"]')
      return row?.nextElementSibling || row || null
    }
    if (!expandedId && !isWatchlist) throw new Error('无法定位股票操作区域')
    const findAction = () => {
      const container = getExpandedContainer()
      if (!container) return null
      if (isWatchlist) {
        // 自选页展开后优先点击带 data-locale-key="COMMON_QUICK_TRADE" 的「快速買賣」入口。
        const localeNodes = [...(container.querySelectorAll?.('[data-locale-key="COMMON_QUICK_TRADE"]') || [])]
        for (const node of localeNodes) {
          const trigger = node.closest?.('button, a, [role="button"]') || node
          if (visible(trigger)) return trigger
        }
        const quickBtn = [...(container.querySelectorAll?.('button, a, [role="button"]') || [])]
          .find(e => visible(e) && /^(快速買賣|快速买卖)$/.test((e.innerText || '').trim()))
        if (quickBtn) return quickBtn
      }
      return [...(container.querySelectorAll?.('button') || [])]
        .find(e => visible(e) && (e.innerText || '').trim() === (draft.side === 'BUY' ? '買入' : '沽出')) || null
    }
    const action = await until(findAction, isWatchlist ? '未找到自选快速买卖入口' : '未找到对应买卖入口')
    clickEl(action)
    const dialog = await until(() => { const d = document.getElementById('stb-quick-trade-container'); return visible(d) && d.querySelector('#quickTradeprice') ? d : null }, '银行快速买卖页面未加载')
    if (!new RegExp(`(?:^|\\s)${draft.symbol.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\(US\\)`).test(dialog.innerText)) throw new Error('银行股票代码不一致')
    const sideToggleSelector = draft.side === 'BUY' ? '#stb_quick_trade_buy_toggle_button' : '#stb_quick_trade_sell_toggle_button'
    let selected = dialog.querySelector(sideToggleSelector)
    if (isWatchlist && selected && selected.getAttribute('aria-selected') !== 'true') {
      // 自选页点「快速買賣」可能记住上次方向，需主动切换并确认 aria-selected。
      selected.click ? clickEl(selected) : undefined
      selected = await until(() => {
        const toggle = dialog.querySelector(sideToggleSelector)
        return toggle && toggle.getAttribute('aria-selected') === 'true' ? toggle : null
      }, '银行买卖方向切换失败', 20)
    }
    if (!selected || selected.getAttribute('aria-selected') !== 'true') throw new Error('银行买卖方向不一致')
    if (!/限價盤|限价盘/.test(dialog.querySelector('#orderType')?.innerText || '')) throw new Error('银行订单类型不是限价盘')
    let price = dialog.querySelector('#quickTradeprice'), quantity = dialog.querySelector('#quickTradequantity'), expiry = dialog.querySelector('#quickTradeexpiryDate')
    if (!price || !quantity || !expiry) throw new Error('银行表单字段缺失')
    // 汇丰异步初始化可能在弹窗出现后覆盖输入；等初始信息稳定后填写，并在重绘后重新读取。
    let previous = ''
    let stable = 0
    for (let i = 0; i < 20 && stable < 3; i++) {
      const snapshot = `${dialog.querySelector('#quickTradeprice')?.value}|${dialog.querySelector('#quickTradeexpiryDate')?.value}`
      stable = snapshot === previous && dateValue(dialog.querySelector('#quickTradeexpiryDate') || { value: '' }) ? stable + 1 : 0
      previous = snapshot
      await wait(500)
    }
    if (stable < 3) throw new Error('银行表单尚未加载完成，请重试')
    let matched = false
    for (let i = 0; i < 3 && !matched; i++) {
      price = dialog.querySelector('#quickTradeprice'); quantity = dialog.querySelector('#quickTradequantity')
      if (!price || !quantity) throw new Error('银行价格或数量字段消失')
      setInput(price, String(draft.price)); setInput(quantity, String(draft.quantity))
      await wait(1000)
      price = dialog.querySelector('#quickTradeprice'); quantity = dialog.querySelector('#quickTradequantity')
      matched = !!price && !!quantity && Number(price.value.replace(/,/g, '')) === Number(draft.price) && Number(quantity.value.replace(/,/g, '')) === draft.quantity
    }
    if (!matched) throw new Error('银行价格或数量未保持，请检查银行页面后重试')
    expiry = dialog.querySelector('#quickTradeexpiryDate')
    if (!expiry) throw new Error('银行有效期字段消失')
    if (draft.expiry) {
      for (let i = 0; i < 366 && dateValue(expiry) < draft.expiry; i++) {
        const next = dialog.querySelector('[aria-label="後一天"]')
        if (!next || next.getAttribute('aria-disabled') === 'true') throw new Error('银行不允许选择该有效期')
        const before = dateValue(expiry)
        next.click()
        await until(() => { expiry = dialog.querySelector('#quickTradeexpiryDate'); return expiry && dateValue(expiry) !== before }, '有效期未更新', 10)
      }
      if (dateValue(expiry) !== draft.expiry) throw new Error('银行有效期与请求不一致')
    }
    price = dialog.querySelector('#quickTradeprice'); quantity = dialog.querySelector('#quickTradequantity'); expiry = dialog.querySelector('#quickTradeexpiryDate')
    if (!expiry || !dateValue(expiry)) throw new Error('银行有效期无法识别')
    if (!price || Number(price.value.replace(/,/g, '')) !== Number(draft.price)) throw new Error('银行价格与请求不一致')
    if (!quantity || Number(quantity.value.replace(/,/g, '')) !== draft.quantity) throw new Error('银行数量与请求不一致')
    if (dialog.querySelector(draft.side === 'BUY' ? '#stb_quick_trade_buy_toggle_button' : '#stb_quick_trade_sell_toggle_button')?.getAttribute('aria-selected') !== 'true') throw new Error('银行买卖方向与请求不一致')
    if (!/限價盤|限价盘/.test(dialog.querySelector('#orderType')?.innerText || '')) throw new Error('银行订单类型不是限价盘')
    const preview = [...dialog.querySelectorAll('button')].filter(e => visible(e) && e.innerText.trim() === '預覽指示')
    if (preview.length !== 1 || preview[0].disabled) throw new Error('银行预览按钮不可用')
    const active = await chrome.runtime.sendMessage({ type: 'CHECK_TRADE_PREVIEW_REQUEST', id: draft.requestId })
    if (!active?.ok) throw new Error('预览请求已过期或失效')
    const expectedExpiry = dateValue(expiry)
    attemptedPreview = true
    preview[0].click()
    await until(() => {
      const text = document.body?.innerText || ''
      return (!visible(dialog) || !visible(preview[0])) && /預覽|确认|確認/.test(text) && text.includes(draft.symbol)
    }, '无法确认银行已进入预览，请手动检查页面')
    if (draft.auto_confirm === true) {
      // 预览页是银行实际提交依据，必须逐项核对；缺失或歧义时停止自动提交。
      const review = document.querySelector('#stb-quick-trade-container')
      const verify = () => {
        if (!visible(review)) throw new Error('无法识别银行核对页面，请手动检查')
        const text = review.innerText || ''
        const field = pattern => text.match(pattern)?.[1]?.trim()
        const direction = field(/(?:^|\n)交易\s*\n\s*(買入|买入|沽出|卖出)(?:\s|$)/)
        const symbol = field(/股票(?:編號|编号)\s*\n\s*([^\s]+)/)
        const type = field(/指示類別\s*\n\s*([^\n]+)/)
        const market = field(/市場\s*\n\s*([^\n]+)/)
        const amount = field(/價格\s*[（(]美元[）)]\s*\n\s*([\d,.]+)/)
        const shares = field(/訂購數量\s*\n\s*([\d,]+)\s*股/)
        const date = field(/有效期至\s*\n\s*(\d{4}年\d{1,2}月\d{1,2}日)/)
        if (symbol !== draft.symbol || direction !== (draft.side === 'BUY' ? '買入' : '沽出') || type !== '限價盤' || market !== '美國' ||
            !amount || Number(amount.replace(/,/g, '')) !== Number(draft.price) || !shares || Number(shares.replace(/,/g, '')) !== draft.quantity ||
            !date || dateValue({ value: date }) !== expectedExpiry) throw new Error('银行核对页面信息不完整或与请求不一致，请手动检查')
        const buttons = [...review.querySelectorAll('button')].filter(button => visible(button) && /^(確認|确认)$/.test(button.innerText.trim()) && !button.disabled)
        if (buttons.length !== 1) throw new Error('银行最终确认按钮无法唯一识别，请手动检查')
        return buttons[0]
      }
      verify()
      const authorized = await chrome.runtime.sendMessage({ type: 'AUTHORIZE_TRADE_CONFIRM', id: draft.requestId })
      if (!authorized?.ok) throw new Error(`${authorized?.error || '自动确认请求未获授权'}，请手动检查银行页面`)
      const button = verify()
      watchReceipt(draft)
      button.click()
      return { ok: true, readyReported: true }
    }
    watchReceipt(draft)
    return { ok: true }
  }
  chrome.runtime.onMessage.addListener((message, _sender, respond) => {
    if (message?.type !== 'PREPARE_TRADE_PREVIEW') return false
    prepare(message.draft).then(respond).catch(error => respond({
      ok: false,
      attemptedPreview,
      notFoundInPortfolio: Boolean(error?.notFoundInPortfolio),
      error: String(error?.message || error),
    }))
    return true
  })
})()
