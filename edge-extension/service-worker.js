importScripts('logic.js', 'background.js', 'debug-log.js', 'keepalive.js')

const API = 'http://127.0.0.1:8000/api'
const ALARM = 'hsbc-background-check'
const DEFAULT_INTERVAL = 1
const TARGET_ORIGIN = 'https://investments4.personal-banking.hsbc.com.hk'
async function postSessionLog(entry) {
  try {
    await fetch(`${API}/hsbc/session-logs`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(entry),
      signal: typeof AbortSignal !== 'undefined' ? AbortSignal.timeout(3000) : undefined,
    })
  } catch { /* 本机服务未就绪时静默忽略，日志仍保存在本地存储。 */ }
}

const debugLog = HsbcDebugLog.create(chrome.storage.local, 500, { onEntry: postSessionLog })
const KEEPALIVE_ALARM = 'hsbc-keepalive-expiry'
const TRADE_PREVIEW_ALARM = 'hsbc-trade-preview'
const BANK_STATUS_ALARM = 'hsbc-bank-status'
const HSBC_TAB_PATTERNS = [
  'https://investments4.personal-banking.hsbc.com.hk/stb/*',
  'https://www.hsbc.com.hk/zh-hk/online/*',
  'https://www.hsbc.com.hk/zh-hk/auth/*',
  'https://www.hsbc.com.hk/zh-hk/log-off/*',
  'https://www.hsbc.com.hk/zh-hk/login/*',
  'https://www.hsbc.com.hk/login*',
]

async function queryHsbcTabs() {
  try {
    const tabs = await chrome.tabs.query({ url: HSBC_TAB_PATTERNS })
    return Array.isArray(tabs) ? tabs : []
  } catch { return [] }
}

async function collectTabContext() {
  const [{ ownedTabs = {} }, tabs] = await Promise.all([
    chrome.storage.session.get(['ownedTabs']).catch(() => ({})),
    queryHsbcTabs(),
  ])
  const ownedIds = Object.values(ownedTabs || {}).filter(Number.isInteger)
  return HsbcBackground.summarizeHsbcTabs(tabs, ownedIds)
}

async function setOwnedTab(kind, tabId) {
  const { ownedTabs = {} } = await chrome.storage.session.get(['ownedTabs'])
  await chrome.storage.session.set({ ownedTabs: { ...ownedTabs, [kind]: tabId } })
}

async function clearOwnedTab(kind, tabId) {
  const { ownedTabs = {} } = await chrome.storage.session.get(['ownedTabs'])
  if (ownedTabs[kind] !== tabId) return
  const next = { ...ownedTabs }
  delete next[kind]
  if (Object.keys(next).length) await chrome.storage.session.set({ ownedTabs: next })
  else await chrome.storage.session.remove('ownedTabs')
}

async function recordObservedTab(tabId) {
  if (!Number.isInteger(tabId)) return
  const { bankObservedTabs = [] } = await chrome.storage.session.get(['bankObservedTabs'])
  if (!bankObservedTabs.includes(tabId)) {
    await chrome.storage.session.set({ bankObservedTabs: [...bankObservedTabs, tabId].slice(-50) })
  }
}

let workSocket = null
let workHeartbeat = null
let workRetry = null
let workRetryDelay = 1000
function connectWorkSocket() {
  if (typeof WebSocket === 'undefined' || workSocket) return
  clearTimeout(workRetry)
  workRetry = null
  const socket = new WebSocket('ws://127.0.0.1:8000/ws/hsbc-work')
  workSocket = socket
  let lastPong = null
  const opening = setTimeout(() => socket.close(), 8000)
  socket.onopen = () => {
    clearTimeout(opening)
    workRetryDelay = 1000
    // 收到过 pong 才启用回执超时，兼容尚未重启的旧版桌面服务。
    const ping = () => {
      if (lastPong !== null && Date.now() - lastPong > 45000) socket.close()
      else if (socket.readyState === WebSocket.OPEN) socket.send('ping')
    }
    ping()
    workHeartbeat = setInterval(ping, 20000)
    void debugLog.add('ws_connected').catch(() => {})
    void recoverOpenBankPages(true).catch(() => {})
  }
  socket.onmessage = event => {
    if (event.data === 'pong') lastPong = Date.now()
    if (event.data === 'check-status') {
      void recoverOpenBankPages(true).catch(() => {})
    }
    if (event.data === 'trade-preview') {
      void claimTradePreview()
      void claimRefreshRequest()
    }
  }
  socket.onclose = () => {
    clearTimeout(opening)
    if (workSocket !== socket) return
    if (workHeartbeat) clearInterval(workHeartbeat)
    workHeartbeat = null
    workSocket = null
    void debugLog.add('ws_disconnected', { reason: 'work_socket_closed' }).catch(() => {})
    workRetry = setTimeout(connectWorkSocket, workRetryDelay)
    workRetryDelay = Math.min(workRetryDelay * 2, 30000)
  }
  socket.onerror = () => socket.close()
}

let refreshRequestRunning = false
async function claimRefreshRequest() {
  if (refreshRequestRunning) return
  refreshRequestRunning = true
  let request
  try {
    const response = await fetch(`${API}/hsbc/refresh-claim`, { method: 'POST' })
    if (!response.ok) throw new Error('无法领取检查请求')
    request = await response.json()
    if (!request) return
    const { backgroundEnabled } = await getSettings()
    if (!backgroundEnabled) throw new Error('请在汇丰同步助手中启用后台检查')
    const syncTime = async () => {
      const response = await fetch(`${API}/hsbc/sync-times`)
      if (!response.ok) throw new Error('无法读取同步时间，请检查本机服务')
      return (await response.json())[request.kind]
    }
    const before = await syncTime()
    const advanced = after => Boolean(after && (!before || Date.parse(after) > Date.parse(before)))
    let syncedDuringRecovery = false
    const { bankLoggedIn } = await chrome.storage.session.get(['bankLoggedIn'])
    if (bootstrapRunning || !bankLoggedIn) {
      // 银行主页已登录时，等交易平台初始化完成再判断能否采集。
      if (bootstrapRunning) await bootstrapRunning
      else await recoverOpenBankPages()
      syncedDuringRecovery = advanced(await syncTime())
    }
    if (!(await chrome.storage.session.get(['bankLoggedIn'])).bankLoggedIn) {
      throw new Error('股票交易平台未就绪，请在 Chrome 登录汇丰并打开股票交易页面')
    }
    // 与定时检查共用单次采集，避免并发页面相互干扰；本轮会同时更新持仓和订单。
    if (!syncedDuringRecovery) {
      if (backgroundRunning) await backgroundRunning
      else if (!await runBackgroundCheck()) throw new Error('后台检查正在进行，请稍后重试')
    }
    const state = await getSettings()
    const error = request.kind === 'positions' ? state.lastError : state.orderError
    const result = request.kind === 'positions' ? state.lastResult : state.orderResult
    if (error || !result?.ok) throw new Error(error || '汇丰数据不完整，未同步')
    if (!advanced(await syncTime())) throw new Error('未确认本次同步成功，请重试')
    await fetch(`${API}/hsbc/refresh/${request.id}/result`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ok: true, message: '检查并同步完成' }) })
  } catch (error) {
    if (request?.id) await fetch(`${API}/hsbc/refresh/${request.id}/result`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ok: false, message: String(error?.message || error) }) }).catch(() => {})
  } finally { refreshRequestRunning = false }
}

async function configureKeepaliveExpiry() {
  const { keepaliveUntil = 0, keepaliveExpiredAt = 0 } = await chrome.storage.local.get(['keepaliveUntil', 'keepaliveExpiredAt'])
  await chrome.alarms.clear(KEEPALIVE_ALARM)
  if (keepaliveUntil > Date.now()) await chrome.alarms.create(KEEPALIVE_ALARM, { when: keepaliveUntil })
  else if (keepaliveUntil > 0 && keepaliveExpiredAt !== keepaliveUntil) {
    await chrome.storage.local.set({ keepaliveExpiredAt: keepaliveUntil })
    await debugLog.add('keepalive_expired').catch(() => {})
  }
}

// 旧版本默认持续运行；升级时建立默认八小时期限，之后重启不延长。
const keepaliveReady = (async () => {
  const state = await chrome.storage.local.get(['keepaliveUntil', 'keepaliveHours'])
  if (!Object.hasOwn(state, 'keepaliveUntil')) {
    const keepaliveHours = HsbcKeepAlive.durationHours(state.keepaliveHours)
    await chrome.storage.local.set({ keepaliveHours, keepaliveUntil: HsbcKeepAlive.activeUntil(Date.now(), keepaliveHours) })
    await debugLog.add('keepalive_started').catch(() => {})
  }
  await configureKeepaliveExpiry()
})()

