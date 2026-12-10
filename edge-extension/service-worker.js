importScripts('logic.js')

const API = 'http://127.0.0.1:8000/api'
const ALARM = 'hsbc-holdings-check'
const DEFAULT_INTERVAL = 1
const MIN_INTERVAL = 1
const MAX_INTERVAL = 60
const TARGET_ORIGIN = 'https://investments4.personal-banking.hsbc.com.hk'

async function getSettings() {
  const stored = await chrome.storage.local.get(['intervalMinutes', 'baseline', 'pending', 'lastResult', 'lastError'])
  return { intervalMinutes: stored.intervalMinutes || DEFAULT_INTERVAL, ...stored }
}

async function setAlarm() {
  const { intervalMinutes } = await getSettings()
  const minutes = Math.max(MIN_INTERVAL, Math.min(MAX_INTERVAL, Number(intervalMinutes) || DEFAULT_INTERVAL))
  await chrome.alarms.clear(ALARM)
  await chrome.alarms.create(ALARM, { delayInMinutes: 0.1, periodInMinutes: minutes })
}

async function reportStatus(payload) {
  await fetch(`${API}/hsbc/status`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  }).then(response => {
    if (!response.ok) throw new Error(`状态上报失败 (${response.status})`)
  })
}

async function targetTabs() {
  const tabs = await chrome.tabs.query({ url: `${TARGET_ORIGIN}/stb/zh-hk/*` })
  return tabs.filter(tab => Number.isInteger(tab.id) && new URL(tab.url).pathname.endsWith('/portfolio'))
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
    return
  }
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
}

chrome.runtime.onInstalled.addListener(() => { void setAlarm() })
chrome.runtime.onStartup.addListener(() => { void setAlarm() })
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === ALARM) void runCheck() })
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes.intervalMinutes) void setAlarm()
})
chrome.notifications.onClicked.addListener(() => { void chrome.action.openPopup() })
chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === 'STATUS') {
    reportStatus(message.payload).then(sendResponse).catch(error => sendResponse({ error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'RUN_CHECK') {
    runCheck().then(() => sendResponse({ ok: true })).catch(error => sendResponse({ error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'GET_STATE') {
    getSettings().then(sendResponse).catch(error => sendResponse({ error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'SYNC_PENDING') {
    getSettings().then(({ pending, lastResult }) => HsbcLogic.syncPendingSnapshot({
      pending, lastResult, fetchImpl: fetch, storage: chrome.storage.local,
    })).then(result => sendResponse({ ok: true, result })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  if (message?.type === 'SYNC_CURRENT') {
    getSettings().then(({ lastResult }) => HsbcLogic.syncCurrentSnapshot({
      lastResult, fetchImpl: fetch, storage: chrome.storage.local,
    })).then(result => sendResponse({ ok: true, result })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }))
    return true
  }
  return false
})

void setAlarm()
