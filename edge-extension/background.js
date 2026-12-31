function createRunner(options) {
  let running = false
  return {
    async run() {
      if (running) return false
      running = true
      try {
        if (typeof options.runHoldings === 'function' && typeof options.runOrders === 'function') {
          const holdings = await options.runHoldings()
          if (!holdings?.ok || (holdings.status && holdings.status !== 'connected')) {
            const error = new Error(holdings?.diagnostic || '持仓页面检查失败')
            if (holdings?.status === 'expired') error.code = 'session_expired'
            throw error
          }
          const orders = await options.runOrders(holdings)
          if (!orders) throw new Error('订单页面检查失败')
          return true
        }
        const tabs = await options.ensureTabs()
        const holdings = await options.refreshAndInspect(tabs.holdings, 'holdings')
        if (!holdings?.ok || (holdings.status && holdings.status !== 'connected')) {
          const error = new Error(holdings?.diagnostic || '持仓页面检查失败')
          if (holdings?.status === 'expired') error.code = 'session_expired'
          throw error
        }
        const orders = await options.refreshAndInspect(tabs.orders, 'orders')
        if (!orders) throw new Error('订单页面检查失败')
        await options.save({ holdings, orders })
        return true
      } finally {
        running = false
      }
    },
  }
}

const BANK_BASE = 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/'

function isSessionRedirect(url) {
  try {
    const parsed = new URL(url)
    if (parsed.protocol !== 'https:') return false
    if (parsed.hostname === 'www.hsbc.com.hk') return /^\/(?:zh-hk\/)?(?:auth|login|log-off)(?:\/|$)/i.test(parsed.pathname)
    return parsed.hostname === 'investments4.personal-banking.hsbc.com.hk' && /^\/stb\/zh-hk\/login(?:\/|$)/i.test(parsed.pathname)
  } catch { return false }
}

function navigationError(url) {
  const expired = isSessionRedirect(url)
  const error = new Error(expired ? '汇丰会话已过期，请重新登录' : '专用页面已跳转，请检查登录状态')
  if (expired) error.code = 'session_expired'
  return error
}

async function ensureOwnedTabs(api, owned, saveOwned = async () => {}) {
  const result = { ...owned }
  for (const [kind, route] of [['holdings', 'portfolio'], ['orders', 'order-status']]) {
    const id = owned[kind]
    if (id != null) {
      let tab
      try { tab = await api.tabs.get(id) } catch { tab = null }
      if (tab) {
        // 页面跳转时不能将现有标签页当作可恢复的空页面重新导航。
        if (tab.url !== BANK_BASE + route) throw navigationError(tab.url)
        result[kind] = id
        continue
      }
    }
    const tab = await api.tabs.create({ url: BANK_BASE + route, active: false })
    if (!Number.isInteger(tab.id)) throw new Error('创建专用页面失败')
    result[kind] = tab.id
    // 逐个记录归属，避免后续创建失败后遗失已打开的标签页。
    try { await saveOwned({ ...result }) }
    catch (error) {
      // 归属未能可靠记录时，关闭刚创建的页面，避免遗留无法管理的标签页。
      await api.tabs.remove(tab.id).catch(() => undefined)
      throw error
    }
  }
  return result
}

async function configureAlarm(alarms, enabled, intervalMinutes) {
  const name = 'hsbc-background-check'
  await alarms.clear(name)
  if (enabled) {
    const minutes = Math.max(1, Math.min(60, Number(intervalMinutes) || 1))
    await alarms.create(name, { delayInMinutes: 0.1, periodInMinutes: minutes })
  }
}

async function refreshAndInspect(api, id, kind, waitReady, inspect = null) {
  const route = kind === 'holdings' ? 'portfolio' : 'order-status'
  const verify = async () => {
    const tab = await api.tabs.get(id)
    if (tab.url !== BANK_BASE + route) throw navigationError(tab.url)
  }
  await verify()
  // 由等待函数先注册监听再触发刷新，避免错过快速完成事件。
  await waitReady(id, () => api.tabs.reload(id))
  // 刷新可能导致登录重定向，读取前再次确认实际地址。
  await verify()
  if (inspect) return inspect(id, kind)
  return api.tabs.sendMessage(id, { type: kind === 'holdings' ? 'CHECK_HOLDINGS' : 'CHECK_ORDERS' })
}

function waitForReload(api, id, reload, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    let settled = false
    const finish = error => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      api.tabs.onUpdated.removeListener(listener)
      if (error) reject(error)
      else resolve()
    }
    const listener = (tabId, change) => {
      if (tabId === id && change.status === 'complete') finish()
    }
    const timer = setTimeout(() => finish(new Error('页面刷新超时')), timeoutMs)
    api.tabs.onUpdated.addListener(listener)
    Promise.resolve().then(reload).catch(finish)
  })
}