async function ensureLoginKeepalive(reason = 'login_auto_8h') {
  await keepaliveReady
  const { sessionKeepaliveApplied = false } = await chrome.storage.session.get(['sessionKeepaliveApplied'])
  if (sessionKeepaliveApplied) return false
  await chrome.storage.session.set({ sessionKeepaliveApplied: true })
  const hours = HsbcKeepAlive.DEFAULT_KEEPALIVE_HOURS
  const targetUntil = HsbcKeepAlive.activeUntil(Date.now(), hours)
  const { keepaliveUntil = 0 } = await chrome.storage.local.get(['keepaliveUntil'])
  // 每次会话首次确认登录时默认开启 8 小时续签，且不缩短用户已手动设定的更长时长。
  if (keepaliveUntil < targetUntil) {
    await chrome.storage.local.set({ keepaliveHours: hours, keepaliveUntil: targetUntil })
    await debugLog.add('keepalive_started', { reason }).catch(() => {})
    await configureKeepaliveExpiry()
    return true
  }
  return false
}

async function trackCollection(mode, kind, operation, isValid) {
  const log = event => debugLog.add(`${mode}_${kind}_${event}`).catch(() => {})
  await log('start')
  try {
    const result = await operation()
    await log(isValid(result) ? 'ok' : 'incomplete')
    return result
  } catch (error) {
    await log('failed')
    throw error
  }
}

async function getSettings() {
  const stored = await chrome.storage.local.get([
    'intervalMinutes', 'baseline', 'pending', 'lastResult', 'lastError',
    'orderPending', 'orderResult', 'orderError', 'orderBaseline',
    'backgroundEnabled', 'backgroundError', 'singleIdleSession',
  ])
  return {
    intervalMinutes: stored.intervalMinutes || DEFAULT_INTERVAL,
    singleIdleSession: stored.singleIdleSession !== false,
    ...stored,
  }
}

async function setAlarm() {
  const { intervalMinutes, backgroundEnabled } = await getSettings()
  await chrome.alarms.clear('hsbc-holdings-check')
  await HsbcBackground.configureAlarm(chrome.alarms, backgroundEnabled === true, intervalMinutes)
  await chrome.alarms.create(TRADE_PREVIEW_ALARM, { periodInMinutes: 0.5 })
  await chrome.alarms.create(BANK_STATUS_ALARM, { periodInMinutes: 1 })
}

let tradePreviewRunning = false
let tradePreviewWakePending = false
let activeTradePreview = null
async function sendTradePreviewOnce(tabId, draft, timeoutMs = 30000) {
  let timer
  try {
    // 银行页面或消息通道卡住时不能重发，避免重复触发交易流程。
    return await Promise.race([
      chrome.tabs.sendMessage(tabId, { type: 'PREPARE_TRADE_PREVIEW', draft }),
      new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('银行页面响应超时')), timeoutMs) }),
    ])
  } finally { clearTimeout(timer) }
}
async function claimTradePreview() {
  if (tradePreviewRunning) { tradePreviewWakePending = true; return }
  tradePreviewRunning = true
  let item, tabId
  try {
    const response = await fetch(`${API}/hsbc/trade-preview-claim`, { method: 'POST' })
    if (!response.ok) throw new Error('无法领取预览请求')
    item = await response.json()
    if (!item) return
    let { bankLoggedIn } = await chrome.storage.session.get(['bankLoggedIn'])
    if (!bankLoggedIn) {
      // 空持仓场景下后台采集可能将 bankLoggedIn 暂置 false，下单前先现场取证一次。
      await recoverOpenBankPages(true).catch(() => {})
      ;({ bankLoggedIn } = await chrome.storage.session.get(['bankLoggedIn']))
    }
    if (!bankLoggedIn) throw new Error('请先登录汇丰并进入股票交易平台')
    const useWatchlist = item.entry === 'watchlist'
    const portfolioPath = '/stb/zh-hk/portfolio'
    const watchlistPath = '/stb/zh-hk/watchlist/view'
    const initialPath = useWatchlist ? watchlistPath : portfolioPath
    const matchesBankPath = (rawUrl, expectedPath) => {
      try {
        const parsed = new URL(rawUrl)
        return parsed.origin === TARGET_ORIGIN && parsed.pathname === expectedPath
      } catch { return false }
    }
    const tab = await chrome.tabs.create({ url: `${TARGET_ORIGIN}${initialPath}`, active: false })
    tabId = tab.id
    if (!Number.isInteger(tabId)) throw new Error('无法打开汇丰页面')
    activeTradePreview = { id: item.id, tabId }
    const { tradePreviewTabs = [] } = await chrome.storage.session.get(['tradePreviewTabs'])
    await chrome.storage.session.set({
      [`tradePreview:${tabId}`]: item.id,
      tradePreviewTabs: [...new Set([...tradePreviewTabs, tabId])].slice(-20),
    })
    await HsbcBackground.waitForPage(chrome, tabId)
    const current = await chrome.tabs.get(tabId)
    if (!matchesBankPath(current.url, initialPath)) throw new Error('汇丰页面已跳转，请检查登录状态')
    await chrome.scripting.executeScript({ target: { tabId }, files: ['dom-helper.js', 'trade-preview.js'] })
    let result
    try {
      // 请求只发送一次：预览期间页面可能跳转，重发会重复操作银行表单。
      result = await sendTradePreviewOnce(tabId, { ...item.draft, entry: useWatchlist ? 'watchlist' : 'portfolio', requestId: item.id })
    } catch {
      await chrome.tabs.update(tabId, { active: true })
      tabId = null
      throw new Error('银行页面未及时响应或发生跳转，请先检查银行页面和订单状态，勿重复提交')
    }
    if (!result?.ok && !useWatchlist && item.draft?.side === 'BUY' && result?.notFoundInPortfolio && !result?.attemptedPreview) {
      // 持仓页未找到该股票时（未触发预览前），买入单安全回退到汇丰自选窗口。
      await chrome.tabs.update(tabId, { url: `${TARGET_ORIGIN}${watchlistPath}` })
      await HsbcBackground.waitForPage(chrome, tabId)
      const fallbackTab = await chrome.tabs.get(tabId)
      if (!matchesBankPath(fallbackTab.url, watchlistPath)) throw new Error('汇丰自选页面已跳转，请检查登录状态')
      await chrome.scripting.executeScript({ target: { tabId }, files: ['dom-helper.js', 'trade-preview.js'] })
      try {
        result = await sendTradePreviewOnce(tabId, { ...item.draft, entry: 'watchlist', requestId: item.id })
      } catch {
        await chrome.tabs.update(tabId, { active: true })
        tabId = null
        throw new Error('银行自选页面未及时响应或发生跳转，请先检查银行页面和订单状态，勿重复提交')
      }
    }
    if (!result?.ok) {
      if (result?.attemptedPreview) { await chrome.tabs.update(tabId, { active: true }); tabId = null }
      throw new Error(result?.error || '无法准备银行预览')
    }
    await chrome.tabs.update(tabId, { active: true })
    if (!result.readyReported) await fetch(`${API}/hsbc/trade-preview/${item.id}/result`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: 'ready', message: '请在汇丰页面核对并亲自确认' }) })
    tabId = null
  } catch (error) {
    if (item?.id) await fetch(`${API}/hsbc/trade-preview/${item.id}/result`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: 'failed', message: String(error?.message || error) }) }).catch(() => {})
  } finally {
    if (tabId != null) {
      await chrome.tabs.remove(tabId).catch(() => {})
      await chrome.storage.session.remove(`tradePreview:${tabId}`)
      await untrackTradePreviewTab(tabId)
    }
    activeTradePreview = null
    tradePreviewRunning = false
    // 领取期间收到的新信号不能丢失，但同一请求仍由后端原子领取一次。
    if (tradePreviewWakePending) { tradePreviewWakePending = false; void claimTradePreview() }
  }
}

