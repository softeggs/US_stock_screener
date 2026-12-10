(() => {
  const headers = Array.from(document.querySelectorAll('[role="columnheader"]'))
    .map(node => node.getAttribute('data-locale-key') || '')
    .filter(Boolean)
  if (document.querySelector('[data-locale-key="COMMON_LOGOFF"]')) headers.push('COMMON_LOGOFF')
  const table = document.querySelector('[role="table"]')
  const text = table?.innerText || ''
  const page = HsbcLogic.classifyPage({ url: location.href, text, headers })

  function send(type, payload = {}) {
    return chrome.runtime.sendMessage({ type, payload })
  }

  function readVisibleRows() {
    if (!table) return []
    const rows = Array.from(table.querySelectorAll('[role="row"]')).filter(row => row.querySelector('[role="rowheader"]'))
    return rows.map(row => {
      const symbol = row.querySelector('[role="rowheader"] p')?.textContent?.trim()?.toUpperCase() || ''
      const cells = Array.from(row.querySelectorAll('[role="cell"]'))
      const cellText = index => cells[index]?.innerText?.trim() || ''
      return { symbol, price: cellText(0).split(/\s+/)[0], shares: cellText(2), available: cellText(3), marketValue: cellText(4), pnl: cellText(5) }
    }).filter(row => row.symbol && /^[A-Z0-9.^=-]{1,15}$/.test(row.symbol))
  }

  async function check() {
    if (page.status !== 'connected') {
      await send('STATUS', { status: page.status, page: page.page, diagnostic: page.diagnostic })
      return { ok: true, status: page.status, diagnostic: page.diagnostic }
    }
    const rows = readVisibleRows()
    if (!rows.length) {
      await send('STATUS', { status: 'unknown', page: 'unknown', diagnostic: 'no_visible_position_rows' })
      return { ok: false, status: 'unknown', diagnostic: 'no_visible_position_rows' }
    }
    return { ok: true, status: 'connected', page: 'holdings', complete: page.complete, rawText: HsbcLogic.makeParserText(rows) }
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type !== 'CHECK_HOLDINGS') return false
    check().then(sendResponse).catch(async error => {
      await send('STATUS', { status: 'unknown', page: 'unknown', diagnostic: 'page_check_failed' }).catch(() => undefined)
      sendResponse({ ok: false, status: 'unknown', diagnostic: String(error?.message || 'page_check_failed') })
    })
    return true
  })

  send('STATUS', { status: page.status, page: page.page, diagnostic: page.diagnostic }).catch(() => undefined)
})()
