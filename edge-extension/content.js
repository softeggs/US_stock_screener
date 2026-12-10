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

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type !== 'CHECK_HOLDINGS') return false
    check().then(sendResponse).catch(async error => {
      await send('STATUS', { status: 'unknown', page: 'unknown', diagnostic: 'page_check_failed' }).catch(() => undefined)
      sendResponse({ ok: false, status: 'unknown', diagnostic: String(error?.message || 'page_check_failed') })
    })
    return true
  })

  const initial = inspectDom().page
  send('STATUS', { status: initial.status, page: initial.page, diagnostic: initial.diagnostic }).catch(() => undefined)
})()