async function reportStatus(payload) {
  await fetch(`${API}/hsbc/status`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    signal: typeof AbortSignal !== 'undefined' ? AbortSignal.timeout(5000) : undefined,
  }).then(response => {
    if (!response.ok) throw new Error(`状态上报失败 (${response.status})`)
  })
  const next = { status: payload.status, page: payload.page || 'unknown', diagnostic: payload.diagnostic || '' }
  const { lastReportedStatus = null } = await chrome.storage.session.get(['lastReportedStatus']).catch(() => ({}))
  if (!lastReportedStatus || lastReportedStatus.status !== next.status || lastReportedStatus.page !== next.page || lastReportedStatus.diagnostic !== next.diagnostic) {
    await chrome.storage.session.set({ lastReportedStatus: next }).catch(() => {})
    const tabCtx = await collectTabContext()
    await debugLog.add('status_changed', {
      status: next.status,
      page: next.page,
      diagnostic: next.diagnostic,
      reason: lastReportedStatus?.status && lastReportedStatus.status !== next.status ? `${lastReportedStatus.status}->${next.status}` : '',
      ...tabCtx,
    }).catch(() => {})
    if (next.status === 'expired') {
      await debugLog.add('session_expired', {
        status: 'expired',
        page: next.page,
        diagnostic: next.diagnostic || 'session_expired',
        reason: lastReportedStatus?.status ? `${lastReportedStatus.status}->expired` : 'expired',
        ...tabCtx,
      }).catch(() => {})
    }
  }
}

async function targetTabs() {
  const tabs = await chrome.tabs.query({ url: `${TARGET_ORIGIN}/stb/zh-hk/*` })
  return tabs.filter(tab => Number.isInteger(tab.id) && new URL(tab.url).pathname.endsWith('/portfolio'))
}

async function orderStatusTabs() {
  const tabs = await chrome.tabs.query({ url: `${TARGET_ORIGIN}/stb/zh-hk/order-status*` })
  return tabs.filter(tab => Number.isInteger(tab.id) && new URL(tab.url).pathname.endsWith('/order-status'))
}

async function runOrderCheck() {
  const tabs = await orderStatusTabs()
  if (!tabs.length) throw new Error('请先在 Edge 打开汇丰「交易状况」页面')
  let result
  try {
    result = await chrome.tabs.sendMessage(tabs[0].id, { type: 'CHECK_ORDERS' })
  } catch (error) {
    // 扩展刚安装/重载时，按用户点击检查动作向当前汇丰页补注内容脚本。
    if (!chrome.scripting?.executeScript) throw error
    await chrome.scripting.executeScript({ target: { tabId: tabs[0].id }, files: ['logic.js', 'content.js'] })
    result = await chrome.tabs.sendMessage(tabs[0].id, { type: 'CHECK_ORDERS' })
  }
  await chrome.storage.local.set({ orderResult: result, orderPending: result?.ok ? { rows: result.rows, checkedAt: result.checkedAt } : null,
    orderError: result?.ok ? '' : (result?.warnings || ['当前页面无法读取订单']).join('；') })
  return result
}

async function checkTab(tab) {
  if (!tab.id) return { ok: false, status: 'unknown', diagnostic: 'tab_missing' }
  try {
    return await chrome.tabs.sendMessage(tab.id, { type: 'CHECK_HOLDINGS' })
  } catch (error) {
    // 扩展重载后旧标签页尚未刷新时，自动补注 content script 并重试一次。
    if (/Receiving end does not exist/i.test(String(error?.message || error))) {
      if (chrome.scripting?.executeScript) {
        await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['logic.js', 'content.js'] })
        return chrome.tabs.sendMessage(tab.id, { type: 'CHECK_HOLDINGS' })
      }
      throw new Error('请切到汇丰投资组合网页按 F5 刷新后重试（如有多个汇丰标签页请关闭多余的）')
    }
    throw error
  }
}

async function runCheck() {
  const tabs = await targetTabs()
  if (!tabs.length) {
    await reportStatus({ status: 'unknown', page: 'unknown', diagnostic: 'portfolio_tab_not_open' }).catch(() => undefined)
    await chrome.storage.local.set({ lastResult: null, lastError: '未检测到已打开的汇丰持仓页面' })
    return false
  }
  let collected = false
  for (const tab of tabs) {
    try {
      const result = await checkTab(tab)
      if (result.status !== 'connected' || !result.rawText) {
        await chrome.storage.local.set({ lastResult: result, lastError: result.diagnostic || '当前页面未得到有效持仓' })
        continue
      }
      const parsedResponse = await fetch(`${API}/positions/parse-hsbc`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ raw_text: result.rawText }),
      })
      if (!parsedResponse.ok) throw new Error(`汇丰持仓解析失败 (${parsedResponse.status})`)
      const parsed = await parsedResponse.json()
      const safe = HsbcLogic.isSafeSnapshot({ page: result.page, complete: result.complete, items: parsed.items, warnings: parsed.warnings })
      const checked = { ...result, status: safe ? 'connected' : 'unknown', positions: parsed.items, warnings: parsed.warnings, checkedAt: Date.now() }
      await reportStatus({ status: checked.status, page: 'holdings', diagnostic: safe ? '' : result.complete ? 'invalid_or_warned_snapshot' : 'table_headers_incomplete' })
      const { baseline = null, pending = null } = await getSettings()
      await chrome.storage.local.set({ lastError: '' })
      if (!safe) {
        const reason = (parsed.warnings && parsed.warnings[0]) || (!result.complete ? '持仓表头字段不完整' : '持仓解析结果为空或异常')
        const preview = !parsed.items?.length && result.rawText ? ` [raw: ${String(result.rawText).replace(/\s+/g, ' ').slice(0, 80)}]` : ''
        await chrome.storage.local.set({ lastResult: checked, lastError: `${reason}${preview}；未同步` })
        continue
      }
      collected = true
      if (!baseline) {
        await chrome.storage.local.set({ baseline: checked.positions, lastResult: checked, baselineEstablishedAt: Date.now() })
        continue
      }
      const diff = HsbcLogic.computeDiff(baseline, checked.positions)
      if (!diff.length) {
        if (pending) await chrome.storage.local.remove('pending')
        await chrome.storage.local.set({ lastResult: checked })
        continue
      }
      // 保存一次待确认快照；同一差异不反复推送通知。
      const snapshotKey = JSON.stringify(checked.positions)
      if (!pending || pending.snapshotKey !== snapshotKey) {
        await chrome.storage.local.set({ pending: { positions: checked.positions, diff, snapshotKey, checkedAt: checked.checkedAt, createdAt: Date.now() } })
        chrome.notifications.create('hsbc-holdings-changed', {
          type: 'basic', iconUrl: 'icons/icon128.png', title: '汇丰持仓有变化',
          message: '打开扩展查看差异；未经确认不会写入本机仓位。', priority: 1,
        })
      }
      await chrome.storage.local.set({ lastResult: checked })
    } catch (error) {
      const message = String(error?.message || '本地服务或页面检查失败')
      await chrome.storage.local.set({ lastError: message })
    }
  }
  return collected
}

async function requireBackgroundEnabled() {
  const { backgroundEnabled } = await getSettings()
  if (!backgroundEnabled) throw new Error('后台检查已停止')
}

