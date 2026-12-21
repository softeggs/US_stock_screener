(() => {
  const TABLE_KEYWORDS = ['未變現賺/蝕', '未变现赚/蚀', '股票編號', '股票编号', '平均買入價']

  function send(type, payload = {}) {
    return chrome.runtime.sendMessage({ type, payload })
  }

  function findHoldingsTable() {
    const tables = Array.from(document.querySelectorAll('table, [role="table"]'))
    return tables.find(t => {
      const txt = t.innerText || ''
      return TABLE_KEYWORDS.some(kw => txt.includes(kw))
    }) || document.querySelector('[role="table"], table')
  }

  // 每次检查都重新读取实时 DOM，兼容 <table> 与 [role="table"]，以及 SPA 异步加载和超时提醒。
  function inspectDom() {
    const table = findHoldingsTable()
    const headerNodes = Array.from((table || document).querySelectorAll('th, [role="columnheader"]'))
    const headers = []
    for (const node of headerNodes) {
      const key = node.getAttribute('data-locale-key')?.trim()
      const label = node.innerText?.trim()
      if (key) headers.push(key)
      if (label) headers.push(label)
    }
    if (document.querySelector('[data-locale-key="COMMON_LOGOFF"]')) headers.push('COMMON_LOGOFF')
    const text = document.body?.innerText || table?.innerText || ''
    const page = HsbcLogic.classifyPage({ url: location.href, text, headers })
    return { table, page }
  }

  function extractSymbol(row) {
    const rh = row.querySelector('[role="rowheader"]')
    if (!rh) return ''
    const walker = document.createTreeWalker(rh, NodeFilter.SHOW_TEXT)
    let node
    while ((node = walker.nextNode())) {
      const token = (node.nodeValue || '').trim().split(/\s+/)[0]?.toUpperCase()
      if (token && /^[A-Z0-9.^=-]{1,10}$/.test(token)) return token
    }
    return (rh.innerText || '').trim().split(/\s+/)[0]?.toUpperCase() || ''
  }

  function extractRawText(table) {
    if (!table) return ''
    const roleRows = Array.from(table.querySelectorAll('[role="row"]')).filter(row => row.querySelector('[role="rowheader"]'))
    if (roleRows.length > 0) {
      const rows = roleRows.map(row => {
        const symbol = extractSymbol(row)
        const cells = Array.from(row.querySelectorAll('[role="cell"]'))
        const cellText = index => (cells[index]?.innerText || '').replace(/\s+/g, ' ').trim()
        // 真实汇丰页面中「價格 (%)」表头对应 2 个 cell（prices[0] 现价/涨跌额、cells[1] 百分比）
        const offset = cells.length > 1 && cellText(1).includes('%') ? 1 : 0
        return {
          symbol,
          price: cellText(0).split(/\s+/)[0] || '',
          shares: cellText(1 + offset),
          available: cellText(2 + offset),
          marketValue: cellText(3 + offset),
          pnl: cellText(4 + offset),
        }
      }).filter(row => row.symbol && /^[A-Z0-9.^=-]{1,15}$/.test(row.symbol))
      if (rows.length > 0) return HsbcLogic.makeParserText(rows)
    }
    const plainText = (table.innerText || '').trim()
    return TABLE_KEYWORDS.some(kw => plainText.includes(kw)) ? plainText : ''
  }

  async function check() {
    const { table, page } = inspectDom()
    if (page.status !== 'connected') {
      await send('STATUS', { status: page.status, page: page.page, diagnostic: page.diagnostic })
      return { ok: true, status: page.status, page: page.page, diagnostic: page.diagnostic }
    }
    const rawText = extractRawText(table)
    if (!rawText) {
      await send('STATUS', { status: 'unknown', page: 'unknown', diagnostic: 'no_visible_position_rows' })
      return { ok: false, status: 'unknown', page: 'unknown', diagnostic: 'no_visible_position_rows' }
    }
    return { ok: true, status: 'connected', page: 'holdings', complete: page.complete, rawText }
  }

  async function readOrderRows() {
    const table = document.querySelector('#stb-order-status-table [role="table"], #stb-order-status-table table')
    if (!table) return { rows: [], warnings: ['未找到交易状况订单表'] }
    const headers = Array.from(table.querySelectorAll('[role="columnheader"]')).map(node => ({
      key: node.querySelector('[data-locale-key]')?.getAttribute('data-locale-key') || node.getAttribute('data-locale-key'),
      text: node.innerText?.trim() || '',
    }))
    const rows = Array.from(table.querySelectorAll('[role="row"]')).filter(row => row.querySelector('[role="rowheader"]'))
    const parsed = []
    const unresolved = []
    const preview = []
    const warnings = []
    const amount = text => {
      const match = String(text).replace(/,/g, '').match(/-?\d+(?:\.\d+)?/)
      return match ? Number(match[0]) : null
    }
    for (const row of rows) {
      const refCells = Array.from(row.querySelectorAll('[role="cell"]'))
      const indexes = HsbcLogic.orderColumnIndexes(headers, refCells.length, refCells.map(cell => cell.innerText || ''))
      const val = key => refCells[indexes[key]]?.innerText?.replace(/\s+/g, ' ').trim() || ''
      const rowHeader = row.querySelector('[role="rowheader"]')
      const symbol = (rowHeader?.querySelector('p')?.innerText || rowHeader?.innerText || '').trim().split(/\s+/)[0].toUpperCase()
      const ref = val('ORDER_STATUS_ORDER_REFERENCE_NO')
      const status = val('COMMON_ORDER_STATUS')
      const sideText = val('ORDER_STATUS_TRANSACTION_TYPE')
      const typeText = val('ORDER_STATUS_ORDER_TYPE')
      let side = /買入|买入/i.test(sideText) ? 'BUY' : /沽出|卖出/i.test(sideText) ? 'SELL' : ''
      const orderType = HsbcLogic.classifyOrderType(typeText) || HsbcLogic.classifyOrderType(sideText)
      const dateText = val('ORDER_STATUS_ORDER_DATE')
      const dateMatch = dateText.match(/(\d{4})年(\d{1,2})月(\d{1,2})日/)
      const priceText = val('COMMON_PRICE')
      let price = amount(priceText)
      let priceFromTooltip = false
      if (orderType === 'STOP_LOSS_LIMIT' && !side && price != null) {
        const priceCell = refCells[indexes.COMMON_PRICE]
        const tips = Array.from(priceCell?.querySelectorAll('[role="tooltip"]') || [])
        const buttons = Array.from(priceCell?.querySelectorAll('button[data-tooltipref]') || [])
        const pairs = buttons.flatMap(button => tips.filter(tip => tip.id && tip.id === button.getAttribute('data-tooltipref')).map(tip => ({ button, tip })))
        if (pairs.length === 1) {
          const { button, tip } = pairs[0]
          const visible = () => tip.getAttribute('aria-hidden') !== 'true' && getComputedStyle(tip).display !== 'none' && getComputedStyle(tip).visibility !== 'hidden'
          const openedByUs = !visible()
          try {
            if (openedByUs) {
              // 汇丰提示框可能由鼠标进入触发，也可能由点击触发。
              button.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }))
              await new Promise(resolve => setTimeout(resolve, 50))
              if (!visible()) button.click()
            }
            for (let i = 0; i < 10 && !visible(); i++) await new Promise(resolve => setTimeout(resolve, 50))
            if (visible()) {
              const text = tip.innerText || ''
              const stop = text.match(/止蝕價|止损价/)
              const stopValue = stop && text.slice(stop.index + stop[0].length).match(/^\s*([\d,]+(?:\.\d+)?)\s*(?:美元|USD)/i)
              const limit = text.match(/最低沽出價|最低卖出价/)
              const limitValue = limit && text.slice(limit.index + limit[0].length).match(/^\s*([\d,]+(?:\.\d+)?)\s*(?:美元|USD)/i)
              const parsedStop = stopValue ? amount(stopValue[1]) : null
              const parsedLimit = limitValue ? amount(limitValue[1]) : null
              // 提示框属于同一价格单元格，触发价仍须与列表一致才可采用限价。
              if (parsedStop === price && parsedLimit != null && parsedLimit > 0) { side = 'SELL'; price = parsedLimit; priceFromTooltip = true }
            }
          } finally {
            if (openedByUs && visible()) {
              button.dispatchEvent(new MouseEvent('mouseout', { bubbles: true }))
              if (visible()) button.click()
            }
          }
        }
      }
      const quantityCell = refCells[indexes.ORDER_STATUS_ORDER_QUANTITY]
      const quantity = amount(quantityCell?.innerText || '')
      const display = { symbol, dateText, status, sideText, typeText, priceText, quantity, executed: null, remaining: null, hasReference: Boolean(ref), issue: '' }
      if (priceFromTooltip) { display.sideText = '沽出（价格提示确认）'; display.typeText = '止蝕限價盤'; display.priceText = `${price} USD（最低沽出价）` }
      preview.push(display)
      let executed = null, remaining = null
      const visibleTooltip = Array.from(quantityCell?.querySelectorAll('[role="tooltip"]') || []).find(node =>
        node.getAttribute('aria-hidden') !== 'true' && getComputedStyle(node).display !== 'none' && getComputedStyle(node).visibility !== 'hidden')
      if (visibleTooltip) {
        const detail = visibleTooltip.innerText || ''
        const execMatch = detail.match(/(?:成交量|Executed quantity)[^\d]*([\d,]+(?:\.\d+)?)/i)
        const remainMatch = detail.match(/(?:餘下數量|余下数量|Outstanding quantity)[^\d]*([\d,]+(?:\.\d+)?)/i)
        if (execMatch && remainMatch) { executed = amount(execMatch[1]); remaining = amount(remainMatch[1]) }
      }
      // 完成/未成交等终态可据状态安全推导；部分成交/取消及待取消必须由用户手动展开详情。
      if (executed == null || remaining == null) {
        if (status === '全部執行' || status === '全部执行') { executed = quantity; remaining = 0 }
        else if (['有待處理', '有待处理', '有待執行', '有待执行', '全部取消', '未能執行', '未能执行'].includes(status)) {
          executed = 0; remaining = ['全部取消', '未能執行', '未能执行'].includes(status) ? 0 : quantity
        } else {
          display.issue = '数量详情未识别，请手动展开后重新检查'
          warnings.push(`${symbol || '订单行'}: ${display.issue}`)
          continue
        }
      }
      display.executed = executed
      display.remaining = remaining
      const marketPriceMissing = indexes.COMMON_PRICE !== undefined && price == null && orderType === 'MARKET' && /^[-—–\s]*$/.test(priceText)
      if (!side || !orderType) {
        display.issue = !side ? '买卖方向未识别，请查看该订单详情' : '指示类别未识别'
        const warning = `${symbol || '订单行'}: ${display.issue}`
        warnings.push(warning)
        if (!side && orderType === 'STOP_LOSS_LIMIT' && symbol && ref && dateMatch && price != null && quantity != null && status && Number.isFinite(executed) && Number.isFinite(remaining)) {
          unresolved.push({ warning, previewIndex: preview.length - 1, order: { reference: ref, symbol,
            order_date: `${dateMatch[1]}-${dateMatch[2].padStart(2, '0')}-${dateMatch[3].padStart(2, '0')}`,
            raw_status: status, side: '', order_type: orderType, price, ordered_quantity: quantity,
            executed_quantity: executed, remaining_quantity: remaining, currency: 'USD' } })
        }
        continue
      }
      if (!symbol || !ref || !dateMatch || (price == null && !marketPriceMissing) || quantity == null || !sideText || !typeText || !status) {
        display.issue = '订单字段不完整'
        warnings.push(`${symbol || '订单行'}: ${display.issue}`)
        continue
      }
      parsed.push({ reference: ref, symbol, order_date: `${dateMatch[1]}-${dateMatch[2].padStart(2, '0')}-${dateMatch[3].padStart(2, '0')}`,
        raw_status: status, side, order_type: orderType,
        price, ordered_quantity: quantity, executed_quantity: executed, remaining_quantity: remaining,
        currency: 'USD' })
    }
    return { rows: parsed, unresolved, preview, warnings, dateFrom: document.querySelector('#date-0')?.value || '', dateTo: document.querySelector('#date-1')?.value || '', visibleCount: rows.length }
  }

  async function checkOrders() {
    if (!location.pathname.endsWith('/order-status')) return { ok: false, page: 'unknown', warnings: ['请打开汇丰交易状况页面'] }
    const result = await readOrderRows()
    const safe = HsbcLogic.isSafeOrderSnapshot({ page: 'order-status', rows: result.rows, warnings: result.warnings })
    if (!safe && !result.warnings.length) result.warnings.push('订单字段校验失败，请确认状态、方向、日期、价格和数量均可识别')
    return { ok: safe, page: 'order-status', rows: result.rows, unresolved: result.unresolved, preview: result.preview, warnings: result.warnings, checkedAt: Date.now(),
      dateFrom: result.dateFrom, dateTo: result.dateTo, visibleCount: result.visibleCount }
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === 'SELECT_US_MARKET') {
      ;(async () => {
        if (!/\/(portfolio|order-status)$/.test(location.pathname)) throw new Error('当前页面不支持市场选择')
        for (let i = 0; i < 40; i++) {
          const market = document.querySelector('#tab_COMMON_MARKET_US')
          if (market?.getAttribute('aria-selected') === 'true') return { ok: true }
          if (market && !market.dataset.hsbcSelectRequested) {
            // 专用页默认可能是港股；只切换市场标签，不操作任何订单。
            market.dataset.hsbcSelectRequested = '1'
            market.click()
          }
          await new Promise(resolve => setTimeout(resolve, 250))
        }
        throw new Error('无法确认美国市场已选中')
      })().then(sendResponse).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
      return true
    }
    if (message?.type === 'OPEN_ORDER_DETAIL') {
      ;(async () => {
        if (!location.pathname.endsWith('/order-status') || !message.reference) throw new Error('当前不是有效的订单列表')
        const table = document.querySelector('#stb-order-status-table [role="table"], #stb-order-status-table table')
        if (!table) throw new Error('未找到订单列表')
        const headers = Array.from(table.querySelectorAll('[role="columnheader"]')).map(node => ({
          key: node.querySelector('[data-locale-key]')?.getAttribute('data-locale-key') || node.getAttribute('data-locale-key'), text: node.innerText?.trim() || '',
        }))
        const matches = Array.from(table.querySelectorAll('[role="row"]')).filter(row => {
          const cells = Array.from(row.querySelectorAll('[role="cell"]'))
          const indexes = HsbcLogic.orderColumnIndexes(headers, cells.length, cells.map(cell => cell.innerText || ''))
          return row.querySelector('[role="rowheader"]') && cells[indexes.ORDER_STATUS_ORDER_REFERENCE_NO]?.innerText?.trim() === message.reference
        })
        if (matches.length !== 1) throw new Error('无法唯一定位订单')
        const header = matches[0].querySelector('[role="rowheader"]')
        const controlId = header.getAttribute('aria-controls')
        if (!controlId) throw new Error('订单行不支持展开')
        if (header.getAttribute('aria-expanded') !== 'true') header.click()
        let links = []
        for (let i = 0; i < 20; i++) {
          const expanded = document.getElementById(controlId)
          links = Array.from(expanded?.querySelectorAll('a[role="button"][href="/stb/zh-hk/order-detail"]') || []).filter(link =>
            link.getClientRects().length && link.querySelector?.('[data-locale-key="COMMON_ORDER_DETAILS"]'))
          if (links.length) break
          await new Promise(resolve => setTimeout(resolve, 100))
        }
        if (links.length !== 1) throw new Error('未能唯一定位该订单的交易详情入口')
        // 银行通过点击当前行建立详情上下文，不能仅凭固定 URL 直接跳转。
        sendResponse({ ok: true })
        setTimeout(() => links[0].click(), 0)
      })().catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
      return true
    }
    if (message?.type === 'GET_ORDER_DETAIL_LINK') {
      try {
        if (!location.pathname.endsWith('/order-status') || !message.reference) throw new Error('当前不是有效的订单列表')
        const table = document.querySelector('#stb-order-status-table [role="table"], #stb-order-status-table table')
        if (!table) throw new Error('未找到订单列表')
        const headers = Array.from(table.querySelectorAll('[role="columnheader"]')).map(node => ({
          key: node.querySelector('[data-locale-key]')?.getAttribute('data-locale-key') || node.getAttribute('data-locale-key'),
          text: node.innerText?.trim() || '',
        }))
        const matches = []
        for (const row of table.querySelectorAll('[role="row"]')) {
          if (!row.querySelector('[role="rowheader"]')) continue
          const cells = Array.from(row.querySelectorAll('[role="cell"]'))
          const indexes = HsbcLogic.orderColumnIndexes(headers, cells.length, cells.map(cell => cell.innerText || ''))
          const cell = cells[indexes.ORDER_STATUS_ORDER_REFERENCE_NO]
          if (cell?.innerText?.trim() !== message.reference) continue
          for (const link of cell.querySelectorAll('a[href]')) {
            if (!link.getClientRects().length) continue
            const url = new URL(link.href, location.href)
            if (url.origin === new URL(location.href).origin && url.pathname === '/stb/zh-hk/order-detail') matches.push(url.href)
          }
        }
        // 只跟随属于目标编号的唯一详情链接，避免触碰修改或取消交易入口。
        if (matches.length !== 1) throw new Error('未能唯一定位订单详情链接')
        sendResponse({ ok: true, url: matches[0] })
      } catch (error) { sendResponse({ ok: false, error: String(error?.message || error) }) }
      return false
    }
    if (message?.type === 'CHECK_EXECUTION_DETAIL') {
      try {
        if (!location.pathname.endsWith('/order-detail')) throw new Error('请打开订单详情页')
        const info = document.querySelector('#stb_full_trade_cancel_modify_order_info_table')
        const field = key => info?.querySelector(`[data-locale-key="${key}"]`)?.closest('li')?.querySelectorAll(':scope > p')[1]?.innerText?.trim() || ''
        const reference = field('ORDER_DETAIL_REFERENCE_NUMBER'), symbol = field('COMMON_SYMBOL').toUpperCase()
        const container = document.querySelector('#stb-order-detail-execution-table')
        const groups = [...(container?.querySelectorAll('ul > li') || [])]
        if (!reference || !symbol || !groups.length) throw new Error('未找到成交详情')
        const executions = groups.map(group => {
          const dateText = group.querySelector('h3 button')?.innerText || ''
          const match = dateText.match(/(\d{4})年(\d{1,2})月(\d{1,2})日/)
          const value = key => group.querySelector(`[data-locale-key="${key}"]`)?.closest('dt')?.nextElementSibling?.innerText || ''
          const number = text => { const m = text.replace(/,/g, '').match(/^\s*(\d+(?:\.\d+)?)/); return m ? Number(m[1]) : null }
          const date = match ? `${match[1]}-${match[2].padStart(2, '0')}-${match[3].padStart(2, '0')}` : ''
          const quantity = number(value('ORDER_STATUS_EXECUTED_SHARES')), price = number(value('ORDER_STATUS_EXECUTION_PRICE'))
          const brokerageLabel = [...group.querySelectorAll('dt')].find(node => /^(經紀佣金|经纪佣金)$/.test(node.innerText.trim()))
          const brokerage = brokerageLabel ? number(brokerageLabel.nextElementSibling?.innerText || '') : null
          if (!date || !quantity || !price) throw new Error('成交详情不完整或未展开')
          return { date, quantity, price, brokerage }
        })
        // 经纪佣金不等于全部交易费用；缺少完整费用汇总时不能视为零。
        sendResponse({ ok: true, detail: { reference, symbol, executions, fee_total: null, fees_complete: false } })
      } catch (error) { sendResponse({ ok: false, error: String(error?.message || error) }) }
      return false
    }
    if (message?.type === 'CHECK_ORDER_DETAIL') {
      try {
        if (!location.pathname.endsWith('/order-detail')) throw new Error('请打开订单详情页')
        const info = document.querySelector('#stb_full_trade_cancel_modify_order_info_table')
        if (!info) throw new Error('未找到订单详情')
        const field = key => {
          const label = info.querySelector(`[data-locale-key="${key}"]`)
          const row = label?.closest('li')
          if (!row || !row.getClientRects().length) return ''
          return row.querySelectorAll(':scope > p')[1]?.innerText?.trim() || ''
        }
        const number = text => {
          const match = String(text).replace(/,/g, '').match(/^\s*(\d+(?:\.\d+)?)/)
          return match ? Number(match[1]) : null
        }
        const tableValue = key => {
          const row = document.querySelector(`table tr [data-locale-key="${key}"]`)?.closest('tr')
          return row?.getClientRects().length ? row.querySelectorAll('td,th')[1]?.innerText?.trim() || '' : ''
        }
        const heading = document.querySelector('#stb-order-detail-menu-bar h1')?.innerText?.trim() || ''
        const detail = { reference: field('ORDER_DETAIL_REFERENCE_NUMBER'), symbol: field('COMMON_SYMBOL').toUpperCase(),
          order_type: HsbcLogic.classifyOrderType(heading), side: field('ORDER_DETAIL_LOWEST_SELLING_PRICE') ? 'SELL' : '',
          stop_price: number(field('ORDER_DETAIL_STOP_LOSS_PRICE')), price: number(field('ORDER_DETAIL_LOWEST_SELLING_PRICE')),
          ordered_quantity: number(field('ORDER_STATUS_ORDER_QUANTITY')), executed_quantity: number(tableValue('ORDER_DETAIL_EXECUTED_QUANTITY')),
          remaining_quantity: number(tableValue('ORDER_DETAIL_OUTSTANDING_QUANTITY')), raw_status: tableValue('COMMON_STATUS') }
        if (!detail.reference || !detail.symbol || !detail.side || !detail.order_type || !detail.raw_status ||
            ![detail.stop_price, detail.price, detail.ordered_quantity, detail.executed_quantity, detail.remaining_quantity].every(Number.isFinite)) throw new Error('订单详情字段不完整或不可见')
        sendResponse({ ok: true, detail })
      } catch (error) { sendResponse({ ok: false, error: String(error?.message || error) }) }
      return false
    }
    if (message?.type === 'CHECK_ORDERS') {
      checkOrders().then(sendResponse).catch(error => sendResponse({ ok: false, page: 'unknown', warnings: [String(error?.message || error)] }))
      return true
    }
    if (message?.type !== 'CHECK_HOLDINGS') return false
    check().then(sendResponse).catch(async error => {
      await send('STATUS', { status: 'unknown', page: 'unknown', diagnostic: 'page_check_failed' }).catch(() => undefined)
      sendResponse({ ok: false, status: 'unknown', diagnostic: String(error?.message || 'page_check_failed') })
    })
    return true
  })

  // 汇丰页面异步加载，等到实际出现登录证据后再通知后台，避免把加载中误判为未登录。
  if (typeof MutationObserver !== 'undefined' && /^\/stb\/zh-hk\//i.test(location.pathname)) {
    let lastStatus = ''
    let timer = null
    let autoUsDone = false
    const isVisible = node => node && (typeof node.getClientRects !== 'function' || node.getClientRects().length > 0)
    const maybeSelectUsMarket = () => {
      if (autoUsDone || !location.pathname.endsWith('/portfolio')) return
      const market = document.querySelector?.('#tab_COMMON_MARKET_US')
      if (!market) return
      if (market.getAttribute?.('aria-selected') === 'true') {
        autoUsDone = true
        return
      }
      if (isVisible(market) && !market.dataset?.hsbcSelectRequested) {
        // 投资组合页首次加载自动切至美国市场；后续若用户手动切其他市场不再抢焦点。
        autoUsDone = true
        if (market.dataset) market.dataset.hsbcSelectRequested = '1'
        market.click?.()
      }
    }
    if (typeof document.addEventListener === 'function') {
      document.addEventListener('click', event => {
        if (event?.isTrusted && event.target?.closest?.('[id^="tab_COMMON_MARKET_"]')) {
          autoUsDone = true
        }
      }, true)
    }
    const inspectLogin = () => {
      timer = null
      maybeSelectUsMarket()
      let page = inspectDom().page
      const logoff = document.querySelector('[data-locale-key="COMMON_LOGOFF"]')
      const bodyText = document.body?.innerText || ''
      // 登录后的香港市场可能没有持仓表格；可见的登出入口仍能证明已进入银行工作区。
      if (page.status === 'unknown' && page.diagnostic !== 'session_warning_not_proven_expired' && logoff?.getClientRects().length && !/登入時段即將完結|登入時段即將結束|請重新登入|會話已過期|session expired|session timed out/i.test(bodyText)) {
        page = { status: 'connected', page: 'other', diagnostic: '' }
      }
      if (!['connected', 'expired'].includes(page.status) || page.status === lastStatus) return
      lastStatus = page.status
      send('STATUS', { status: page.status, page: page.page, diagnostic: page.diagnostic }).catch(() => { lastStatus = '' })
    }
    new MutationObserver(() => {
      if (!timer) timer = setTimeout(inspectLogin, 300)
    }).observe(document.documentElement, { childList: true, subtree: true })
    inspectLogin()
  }
})()