function waitForPage(api, id, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    let settled = false
    const finish = error => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      api.tabs.onUpdated.removeListener(listener)
      if (error) reject(error)
      else resolve()
    }
    const listener = (tabId, change) => { if (tabId === id && change.status === 'complete') finish() }
    const timer = setTimeout(() => finish(new Error('页面加载超时')), timeoutMs)
    api.tabs.onUpdated.addListener(listener)
    api.tabs.get(id).then(tab => { if (tab.status === 'complete') finish() }).catch(finish)
  })
}

function prepareOrderPreview(state, result) {
  const normalize = rows => Array.isArray(rows) ? [...rows].sort((a, b) => String(a.reference).localeCompare(String(b.reference))) : rows
  const same = (a, b) => JSON.stringify(normalize(a)) === JSON.stringify(normalize(b))
  if (result.ok) result = { ...result, rows: normalize(result.rows) }
  if (!result.ok) return { orderResult: result, orderPending: state.orderPending || null, orderError: (result.warnings || ['订单检查失败']).join('；') }
  if (state.orderPending && !same(state.orderPending.rows, result.rows)) {
    return { orderResult: result, orderPending: state.orderPending, orderError: '订单已变化，请重新检查并确认新的预览' }
  }
  const orderPending = state.orderPending ? { ...state.orderPending, rows: normalize(state.orderPending.rows) } : (same(state.orderBaseline, result.rows) ? null : { rows: result.rows, checkedAt: result.checkedAt })
  return { orderResult: result, orderPending, orderError: '' }
}

async function completeOrderDetails(initial, readDetail, applyDetail) {
  let result = initial
  for (const item of initial.unresolved || []) {
    try {
      const detail = await readDetail(item.order.reference)
      result = applyDetail(result, detail)
    } catch (error) {
      // 匹配失败保留原预览及告警，禁止整批写入。
      return { ...result, ok: false, warnings: [...(result.warnings || []), String(error?.message || error)] }
    }
  }
  return result
}

async function inspectWhenReady(inspect, delay = () => new Promise(resolve => setTimeout(resolve, 500)), attempts = 20) {
  let result
  for (let i = 0; i < attempts; i++) {
    result = await inspect()
    if (result?.status === 'connected' || result?.page === 'order-status' && (result.visibleCount > 0 || result.warnings?.some(w => !w.includes('未找到')))) return result
    if (result?.status === 'expired' || result?.diagnostic === 'session_warning_not_proven_expired') return result
    await delay()
  }
  return result
}

async function sendWhenReady(send, delay = () => new Promise(resolve => setTimeout(resolve, 500)), attempts = 20) {
  for (let i = 0; i < attempts; i++) {
    try { return await send() } catch (error) {
      // 银行 SPA 刷新时旧脚本的消息通道可能关闭；只重试页面切换类错误。
      if (!/message channel closed|receiving end does not exist|could not establish connection/i.test(String(error?.message || error)) || i === attempts - 1) throw error
      await delay()
    }
  }
}

function prepareHoldingsPreview(state, checked, computeDiff) {
  const pending = state.pending || null
  const key = JSON.stringify(checked.positions)
  if (pending && JSON.stringify(pending.positions) !== key) {
    return { pending, lastResult: checked, lastError: '持仓已变化，请重新检查并确认新的预览' }
  }
  if (!state.baseline) return { baseline: checked.positions, pending, lastResult: checked, lastError: '' }
  const diff = computeDiff(state.baseline, checked.positions)
  return { pending: pending || (diff.length ? { positions: checked.positions, diff, snapshotKey: key, checkedAt: checked.checkedAt, createdAt: Date.now() } : null), lastResult: checked, lastError: '' }
}

async function withOwnedTab(api, kind, { saveOwned = async () => {}, clearOwned = async () => {}, work, timeoutMs = 30000 }) {
  const route = kind === 'holdings' ? 'portfolio' : 'order-status'
  const targetUrl = BANK_BASE + route
  const tab = await api.tabs.create({ url: targetUrl, active: false })
  if (!Number.isInteger(tab?.id)) throw new Error('创建专用页面失败')
  // 归属未能可靠记录时立即关闭刚创建的页面，避免遗留无法管理的标签页。
  try { await saveOwned(tab.id) }
  catch (error) {
    await api.tabs.remove(tab.id).catch(() => undefined)
    throw error
  }
  try {
    await waitForPage(api, tab.id, timeoutMs)
    const current = await api.tabs.get(tab.id)
    if (current.url !== targetUrl) throw navigationError(current.url)
    return await work(tab.id)
  } finally {
    // 单阶段查询结束后立即关闭临时页，避免空闲期保留多个汇丰会话页。
    await api.tabs.remove(tab.id).catch(() => undefined)
    await clearOwned(tab.id).catch(() => undefined)
  }
}