async function waitForOwnedRoute(id, path) {
  for (let i = 0; i < 60; i++) {
    await requireBackgroundEnabled()
    const tab = await chrome.tabs.get(id)
    const url = new URL(tab.url)
    if (url.origin !== TARGET_ORIGIN) throw new Error('专用页面已跳转，请检查登录状态')
    if (url.pathname === path) return
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('页面跳转超时')
}

function orderFingerprint(result) {
  return JSON.stringify({ rows: result.rows, unresolved: result.unresolved, warnings: result.warnings,
    dateFrom: result.dateFrom, dateTo: result.dateTo, visibleCount: result.visibleCount })
}

async function readOwnedOrderDetail(id, reference, original, messageType = 'CHECK_ORDER_DETAIL') {
  await requireBackgroundEnabled()
  const opened = await chrome.tabs.sendMessage(id, { type: 'OPEN_ORDER_DETAIL', reference })
  if (!opened?.ok) throw new Error(opened?.error || '未找到订单详情入口')
  await waitForOwnedRoute(id, '/stb/zh-hk/order-detail')
  let response
  try {
    const current = await chrome.tabs.get(id)
    if (!current.url || new URL(current.url).origin !== TARGET_ORIGIN || new URL(current.url).pathname !== '/stb/zh-hk/order-detail') throw new Error('订单详情页面已跳转')
    for (let i = 0; i < 20; i++) {
      response = await HsbcBackground.sendWhenReady(() => chrome.tabs.sendMessage(id, { type: messageType }))
      if (response?.ok) break
      await new Promise(resolve => setTimeout(resolve, 100))
    }
    if (!response?.ok) throw new Error(response?.error || '无法读取订单详情')
  } finally {
    await requireBackgroundEnabled()
    await chrome.tabs.goBack(id)
    await waitForOwnedRoute(id, '/stb/zh-hk/order-status')
  }
  const restored = await chrome.tabs.get(id)
  if (new URL(restored.url).pathname !== '/stb/zh-hk/order-status') throw new Error('返回订单列表失败')
  const latest = await HsbcBackground.sendWhenReady(() => chrome.tabs.sendMessage(id, { type: 'CHECK_ORDERS' }))
  if (orderFingerprint(original) !== orderFingerprint(latest)) throw new Error('订单列表已变化，请重新检查')
  return response.detail
}

const backgroundRunner = HsbcBackground.createRunner({
  runHoldings: () => trackCollection('auto', 'holdings', async () => {
    await requireBackgroundEnabled()
    const startedAt = Date.now()
    const holdings = await HsbcBackground.withOwnedTab(chrome, 'holdings', {
      saveOwned: async tabId => {
        await setOwnedTab('holdings', tabId)
        await requireBackgroundEnabled()
        await debugLog.add('query_tab_opened', {
          page: 'holdings',
          host: 'investments4.personal-banking.hsbc.com.hk',
          path: '/stb/zh-hk/portfolio',
          ...(await collectTabContext()),
        }).catch(() => {})
      },
      clearOwned: async tabId => {
        await clearOwnedTab('holdings', tabId)
        await debugLog.add('query_tab_closed', {
          page: 'holdings',
          durationMs: Date.now() - startedAt,
          ...(await collectTabContext()),
        }).catch(() => {})
      },
      work: async tabId => {
        const sendReady = message => HsbcBackground.sendWhenReady(async () => {
          await requireBackgroundEnabled()
          const tab = await chrome.tabs.get(tabId)
          if (tab.url !== `${TARGET_ORIGIN}/stb/zh-hk/portfolio`) throw HsbcBackground.navigationError(tab.url)
          return chrome.tabs.sendMessage(tabId, message)
        })
        const selected = await sendReady({ type: 'SELECT_US_MARKET' })
        if (!selected?.ok) throw new Error(selected?.error || '无法切换美国市场')
        return HsbcBackground.inspectWhenReady(() => sendReady({ type: 'CHECK_HOLDINGS' }))
      },
    })
    if (!holdings?.ok || (holdings.status && holdings.status !== 'connected')) {
      const error = new Error(holdings?.diagnostic || '持仓页面检查失败')
      if (holdings?.status === 'expired') error.code = 'session_expired'
      throw error
    }
    // 持仓临时页已关闭，再执行解析与本地同步，确保任意时刻至多存在一个查询页。
    await requireBackgroundEnabled()
    const response = await fetch(`${API}/positions/parse-hsbc`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ raw_text: holdings.rawText }),
    })
    if (!response.ok) throw new Error(`汇丰持仓解析失败 (${response.status})`)
    const parsed = await response.json()
    if (!HsbcLogic.isSafeSnapshot({ page: holdings.page, complete: holdings.complete, items: parsed.items, warnings: parsed.warnings })) throw new Error('持仓页面不完整或解析失败')
    await requireBackgroundEnabled()
    const checked = { ...holdings, positions: parsed.items, warnings: parsed.warnings, checkedAt: Date.now() }
    const state = await getSettings()
    const holdingPreview = HsbcBackground.prepareHoldingsPreview(state, checked, HsbcLogic.computeDiff)
    await chrome.storage.local.set({ ...holdingPreview, backgroundError: '' })
    // 仅在持仓校验通过后上报连接，供 GUI 和网页使用同一状态。
    await reportStatus({ status: 'connected', page: 'holdings', diagnostic: '' })
    if (!confirmationInProgress) {
      try {
        await requireBackgroundEnabled()
        await HsbcLogic.syncCurrentSnapshot({ lastResult: checked, fetchImpl: fetch, storage: chrome.storage.local, preserveNotes: true })
        await chrome.storage.local.set({ lastError: '' })
      } catch (error) {
        await chrome.storage.local.set({ lastError: `持仓自动同步失败：${String(error?.message || error)}` })
      }
    }
    return checked
  }, result => result?.ok && result?.status === 'connected'),
  runOrders: () => trackCollection('auto', 'orders', async () => {
    await requireBackgroundEnabled()
    const startedAt = Date.now()
    return HsbcBackground.withOwnedTab(chrome, 'orders', {
      saveOwned: async tabId => {
        await setOwnedTab('orders', tabId)
        await requireBackgroundEnabled()
        await debugLog.add('query_tab_opened', {
          page: 'orders',
          host: 'investments4.personal-banking.hsbc.com.hk',
          path: '/stb/zh-hk/order-status',
          ...(await collectTabContext()),
        }).catch(() => {})
      },
      clearOwned: async tabId => {
        await clearOwnedTab('orders', tabId)
        await debugLog.add('query_tab_closed', {
          page: 'orders',
          durationMs: Date.now() - startedAt,
          ...(await collectTabContext()),
        }).catch(() => {})
      },
      work: async tabId => {
        const sendReady = message => HsbcBackground.sendWhenReady(async () => {
          await requireBackgroundEnabled()
          const tab = await chrome.tabs.get(tabId)
          if (tab.url !== `${TARGET_ORIGIN}/stb/zh-hk/order-status`) throw HsbcBackground.navigationError(tab.url)
          return chrome.tabs.sendMessage(tabId, message)
        })
        const selected = await sendReady({ type: 'SELECT_US_MARKET' })
        if (!selected?.ok) throw new Error(selected?.error || '无法切换美国市场')
        let result = await HsbcBackground.inspectWhenReady(() => sendReady({ type: 'CHECK_ORDERS' }))
        await requireBackgroundEnabled()
        if (result?.unresolved?.length) {
          const completed = await HsbcBackground.completeOrderDetails(result,
            reference => readOwnedOrderDetail(tabId, reference, result), HsbcLogic.applyOrderDetail)
          result = { ...completed, listSnapshot: result }
        }
        await requireBackgroundEnabled()
        const state = await getSettings()
        const orderPreview = HsbcBackground.prepareOrderPreview(state, result)
        await chrome.storage.local.set({ ...orderPreview, backgroundError: '' })
        const latestOrders = orderPreview.orderResult
        if (!confirmationInProgress && latestOrders?.ok) {
          try {
            await requireBackgroundEnabled()
            await HsbcLogic.syncOrderSnapshot({ snapshot: { rows: latestOrders.rows }, lastResult: latestOrders, fetchImpl: fetch })
            await chrome.storage.local.set({ orderBaseline: latestOrders.rows, orderPending: null, orderError: '' })
            // 同步列表后立即复用当前订单页补全真实成交价，结束时在 finally 中立刻关闭该页。
            const neededResponse = await fetch(`${API}/orders/execution-needed`, { method: 'POST' })
            if (neededResponse.ok) {
              const neededList = await neededResponse.json()
              if (!Array.isArray(neededList)) throw new Error('成交详情待采集列表无效')
              const needed = new Set(neededList)
              const original = latestOrders.listSnapshot || latestOrders
              for (const order of latestOrders.rows.filter(row => row.executed_quantity > 0 && needed.has(row.reference)).slice(0, 10)) {
                try {
                  const detail = await readOwnedOrderDetail(tabId, order.reference, original, 'CHECK_EXECUTION_DETAIL')
                  if (detail.reference !== order.reference || detail.symbol !== order.symbol) throw new Error('成交详情与订单不匹配')
                  const saved = await fetch(`${API}/orders/execution-detail`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(detail) })
                  if (!saved.ok) throw new Error('成交详情保存失败')
                } catch {
                  await debugLog.add('execution_detail_failed', { page: 'orders', reason: 'execution_detail_read_or_save_failed' }).catch(() => {})
                  break
                }
              }
            }
          } catch (error) {
            await chrome.storage.local.set({ orderError: `订单自动同步失败：${String(error?.message || error)}` })
          }
        }
        return result
      },
    })
  }, result => result?.ok),
})

let backgroundRunning = null
let confirmationInProgress = false
let bootstrapRunning = null

async function untrackTradePreviewTab(tabId) {
  if (!Number.isInteger(tabId)) return
  const { tradePreviewTabs = [] } = await chrome.storage.session.get(['tradePreviewTabs']).catch(() => ({}))
  if (!Array.isArray(tradePreviewTabs) || !tradePreviewTabs.includes(tabId)) return
  const next = tradePreviewTabs.filter(id => id !== tabId)
  if (next.length) await chrome.storage.session.set({ tradePreviewTabs: next }).catch(() => {})
  else await chrome.storage.session.remove('tradePreviewTabs').catch(() => {})
}

