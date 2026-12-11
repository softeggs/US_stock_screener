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

  function readOrderRows() {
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
      const side = /買入|买入/i.test(sideText) ? 'BUY' : /沽出|卖出/i.test(sideText) ? 'SELL' : ''
      const orderType = HsbcLogic.classifyOrderType(typeText) || HsbcLogic.classifyOrderType(sideText)
      const dateText = val('ORDER_STATUS_ORDER_DATE')
      const dateMatch = dateText.match(/(\d{4})年(\d{1,2})月(\d{1,2})日/)
      const priceText = val('COMMON_PRICE')
      const price = amount(priceText)
      const quantityCell = refCells[indexes.ORDER_STATUS_ORDER_QUANTITY]
      const quantity = amount(quantityCell?.innerText || '')
      const display = { symbol, dateText, status, sideText, typeText, priceText, quantity, executed: null, remaining: null, hasReference: Boolean(ref), issue: '' }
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
    const result = readOrderRows()
    const safe = HsbcLogic.isSafeOrderSnapshot({ page: 'order-status', rows: result.rows, warnings: result.warnings })
    if (!safe && !result.warnings.length) result.warnings.push('订单字段校验失败，请确认状态、方向、日期、价格和数量均可识别')
    return { ok: safe, page: 'order-status', rows: result.rows, unresolved: result.unresolved, preview: result.preview, warnings: result.warnings, checkedAt: Date.now(),
      dateFrom: result.dateFrom, dateTo: result.dateTo, visibleCount: result.visibleCount }
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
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

  // 订单页状态不覆盖既有持仓连接状态；连接状态只由 portfolio/login 页面上报。
  if (/\/portfolio(?:\/|$)|\/login(?:\/|$)/i.test(location.pathname)) {
    const initial = inspectDom().page
    send('STATUS', { status: initial.status, page: initial.page, diagnostic: initial.diagnostic }).catch(() => undefined)
  }
})()