function classifyHsbcUrl(rawUrl) {
  try {
    const parsed = new URL(rawUrl)
    if (parsed.protocol !== 'https:') return null
    const host = parsed.hostname.toLowerCase()
    if (host !== 'hsbc.com.hk' && !host.endsWith('.hsbc.com.hk')) return null
    const path = parsed.pathname || '/'
    let kind = 'other'
    if (isSessionRedirect(rawUrl)) kind = 'login'
    else if (host === 'investments4.personal-banking.hsbc.com.hk') {
      if (/^\/stb\/zh-hk\/portfolio(?:\/|$)/i.test(path)) kind = 'holdings'
      else if (/^\/stb\/zh-hk\/watchlist(?:\/|$)/i.test(path)) kind = 'watchlist'
      else if (/^\/stb\/zh-hk\/order-status(?:\/|$)/i.test(path)) kind = 'orders'
      else if (/^\/stb(?:\/|$)/i.test(path)) kind = 'trading'
    } else if (host === 'www.hsbc.com.hk') {
      if (/^\/zh-hk\/online\/dashboard\/?$/i.test(path)) kind = 'dashboard'
      else if (/^\/zh-hk\/online(?:\/|$)/i.test(path)) kind = 'online'
    }
    return { kind, host, path }
  } catch { return null }
}

function summarizeHsbcTabs(tabs, ownedTabIds = []) {
  const ownedSet = new Set(ownedTabIds.filter(Number.isInteger))
  const items = []
  let userTabCount = 0
  let ownedTabCount = 0
  for (const tab of Array.isArray(tabs) ? tabs : []) {
    if (!Number.isInteger(tab?.id) || !tab.url) continue
    const info = classifyHsbcUrl(tab.url)
    if (!info) continue
    const owned = ownedSet.has(tab.id)
    if (owned) ownedTabCount++
    else userTabCount++
    if (items.length < 10) {
      items.push({
        kind: info.kind,
        host: info.host,
        path: info.path,
        active: Boolean(tab.active),
        discarded: Boolean(tab.discarded),
        owned,
      })
    }
  }
  return { userTabCount, ownedTabCount, tabs: items }
}

function selectIdleKeepTab(tabs, { ownedTabIds = [], protectedTabIds = [] } = {}) {
  const ownedSet = new Set(ownedTabIds.filter(Number.isInteger))
  const protectedSet = new Set(protectedTabIds.filter(Number.isInteger))
  const rankMap = { holdings: 50, orders: 40, trading: 30, dashboard: 20, online: 10 }
  const candidates = []
  for (const tab of Array.isArray(tabs) ? tabs : []) {
    if (!Number.isInteger(tab?.id) || !tab.url) continue
    if (ownedSet.has(tab.id) || protectedSet.has(tab.id)) continue
    if (isSessionRedirect(tab.url)) continue
    const info = classifyHsbcUrl(tab.url)
    if (!info) continue
    const isManagedBankPage = (info.host === 'investments4.personal-banking.hsbc.com.hk' && /^\/stb\/zh-hk\//i.test(info.path)) ||
      (info.host === 'www.hsbc.com.hk' && /^\/zh-hk\/online\//i.test(info.path))
    if (!isManagedBankPage) continue
    const score = (tab.active ? 100 : 0) + (rankMap[info.kind] || 10)
    candidates.push({ tab, info, score })
  }
  if (candidates.length <= 1) {
    return { keepTab: candidates[0]?.tab || null, keepInfo: candidates[0]?.info || null, closeTabs: [] }
  }
  candidates.sort((a, b) => (b.score - a.score) || (b.tab.id - a.tab.id))
  const keep = candidates[0]
  // 绝不关闭当前激活页，避免打断用户正在进行的浏览或认证操作。
  const closeTabs = candidates.slice(1).filter(item => item.tab.id !== keep.tab.id && !item.tab.active).map(item => ({ tab: item.tab, info: item.info }))
  return { keepTab: keep.tab, keepInfo: keep.info, closeTabs }
}

globalThis.HsbcBackground = { createRunner, ensureOwnedTabs, withOwnedTab, configureAlarm, refreshAndInspect, waitForReload, waitForPage, prepareOrderPreview, completeOrderDetails, prepareHoldingsPreview, inspectWhenReady, sendWhenReady, isSessionRedirect, navigationError, classifyHsbcUrl, summarizeHsbcTabs, selectIdleKeepTab }