async function cleanupSubmittedTradeTab(tabId, rawUrl) {
  if (!Number.isInteger(tabId)) return false
  const { singleIdleSession } = await getSettings()
  if (!singleIdleSession) return false
  const { ownedTabs = {} } = await chrome.storage.session.get(['ownedTabs']).catch(() => ({}))
  const ownedIds = Object.values(ownedTabs || {}).filter(Number.isInteger)
  const tabs = await queryHsbcTabs()
  const { keepTab } = HsbcBackground.selectIdleKeepTab(tabs, { ownedTabIds: [...ownedIds, tabId] })
  // 仅当浏览器中还存在其他已登录汇丰主会话页时才关闭刚完成下单的临时页，避免误清空全部会话。
  if (!keepTab) return false
  try {
    await chrome.tabs.remove(tabId)
  } catch { return false }
  const info = HsbcBackground.classifyHsbcUrl(rawUrl)
  const tabCtx = await collectTabContext()
  await debugLog.add('idle_tab_closed', {
    host: info?.host || 'investments4.personal-banking.hsbc.com.hk',
    path: info?.path || '/stb/zh-hk/portfolio',
    page: 'holdings',
    reason: 'after_trade_receipt',
    diagnostic: 'trade_submitted_keep_primary',
    ...tabCtx,
  }).catch(() => {})
  await enforceSingleIdleSession('after_trade_receipt')
  return true
}

async function enforceSingleIdleSession(trigger = 'idle') {
  const { singleIdleSession } = await getSettings()
  if (!singleIdleSession) return 0
  if (backgroundRunning || bootstrapRunning || tradePreviewRunning) return 0
  const { bankLoggedIn = false, ownedTabs = {}, tradePreviewTabs = [] } = await chrome.storage.session.get(['bankLoggedIn', 'ownedTabs', 'tradePreviewTabs'])
  if (!bankLoggedIn) return 0
  const ownedTabIds = Object.values(ownedTabs || {}).filter(Number.isInteger)
  const protectedTabIds = [
    ...(Array.isArray(tradePreviewTabs) ? tradePreviewTabs : []),
    ...(Number.isInteger(activeTradePreview?.tabId) ? [activeTradePreview.tabId] : []),
  ].filter(Number.isInteger)
  const tabs = await queryHsbcTabs()
  const { keepInfo, closeTabs } = HsbcBackground.selectIdleKeepTab(tabs, { ownedTabIds, protectedTabIds })
  if (!closeTabs.length) return 0
  let closedCount = 0
  for (const { tab, info } of closeTabs) {
    try {
      await chrome.tabs.remove(tab.id)
      closedCount++
      const tabCtx = await collectTabContext()
      await debugLog.add('idle_tab_closed', {
        host: info.host,
        path: info.path,
        page: ['holdings', 'orders', 'dashboard'].includes(info.kind) ? info.kind : 'other',
        reason: trigger,
        diagnostic: keepInfo ? `keep:${keepInfo.kind}` : '',
        ...tabCtx,
      }).catch(() => {})
    } catch { /* 标签页可能已被用户手动关闭。 */ }
  }
  return closedCount
}

async function bootstrapFromDashboard(sender, hasTradingLink = true) {
  let url
  try { url = new URL(sender.url) } catch { return }
  if (sender.id !== chrome.runtime.id || !Number.isInteger(sender.tab?.id) || sender.frameId !== 0 || url.origin !== 'https://www.hsbc.com.hk' || !url.pathname.startsWith('/zh-hk/online/')) return
  // 主页已出现银行的登出入口时先上报登录并自动开启 8 小时续签。
  await reportStatus({ status: 'connected', page: 'other', diagnostic: 'dashboard_authenticated' }).catch(() => undefined)
  await ensureLoginKeepalive('dashboard_login').catch(() => undefined)
  const isDashboardPage = HsbcKeepAlive.isDashboard(url)
  // 真实网银主页不一定包含可见的 /stb/ 直链；已确认登录且位于主页时也应经固定入口切换至美股投资组合。
  if (!hasTradingLink && !isDashboardPage) return
  const { backgroundEnabled } = await getSettings()
  const { bankLoggedIn, ownedTabs = {} } = await chrome.storage.session.get(['bankLoggedIn', 'ownedTabs'])
  // 扫码登录落在网银主页时，即使未启用后台检查也自动进入美股投资组合作为主页面。
  if ((!backgroundEnabled && !isDashboardPage) || bankLoggedIn || bootstrapRunning) return
  const ownedIds = new Set(Object.values(ownedTabs || {}).filter(Number.isInteger))
  const existingPortfolio = (await targetTabs().catch(() => [])).find(tab => !ownedIds.has(tab.id))
  if (existingPortfolio) {
    try {
      await HsbcBackground.sendWhenReady(() => chrome.tabs.sendMessage(existingPortfolio.id, { type: 'SELECT_US_MARKET' }))
    } catch { /* 页面尚未注入脚本时交由内容脚本自动选中美国市场。 */ }
    await recordObservedTab(existingPortfolio.id)
    if (isDashboardPage) await chrome.tabs.update(existingPortfolio.id, { active: true }).catch(() => undefined)
    await chrome.storage.session.set({ bankLoggedIn: true })
    if (backgroundEnabled) await runBackgroundCheck()
    else await reportStatus({ status: 'connected', page: 'holdings', diagnostic: '' }).catch(() => undefined)
    void enforceSingleIdleSession('after_bootstrap').catch(() => {})
    return
  }
  const mustStayBackground = backgroundEnabled === true
  bootstrapRunning = (async () => {
    let id
    try {
      // 避免退出登录时尚未结束的旧采集与初始化流程互相关闭页面。
      if (backgroundRunning) await backgroundRunning.catch(() => undefined)
      if (mustStayBackground) await requireBackgroundEnabled()
      // 与主页“股票交易状况”入口一致，先初始化交易平台会话再访问深层页面。
      const tab = await chrome.tabs.create({ url: `${TARGET_ORIGIN}/stb/?pid=GSP_HK_X_STOCKTRADING_QL`, active: false })
      id = tab.id
      if (!Number.isInteger(id)) throw new Error('无法打开股票交易入口')
      await chrome.storage.session.set({ ownedTabs: { bootstrap: id } })
      for (let i = 0; i < 120; i++) {
        if (mustStayBackground) await requireBackgroundEnabled()
        const current = await chrome.tabs.get(id)
        if (HsbcBackground.isSessionRedirect(current.url)) throw HsbcBackground.navigationError(current.url)
        if (current.url?.startsWith(`${TARGET_ORIGIN}/stb/zh-hk/portfolio`)) {
          await HsbcBackground.waitForPage(chrome, id)
          // 页面加载完成不代表银行交易会话已建立，必须等美股内容可读取。
          const sendReady = message => HsbcBackground.sendWhenReady(() => chrome.tabs.sendMessage(id, message))
          const selected = await sendReady({ type: 'SELECT_US_MARKET' })
          if (!selected?.ok) throw new Error(selected?.error || '初始化时无法切换美国市场')
          const ready = await HsbcBackground.inspectWhenReady(() => sendReady({ type: 'CHECK_HOLDINGS' }))
          if (!ready?.ok || ready.status !== 'connected') throw new Error(ready?.diagnostic || '股票交易平台尚未准备完成')
          // 将已完成美国市场切换的投资组合页保留为主会话页，避免退回网银主页。
          const primaryTabId = id
          id = null
          await chrome.storage.session.remove('ownedTabs')
          await recordObservedTab(primaryTabId)
          await chrome.tabs.update(primaryTabId, { active: true }).catch(() => undefined)
          await chrome.storage.session.set({ bankLoggedIn: true })
          await debugLog.add('primary_portfolio_opened', {
            page: 'holdings',
            host: 'investments4.personal-banking.hsbc.com.hk',
            path: '/stb/zh-hk/portfolio',
            ...(await collectTabContext()),
          }).catch(() => {})
          if (mustStayBackground) await runBackgroundCheck()
          else await reportStatus({ status: 'connected', page: 'holdings', diagnostic: '' }).catch(() => undefined)
          return
        }
        await new Promise(resolve => setTimeout(resolve, 250))
      }
      throw new Error('股票交易平台初始化超时')
    } catch (error) {
      await debugLog.add('bootstrap_failed', { reason: String(error?.message || error), ...(await collectTabContext()) }).catch(() => {})
      await chrome.storage.session.set({
        bankLoggedIn: false,
        ...(error?.code === 'session_expired' ? { sessionKeepaliveApplied: false } : {}),
      })
      await chrome.storage.local.set({ backgroundError: String(error?.message || error) })
      await reportStatus(error?.code === 'session_expired'
        ? { status: 'expired', page: 'login', diagnostic: 'session_expired' }
        : { status: 'unknown', page: 'unknown', diagnostic: 'trading_platform_unavailable' }).catch(() => undefined)
      throw error
    } finally {
      if (id != null) await chrome.tabs.remove(id).catch(() => undefined)
      if (id != null) await chrome.storage.session.remove('ownedTabs')
    }
  })()
  try { await bootstrapRunning } finally {
    bootstrapRunning = null
    await enforceSingleIdleSession('after_bootstrap').catch(() => {})
  }
}

