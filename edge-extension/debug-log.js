(() => {
  const events = new Set([
    'monitor_started', 'keepalive_detected', 'keepalive_clicked', 'keepalive_closed',
    'keepalive_cancelled', 'keepalive_changed', 'keepalive_click_failed',
    'background_started', 'background_stopped', 'background_check_ok', 'background_check_failed',
    'execution_detail_failed', 'status_changed', 'session_redirect_detected', 'session_expired',
    'idle_tab_closed', 'query_tab_opened', 'query_tab_closed', 'tab_snapshot',
    'ws_connected', 'ws_disconnected',
  ])
  for (const event of ['keepalive_started', 'keepalive_stopped', 'keepalive_expired']) events.add(event)
  for (const mode of ['auto', 'manual']) for (const kind of ['holdings', 'orders']) for (const result of ['start', 'ok', 'incomplete', 'failed']) events.add(`${mode}_${kind}_${result}`)

  const STATUS_SET = new Set(['connected', 'expired', 'unknown'])
  const PAGE_SET = new Set(['holdings', 'orders', 'dashboard', 'login', 'other', 'unknown'])
  const PROMPT_SET = new Set(['bank_countdown', 'investment_warning'])
  const TAB_KIND_SET = new Set(['holdings', 'orders', 'trading', 'dashboard', 'online', 'login', 'other'])

  function sanitizeTabs(rawTabs) {
    if (!Array.isArray(rawTabs)) return undefined
    const items = []
    for (const tab of rawTabs) {
      if (!tab || typeof tab !== 'object') continue
      if (!TAB_KIND_SET.has(tab.kind) || typeof tab.host !== 'string' || typeof tab.path !== 'string') continue
      items.push({
        kind: tab.kind,
        host: tab.host.slice(0, 120),
        path: tab.path.slice(0, 200),
        active: Boolean(tab.active),
        discarded: Boolean(tab.discarded),
        owned: Boolean(tab.owned),
      })
      if (items.length >= 10) break
    }
    return items.length ? items : undefined
  }

  function sanitizeEntry(event, data = {}) {
    const entry = { time: Date.now(), event }
    if (data.dashboard === true) entry.dashboard = true
    if (Number.isInteger(data.delayMs) && data.delayMs >= 0 && data.delayMs <= 20000) entry.delayMs = data.delayMs
    if (STATUS_SET.has(data.status)) entry.status = data.status
    if (PAGE_SET.has(data.page)) entry.page = data.page
    if (typeof data.host === 'string' && data.host) entry.host = data.host.slice(0, 120)
    if (typeof data.path === 'string' && data.path) entry.path = data.path.slice(0, 200)
    if (PROMPT_SET.has(data.promptKind)) entry.promptKind = data.promptKind
    if (Number.isInteger(data.countdownSec) && data.countdownSec >= 0 && data.countdownSec <= 3600) entry.countdownSec = data.countdownSec
    if (Number.isInteger(data.userTabCount) && data.userTabCount >= 0 && data.userTabCount <= 100) entry.userTabCount = data.userTabCount
    if (Number.isInteger(data.ownedTabCount) && data.ownedTabCount >= 0 && data.ownedTabCount <= 20) entry.ownedTabCount = data.ownedTabCount
    const tabs = sanitizeTabs(data.tabs)
    if (tabs) entry.tabs = tabs
    if (typeof data.diagnostic === 'string' && data.diagnostic) entry.diagnostic = data.diagnostic.slice(0, 160)
    if (typeof data.reason === 'string' && data.reason) entry.reason = data.reason.slice(0, 160)
    if (Number.isInteger(data.durationMs) && data.durationMs >= 0 && data.durationMs <= 3600000) entry.durationMs = data.durationMs
    return entry
  }

  function create(storage, limit = 500, options = {}) {
    const onEntry = typeof options?.onEntry === 'function' ? options.onEntry : null
    let queue = Promise.resolve()
    const enqueue = operation => {
      const result = queue.then(operation)
      queue = result.catch(() => {})
      return result
    }
    return {
      add(event, data = {}) {
        if (!events.has(event)) return Promise.reject(new Error('未知日志事件'))
        const entry = sanitizeEntry(event, data)
        // 串行化读取和写入，防止多个标签页的日志互相覆盖。
        return enqueue(async () => {
          const { debugLogs = [] } = await storage.get(['debugLogs'])
          await storage.set({ debugLogs: [...(Array.isArray(debugLogs) ? debugLogs : []), entry].slice(-limit) })
          if (onEntry) {
            Promise.resolve().then(() => onEntry(entry)).catch(() => {})
          }
          return entry
        })
      },
      clear() { return enqueue(() => storage.set({ debugLogs: [] })) },
    }
  }
  globalThis.HsbcDebugLog = { create, events, sanitizeEntry }
})()