async function performBackgroundCheck() {
  try {
    await requireBackgroundEnabled()
    const result = await backgroundRunner.run()
    await debugLog.add('background_check_ok', { ...(await collectTabContext()) }).catch(() => {})
    return result
  } catch (error) {
    const { backgroundEnabled } = await getSettings()
    if (backgroundEnabled) {
      const message = String(error?.message || error)
      const tabCtx = await collectTabContext()
      await debugLog.add('background_check_failed', {
        status: error?.code === 'session_expired' ? 'expired' : 'unknown',
        diagnostic: error?.code === 'session_expired' ? 'session_expired' : 'background_check_failed',
        reason: message,
        ...tabCtx,
      }).catch(() => {})
      // 保留用户的启用选择；重新检测到登录后才恢复检查。
      await chrome.storage.local.set({ backgroundError: message, lastResult: null, orderResult: null })
      await chrome.storage.session.set({
        bankLoggedIn: false,
        ...(error?.code === 'session_expired' ? { sessionKeepaliveApplied: false } : {}),
      })
      await reportStatus(error?.code === 'session_expired'
        ? { status: 'expired', page: 'login', diagnostic: 'session_expired' }
        : { status: 'unknown', page: 'unknown', diagnostic: 'background_check_failed' }).catch(() => undefined)
    }
    throw error
  } finally {
    // 无论采集成功还是失败，都只关闭扩展创建的专用页面。
    await closeOwnedTabs()
  }
}

async function runBackgroundCheck(forConfirmation = false) {
  if (backgroundRunning || (confirmationInProgress && !forConfirmation)) return false
  backgroundRunning = performBackgroundCheck()
  try { return await backgroundRunning }
  finally {
    backgroundRunning = null
    void enforceSingleIdleSession('after_background_check').catch(() => {})
  }
}

async function runWhenLoggedIn() {
  if (bootstrapRunning) return false
  const { bankLoggedIn } = await chrome.storage.session.get(['bankLoggedIn'])
  if (!bankLoggedIn) {
    await recoverOpenBankPages()
    return false
  }
  return runBackgroundCheck()
}

async function handlePageStatus(payload, sender) {
  let url
  try { url = new URL(sender.url) } catch { return }
  if (sender.id !== chrome.runtime.id || !Number.isInteger(sender.tab?.id) || sender.frameId !== 0 || url.origin !== TARGET_ORIGIN || !/^\/stb\/zh-hk\//i.test(url.pathname)) return
  const { ownedTabs = {}, bankLoggedIn = false } = await chrome.storage.session.get(['ownedTabs', 'bankLoggedIn'])
  // 专用采集页也会发状态，不能反过来触发新一轮采集。
  if (Object.values(ownedTabs).includes(sender.tab.id)) return
  if (bootstrapRunning) return
  if (payload?.status !== 'connected' && payload?.status !== 'expired') return
  const connected = payload.status === 'connected' && ['holdings', 'other'].includes(payload.page)
  if (!connected && payload.status !== 'expired') return
  if (connected) {
    const { bankObservedTabs = [] } = await chrome.storage.session.get(['bankObservedTabs'])
    if (!bankObservedTabs.includes(sender.tab.id)) await chrome.storage.session.set({ bankObservedTabs: [...bankObservedTabs, sender.tab.id].slice(-50) })
    await ensureLoginKeepalive('portfolio_login').catch(() => undefined)
  }
  await chrome.storage.session.set({
    bankLoggedIn: connected,
    ...(payload.status === 'expired' ? { sessionKeepaliveApplied: false } : {}),
  })
  await reportStatus(payload).catch(() => undefined)
  const { backgroundEnabled } = await getSettings()
  if (connected && !bankLoggedIn && backgroundEnabled) await runBackgroundCheck()
}

async function stopBackground() {
  await chrome.storage.local.set({ backgroundEnabled: false })
  await setAlarm()
  // 等待正在创建或访问的专用页结束，避免停止时遗漏刚创建的标签页。
  if (backgroundRunning) await backgroundRunning.catch(() => undefined)
  await closeOwnedTabs()
}

async function closeOwnedTabs() {
  const { ownedTabs = {} } = await chrome.storage.session.get(['ownedTabs'])
  for (const id of Object.values(ownedTabs)) {
    try { await chrome.tabs.remove(id) } catch { /* 标签页可能已被用户关闭。 */ }
  }
  await chrome.storage.session.remove('ownedTabs')
}

async function confirmPreview(kind, expected) {
  if (typeof expected !== 'string') throw new Error('请重新打开预览后确认')
  let state = await getSettings()
  const read = () => kind === 'orders' ? state.orderPending?.rows : kind === 'pending' ? state.pending?.positions : state.lastResult?.positions
  if (!read() || JSON.stringify(read()) !== expected) throw new Error('预览已变化，请重新检查后确认')
  if (state.backgroundEnabled) {
    if (!await runBackgroundCheck(true)) throw new Error('后台正在检查，请稍后重试')
    state = await getSettings()
    if (!read() || JSON.stringify(read()) !== expected) throw new Error('预览已变化，请重新检查后确认')
  }
  return state
}

async function withConfirmation(kind, expected, sync) {
  if (confirmationInProgress) throw new Error('已有同步操作正在进行')
  confirmationInProgress = true
  try { return await sync(await confirmPreview(kind, expected)) }
  finally { confirmationInProgress = false }
}

let bankStatusCheck = null
let bankStatusOnly = false
function recoverOpenBankPages(statusOnly = false) {
  if (bankStatusCheck) {
    if (!statusOnly && bankStatusOnly) return bankStatusCheck.catch(() => {}).then(() => recoverOpenBankPages())
    return bankStatusCheck
  }
  bankStatusOnly = statusOnly
  bankStatusCheck = inspectOpenBankPages(statusOnly).finally(() => { bankStatusCheck = null })
  return bankStatusCheck
}

async function inspectOpenBankPages(statusOnly) {
  // 登录状态与采集频率无关；每次从现有页面取证，避免重播旧的“已连接”。
  if (!statusOnly && (bootstrapRunning || backgroundRunning)) return
  const tabs = await chrome.tabs.query({ url: ['https://www.hsbc.com.hk/zh-hk/online/*', `${TARGET_ORIGIN}/stb/zh-hk/*`] })
  const { ownedTabs = {}, bankLoggedIn = false } = await chrome.storage.session.get(['ownedTabs', 'bankLoggedIn'])
  let dashboard = null, expired = false
  for (const tab of tabs) {
    if (!Number.isInteger(tab.id) || !tab.url || Object.values(ownedTabs).includes(tab.id)) continue
    try {
      const origin = new URL(tab.url).origin
      const [result] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => {
        const visible = element => element && element.getClientRects().length > 0
        const logout = [...document.querySelectorAll('button, [data-locale-key="COMMON_LOGOFF"]')].some(element => visible(element) && (/^(登出|log off)$/i.test((element.innerText || '').trim()) || element.getAttribute('data-locale-key') === 'COMMON_LOGOFF'))
        const tradingLink = [...document.querySelectorAll('a[href^="https://investments4.personal-banking.hsbc.com.hk/stb/"]')].some(visible)
        const text = document.body?.innerText || ''
        return { logout, tradingLink, href: location.href,
          expired: /請重新登入|會話已過期|登入時段已完結|session expired|session timed out/i.test(text),
          warning: /登入時段即將完結|登入時段即將結束/.test(text) }
      } })
      const evidence = result?.result
      if (!evidence || (evidence.href && evidence.href !== tab.url)) continue
      if (evidence.expired) { expired = true; continue }
      if (!evidence.logout || evidence.warning) continue
      const sender = { id: chrome.runtime.id, tab: { id: tab.id }, frameId: 0, url: tab.url }
      if (origin === TARGET_ORIGIN) {
        if (statusOnly) {
          await recordObservedTab(tab.id)
          await chrome.storage.session.set({ bankLoggedIn: true })
          await reportStatus({ status: 'connected', page: 'other', diagnostic: '' })
        } else await handlePageStatus({ status: 'connected', page: 'other', diagnostic: '' }, sender)
        void enforceSingleIdleSession('open_bank_scan').catch(() => {})
        return
      }
      if (origin === 'https://www.hsbc.com.hk' && (evidence.tradingLink || /^\/zh-hk\/online\/dashboard\/?$/.test(new URL(tab.url).pathname))) {
        await recordObservedTab(tab.id)
        dashboard = { sender, tradingLink: evidence.tradingLink, isDashboard: HsbcKeepAlive.isDashboard(new URL(tab.url)) }
      }
    } catch { /* 页面切换或本机服务未就绪时，由下一轮重新检查。 */ }
  }
  if (dashboard) {
    if (!statusOnly && (dashboard.tradingLink || dashboard.isDashboard)) await bootstrapFromDashboard(dashboard.sender, dashboard.tradingLink)
    else await reportStatus({ status: 'connected', page: 'other',
      diagnostic: bootstrapRunning ? 'trading_platform_initializing' : bankLoggedIn ? 'dashboard_trading_ready' : 'dashboard_authenticated' })
    void enforceSingleIdleSession('dashboard_scan').catch(() => {})
  } else if (statusOnly && !(bootstrapRunning || backgroundRunning)) {
    await reportStatus(expired
      ? { status: 'expired', page: 'login', diagnostic: 'session_expired' }
      : { status: 'unknown', page: 'unknown', diagnostic: 'no_authenticated_bank_tab' })
  }
}
chrome.runtime.onInstalled.addListener(() => { void setAlarm(); void recoverOpenBankPages().catch(() => {}) })
chrome.runtime.onStartup.addListener(() => { void setAlarm(); void recoverOpenBankPages().catch(() => {}) })
chrome.tabs.onUpdated.addListener((tabId, change) => {
  if (!change.url || !HsbcBackground.isSessionRedirect(change.url)) return
  void (async () => {
    const { bankObservedTabs = [], ownedTabs = {}, bankLoggedIn } = await chrome.storage.session.get(['bankObservedTabs', 'ownedTabs', 'bankLoggedIn'])
    if (!bankLoggedIn || !bankObservedTabs.includes(tabId) || Object.values(ownedTabs).includes(tabId)) return
    const info = HsbcBackground.classifyHsbcUrl(change.url)
    const tabCtx = await collectTabContext()
    await debugLog.add('session_redirect_detected', {
      status: 'expired',
      page: 'login',
      host: info?.host,
      path: info?.path,
      diagnostic: 'session_expired',
      reason: 'tab_redirected_to_auth_or_logoff',
      ...tabCtx,
    }).catch(() => {})
    await chrome.storage.session.set({ bankLoggedIn: false, sessionKeepaliveApplied: false, bankObservedTabs: bankObservedTabs.filter(id => id !== tabId) })
    await reportStatus({ status: 'expired', page: 'login', diagnostic: 'session_expired' })
  })().catch(() => undefined)
})
chrome.tabs.onRemoved?.addListener(tabId => {
  void (async () => {
    await chrome.storage.session.remove(`tradePreview:${tabId}`).catch(() => {})
    await untrackTradePreviewTab(tabId)
  })()
})
chrome.alarms.onAlarm.addListener(alarm => {
  // 未确认登录时等待用户页面的登录事件，避免每分钟新建登录页。
  if (alarm.name === ALARM) void runWhenLoggedIn().catch(() => undefined)
  if (alarm.name === KEEPALIVE_ALARM) void keepaliveReady.then(configureKeepaliveExpiry).catch(() => {})
  if (alarm.name === BANK_STATUS_ALARM) void recoverOpenBankPages(true).catch(() => {})
  if (alarm.name === TRADE_PREVIEW_ALARM) { connectWorkSocket(); void claimTradePreview(); void claimRefreshRequest() }
})
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes.intervalMinutes) void setAlarm()
})
chrome.notifications.onClicked.addListener(() => { void chrome.action.openPopup() })
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type === 'TRADE_RECEIPT') {
    ;(async () => {
      const tabId = sender.tab?.id
      if (sender.id !== chrome.runtime.id || !Number.isInteger(tabId) || sender.frameId !== 0 ||
          !sender.url?.startsWith(`${TARGET_ORIGIN}/stb/zh-hk/`) || !/^[a-f0-9]{32}$/.test(message.id || '') ||
          !/^[A-Z]-[A-Z0-9]+$/i.test(message.reference || '')) return { ok: false }
      const key = `tradePreview:${tabId}`
      if ((await chrome.storage.session.get([key]))[key] !== message.id) return { ok: false }
      // 仅记录银行已收到指示；成交与否仍由订单状态同步决定。
      const response = await fetch(`${API}/hsbc/trade-preview/${message.id}/result`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: 'submitted', message: '银行已收到交易指示' }) })
      if (!response.ok) return { ok: false }
      await chrome.storage.session.remove(key)
      await untrackTradePreviewTab(tabId)
      return { ok: true, cleanupTabId: tabId, cleanupUrl: sender.url }
    })().then(result => {
      if (!result?.ok) { sendResponse({ ok: false }); return }
      sendResponse({ ok: true })
      void cleanupSubmittedTradeTab(result.cleanupTabId, result.cleanupUrl).catch(() => {})
    }).catch(() => sendResponse({ ok: false }))
    return true
  }
  if (message?.type === 'CHECK_TRADE_PREVIEW_REQUEST') {
    ;(async () => {
      if (sender.id !== chrome.runtime.id || !Number.isInteger(sender.tab?.id) || !sender.url?.startsWith(`${TARGET_ORIGIN}/stb/zh-hk/`) || activeTradePreview?.id !== message.id || activeTradePreview?.tabId !== sender.tab.id) return { ok: false }
      if (!/^[a-f0-9]{32}$/.test(message.id || '')) return { ok: false }
      const response = await fetch(`${API}/hsbc/trade-preview/${message.id}`)
      const item = response.ok ? await response.json() : null
      return { ok: item?.id === message.id && item.status === 'working' }
    })().then(sendResponse).catch(() => sendResponse({ ok: false }))
    return true
  }
  if (message?.type === 'AUTHORIZE_TRADE_CONFIRM') {
    ;(async () => {
      if (sender.id !== chrome.runtime.id || sender.frameId !== 0 || !Number.isInteger(sender.tab?.id) || !sender.url?.startsWith(`${TARGET_ORIGIN}/stb/zh-hk/`) || !/^[a-f0-9]{32}$/.test(message.id || '')) return { ok: false, error: '银行页面身份校验失败' }
      // 页面归属保存在 session 中，服务工作线程重启后仍能核验。
      const key = `tradePreview:${sender.tab.id}`
      if ((await chrome.storage.session.get([key]))[key] !== message.id) return { ok: false, error: '银行页面与请求不匹配' }
      const response = await fetch(`${API}/hsbc/trade-preview/${message.id}`)
      if (!response.ok) return { ok: false, error: `读取订单请求失败（${response.status}）` }
      const item = response.ok ? await response.json() : null
      if (item?.status !== 'working') return { ok: false, error: `订单请求状态不可确认（${item?.status || '未知'}）` }
      if (item.draft?.auto_confirm !== true) return { ok: false, error: '本次订单未授权自动确认' }
      // 提交前先登记等待回执，避免银行快速返回时漏掉回执。
      const ready = await fetch(`${API}/hsbc/trade-preview/${message.id}/result`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: 'ready', message: '正在提交银行指示，等待银行回执' }) })
      return ready.ok ? { ok: true } : { ok: false, error: `登记银行回执状态失败（${ready.status}）` }
    })().then(sendResponse).catch(() => sendResponse({ ok: false, error: '无法连接本机订单服务' }))
    return true
  }
  if (message?.type === 'START_KEEPALIVE' || message?.type === 'STOP_KEEPALIVE') {
    if (sender.id !== chrome.runtime.id || sender.tab) { sendResponse({ ok: false }); return false }
    ;(async () => {
      await keepaliveReady
      if (message.type === 'START_KEEPALIVE') {
        if (!Number.isInteger(message.hours) || message.hours < 1 || message.hours > 12) throw new Error('时长须为 1 至 12 小时')
        await chrome.storage.local.set({ keepaliveHours: message.hours, keepaliveUntil: HsbcKeepAlive.activeUntil(Date.now(), message.hours) })
        await debugLog.add('keepalive_started').catch(() => {})
      } else {
        await chrome.storage.local.set({ keepaliveUntil: 0 })
        await debugLog.add('keepalive_stopped').catch(() => {})
      }
      await configureKeepaliveExpiry()
      return { ok: true }
    })().then(sendResponse).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'SET_SINGLE_IDLE_SESSION') {
    if (sender.id !== chrome.runtime.id || sender.tab) { sendResponse({ ok: false }); return false }
    ;(async () => {
      const enabled = message.enabled !== false
      await chrome.storage.local.set({ singleIdleSession: enabled })
      if (enabled) await enforceSingleIdleSession('setting_enabled')
      return { ok: true, singleIdleSession: enabled }
    })().then(sendResponse).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'DEBUG_LOG') {
    const allowed = ['monitor_started', 'keepalive_detected', 'keepalive_clicked', 'keepalive_closed', 'keepalive_cancelled', 'keepalive_changed', 'keepalive_click_failed']
    let valid = false, dashboard = false, info = null
    try {
      const url = new URL(sender.url)
      dashboard = HsbcKeepAlive.isDashboard(url)
      info = HsbcBackground.classifyHsbcUrl(sender.url)
      valid = sender.id === chrome.runtime.id && sender.frameId === 0 && Number.isInteger(sender.tab?.id) &&
        HsbcKeepAlive.isHsbcPage(url)
    } catch {}
    if (!valid || !allowed.includes(message.event)) { sendResponse({ ok: false }); return false }
    ;(async () => {
      const tabCtx = await collectTabContext()
      const page = info && ['holdings', 'orders', 'dashboard', 'login'].includes(info.kind) ? info.kind : 'other'
      await debugLog.add(message.event, {
        delayMs: message.data?.delayMs,
        promptKind: message.data?.promptKind,
        countdownSec: message.data?.countdownSec,
        dashboard,
        page,
        host: info?.host,
        path: info?.path,
        ...tabCtx,
      })
      return { ok: true }
    })().then(sendResponse).catch(() => sendResponse({ ok: false }))
    return true
  }
  if (message?.type === 'CLEAR_DEBUG_LOGS') {
    if (sender.id !== chrome.runtime.id || sender.tab) { sendResponse({ ok: false }); return false }
    debugLog.clear().then(() => sendResponse({ ok: true })).catch(() => sendResponse({ ok: false }))
    return true
  }
  if (message?.type === 'START_DOM_PICKER') {
    if (sender.id !== chrome.runtime.id || sender.tab) { sendResponse({ ok: false, error: '不允许的请求来源' }); return false }
    ;(async () => {
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true })
      const tab = tabs?.[0]
      if (!Number.isInteger(tab?.id) || !tab.url) throw new Error('未找到当前活动标签页')
      let parsed
      try { parsed = new URL(tab.url) } catch { throw new Error('当前页面不支持元素拾取') }
      if (!['http:', 'https:'].includes(parsed.protocol)) throw new Error('仅支持在 http/https 网页中开启元素拾取')
      await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['dom-helper.js', 'dom-picker.js'] })
      return { ok: true }
    })().then(sendResponse).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'DOM_PICKER_CAPTURED') {
    if (sender.id !== chrome.runtime.id || !Number.isInteger(sender.tab?.id)) { sendResponse({ ok: false }); return false }
    ;(async () => {
      const payload = message.payload || {}
      const items = Array.isArray(payload.items) ? payload.items.slice(-30) : []
      const snapshot = {
        host: String(payload.host || ''),
        path: String(payload.path || ''),
        updatedAt: String(payload.updatedAt || new Date().toISOString()),
        items,
      }
      await chrome.storage.local.set({ domPickerResult: snapshot })
      // 非阻塞同步至本机后端供 MCP 直接读取；后端未启动时静默兜底不影响本地拾取。
      try {
        await fetch(`${API}/hsbc/dom-picker`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(snapshot),
          signal: typeof AbortSignal !== 'undefined' ? AbortSignal.timeout(3000) : undefined,
        })
      } catch {}
      return { ok: true }
    })().then(sendResponse).catch(() => sendResponse({ ok: false }))
    return true
  }
  if (message?.type === 'CLEAR_DOM_PICKER') {
    if (sender.id !== chrome.runtime.id || sender.tab) { sendResponse({ ok: false }); return false }
    ;(async () => {
      await chrome.storage.local.remove('domPickerResult')
      try {
        await fetch(`${API}/hsbc/dom-picker`, {
          method: 'DELETE',
          signal: typeof AbortSignal !== 'undefined' ? AbortSignal.timeout(3000) : undefined,
        })
      } catch {}
      return { ok: true }
    })().then(sendResponse).catch(() => sendResponse({ ok: false }))
    return true
  }
  if (message?.type === 'START_BACKGROUND') {
    ;(async () => {
      await chrome.storage.local.set({ backgroundEnabled: true, backgroundError: '' })
      await debugLog.add('background_started').catch(() => {})
      await setAlarm()
      await runWhenLoggedIn()
      return { ok: true }
    })().then(sendResponse).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'STOP_BACKGROUND') {
    stopBackground().then(() => debugLog.add('background_stopped').catch(() => {})).then(() => sendResponse({ ok: true })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'STATUS') {
    handlePageStatus(message.payload, sender).then(() => sendResponse({ ok: true })).catch(error => sendResponse({ error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'DASHBOARD_CONNECTED') {
    bootstrapFromDashboard(sender, message.hasTradingLink !== false).then(() => sendResponse({ ok: true })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'RUN_CHECK') {
    ;(confirmationInProgress ? Promise.reject(new Error('同步正在进行')) : trackCollection('manual', 'holdings', runCheck, Boolean)).then(() => sendResponse({ ok: true })).catch(error => sendResponse({ error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'GET_STATE') {
    getSettings().then(sendResponse).catch(error => sendResponse({ error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'SYNC_PENDING') {
    withConfirmation('pending', message.expected, ({ pending, lastResult }) => HsbcLogic.syncPendingSnapshot({
      pending, lastResult, fetchImpl: fetch, storage: chrome.storage.local,
    })).then(result => sendResponse({ ok: true, result })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'SYNC_CURRENT') {
    withConfirmation('current', message.expected, ({ lastResult }) => HsbcLogic.syncCurrentSnapshot({
      lastResult, fetchImpl: fetch, storage: chrome.storage.local,
    })).then(result => sendResponse({ ok: true, result })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'RUN_ORDER_CHECK') {
    ;(confirmationInProgress ? Promise.reject(new Error('同步正在进行')) : trackCollection('manual', 'orders', runOrderCheck, result => result?.ok)).then(result => sendResponse({ ok: result.ok, result, error: result.ok ? '' : (result.warnings || []).join('；') }))
      .catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'RUN_ORDER_DETAIL_CHECK') {
    ;(async () => {
      if (confirmationInProgress) throw new Error('同步正在进行')
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true })
      const tab = tabs[0]
      if (!Number.isInteger(tab?.id) || !tab.url || !tab.url.startsWith(`${TARGET_ORIGIN}/stb/zh-hk/order-detail`)) throw new Error('请先在当前标签页打开对应的交易详情')
      let response
      try { response = await chrome.tabs.sendMessage(tab.id, { type: 'CHECK_ORDER_DETAIL' }) }
      catch (error) {
        if (!chrome.scripting?.executeScript) throw error
        await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['logic.js', 'content.js'] })
        response = await chrome.tabs.sendMessage(tab.id, { type: 'CHECK_ORDER_DETAIL' })
      }
      if (!response?.ok) throw new Error(response?.error || '读取交易详情失败')
      const { orderResult } = await getSettings()
      const result = HsbcLogic.applyOrderDetail(orderResult, response.detail)
      await chrome.storage.local.set({ orderResult: result, orderPending: result.ok ? { rows: result.rows, checkedAt: result.checkedAt } : null,
        orderError: result.warnings.join('；') })
      return { ok: true, ready: result.ok }
    })().then(sendResponse).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'SYNC_ORDERS') {
    withConfirmation('orders', message.expected, async ({ orderPending, orderResult }) => {
      const result = await HsbcLogic.syncOrderSnapshot({ snapshot: orderPending, lastResult: orderResult, fetchImpl: fetch })
      await chrome.storage.local.set({ orderBaseline: orderPending.rows, orderPending: null })
      return { ok: true, result }
    }).then(sendResponse).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'REVIEW_LATEST_ORDERS') {
    ;(async () => {
      if (backgroundRunning || confirmationInProgress) throw new Error('检查或同步正在进行，请稍后重试')
      const { orderResult } = await getSettings()
      if (typeof message.expected !== 'string' || !orderResult?.ok || JSON.stringify(orderResult.rows) !== message.expected ||
          !Number.isFinite(orderResult.checkedAt) || Date.now() - orderResult.checkedAt > 180000 ||
          !HsbcLogic.isSafeOrderSnapshot({ page: orderResult.page, rows: orderResult.rows, warnings: orderResult.warnings })) {
        throw new Error('最新预览已变化或过期，请等待后台重新检查')
      }
      // 只切换待审阅快照，实际写入仍由确认同步操作完成。
      await chrome.storage.local.set({ orderPending: { rows: orderResult.rows, checkedAt: orderResult.checkedAt }, orderError: '' })
      return { ok: true }
    })().then(sendResponse).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  return false
})

void setAlarm()
connectWorkSocket()
